"""Worker threads share the process-global backend, without asyncio primitives.
Credentials remain task-local.
"""

import functools
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Protocol

import litellm
import openai
from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

from co_scientist.core.exceptions import UNAVAILABLE, LLMTimeoutError, ProviderAdmissionError
from co_scientist.platform.llm.profile import model_profile

litellm.suppress_debug_info = True


class _TransportReplayRefusedError(Exception):
    pass


_gateway_request: ContextVar[bool] = ContextVar("gateway_request", default=False)
_sdk_connection_replay = AsyncHTTPHandler.single_connection_post_request


async def _refuse_transport_replay(self: AsyncHTTPHandler, *_args: Any, **_kwargs: Any) -> Any:
    if _gateway_request.get():
        raise _TransportReplayRefusedError(
            "Provider transport failed; outcome unknown; replay blocked"
        )
    return await _sdk_connection_replay(self, *_args, **_kwargs)


# LiteLLM's pinned transport retries disconnects independently of both retry
# settings. This helper is used only for those replays, including stream setup.
AsyncHTTPHandler.single_connection_post_request = _refuse_transport_replay  # type: ignore[method-assign]


def _has_async_litellm_callbacks() -> bool:
    return bool(
        litellm.callbacks
        or litellm.success_callback
        or litellm._async_success_callback
        or litellm.service_callback
    )


def _install_logging_worker_guard() -> None:
    """LiteLLM queues every async success handler on one process-global
    worker task. The API loop and each run's worker-thread loop all call it,
    so whichever loop calls last rebinds the worker and drops the other loop's
    task while it still waits, and asyncio logs "Task was destroyed but it is
    pending!". The app registers no LiteLLM callbacks, so the handler has
    nothing to report: close it instead of queueing it. If a callback is ever
    registered, the original worker runs unchanged.
    """
    from litellm.litellm_core_utils.logging_worker import GLOBAL_LOGGING_WORKER

    original = GLOBAL_LOGGING_WORKER.ensure_initialized_and_enqueue

    def enqueue(async_coroutine: Any) -> None:
        if _has_async_litellm_callbacks():
            original(async_coroutine)
            return
        async_coroutine.close()

    GLOBAL_LOGGING_WORKER.ensure_initialized_and_enqueue = enqueue  # type: ignore[method-assign]


_install_logging_worker_guard()


def _is_transport_replay(error: BaseException) -> bool:
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, _TransportReplayRefusedError):
            return True
        pending.extend(
            cause for cause in (current.__cause__, current.__context__) if cause is not None
        )
    return False


class CompletionBackend(Protocol):
    """The answering backend also determines the native response format."""

    async def complete(self, **completion_args: Any) -> Any: ...

    def supports_json_schema(self, model_name: str) -> bool: ...


def is_azure_model(model: str) -> bool:
    return model.lower().startswith(("azure/", "azure_ai/", "azure_text/"))


def is_authentication_error(error: BaseException) -> bool:
    return isinstance(error, (litellm.exceptions.AuthenticationError, openai.AuthenticationError))


def litellm_supports_json_schema(model_name: str) -> bool:
    """Model capability is process-static; explicit profiles override
    unreliable registry answers.
    """
    stated = model_profile(model_name).json_schema
    if stated is not None:
        return stated
    return _registry_supports_json_schema(model_name)


@functools.cache
def _registry_supports_json_schema(model_name: str) -> bool:
    try:
        return bool(litellm.supports_response_schema(model=model_name))
    except Exception:
        return True


class LitellmBackend:
    operator_routing = True

    async def complete(self, **completion_args: Any) -> Any:
        """Read the live LiteLLM attribute so existing patch paths still
        steer built requests.
        """
        if is_azure_model(str(completion_args.get("model", ""))):
            # Azure is not a provider here; LiteLLM would otherwise read any
            # Azure key it finds in the environment.
            raise ProviderAdmissionError(UNAVAILABLE)
        # SDK retries would send requests that admission has not reserved.
        completion_args.update(num_retries=0, max_retries=0)
        token = _gateway_request.set(True)
        try:
            return await litellm.acompletion(**completion_args)
        except Exception as error:
            if _is_transport_replay(error):
                raise LLMTimeoutError(
                    "Provider transport failed; outcome unknown; replay blocked"
                ) from error
            raise
        finally:
            _gateway_request.reset(token)

    def supports_json_schema(self, model_name: str) -> bool:
        return litellm_supports_json_schema(model_name)


_LITELLM = LitellmBackend()

# None distinguishes no installed backend from an installed default-like
# backend.
_installed: CompletionBackend | None = None


def active_backend() -> CompletionBackend:
    return _LITELLM if _installed is None else _installed


def install_backend(
    backend: CompletionBackend | None,
) -> CompletionBackend | None:
    global _installed
    previous, _installed = _installed, backend
    return previous


@contextmanager
def using_backend(backend: CompletionBackend) -> Iterator[CompletionBackend]:
    previous = install_backend(backend)
    try:
        yield backend
    finally:
        install_backend(previous)
