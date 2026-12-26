from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from typing import Any, Final

from co_scientist.core.exceptions import (
    FreeCatalogUnavailableError,
    FreeModelEligibilityError,
    LLMContentFilteredError,
    LLMTimeoutError,
    ProviderAdmissionError,
)
from co_scientist.platform.db import Connection, connect
from co_scientist.platform.db.anthropic_credit import (
    AnthropicCreditUnavailableError,
    AnthropicPromptTooLongError,
)
from co_scientist.platform.db.llm_routes import (
    OpenRouterCapacityError,
    Slot,
    exhaust_free_routes,
    free_available,
    reacquire_forecast,
    record_switch,
    route_for_run,
)
from co_scientist.platform.db.spend import UNAVAILABLE
from co_scientist.platform.llm.admission.anthropic import require_credit_available
from co_scientist.platform.llm.admission.free_policy import free_models_required
from co_scientist.platform.llm.admission.service import (
    current_db_path,
    scoped_free_route,
)
from co_scientist.platform.llm.admission.spend import (
    SHORT_CONTEXT_TOKENS,
    SpendConfig,
    paid_dispatch_config,
    require_enabled,
    scoped_run_spending,
)
from co_scientist.platform.llm.failure_log import (
    diagnostic_extra,
    is_rate_limited,
    log_provider_failure,
    rate_limit_reset,
)
from co_scientist.platform.llm.profile import HAIKU, is_free_route, model_profile
from co_scientist.platform.llm.roles import current_call_policy

logger = logging.getLogger(__name__)
_LUNA = "azure/gpt-6-luna-2026-09-22"


@dataclass(frozen=True)
class RoutingScope:
    run_id: str | None = None


_scope: ContextVar[RoutingScope | None] = ContextVar("operator_model_routing", default=None)


@contextmanager
def scoped_operator_routing(run_id: str | None = None, *, enabled: bool = True) -> Iterator[None]:
    if not enabled or (run_id is None and _scope.get() is not None):
        yield
        return
    token = _scope.set(RoutingScope(run_id))
    try:
        yield
    finally:
        _scope.reset(token)


def routing_scope() -> RoutingScope | None:
    return _scope.get()


def free_call_ceiling() -> int:
    try:
        value = int(os.getenv("LLM_OPENROUTER_CALLS_PER_DAY", "1000"))
    except ValueError as error:
        raise ProviderAdmissionError(UNAVAILABLE) from error
    if not 0 < value < 2**63:
        raise ProviderAdmissionError(UNAVAILABLE)
    return value


@dataclass(frozen=True)
class RoutingAdmission:
    slots: tuple[Slot, ...]
    azure: SpendConfig | None


@dataclass(frozen=True)
class RunReadmission:
    plan: RoutingAdmission
    estimate: int


def prepare_readmission(
    run_id: str, goal: str, config: dict[str, Any], *, db_path: str | None = None
) -> RunReadmission | None:
    path = db_path or current_db_path()
    if route_for_run(run_id, path) is None:
        return None
    plan = available_slots(path)
    estimate = express_estimate(goal, config, plan.azure) if plan.azure else 0
    return RunReadmission(plan, estimate)


def recheck_readmission(conn: Connection, run_id: str, admission: RunReadmission | None) -> None:
    if admission is None:
        return
    require_enabled()
    reacquire_forecast(
        conn,
        run_id,
        total=admission.plan.azure.total if admission.plan.azure else None,
        estimate=admission.estimate,
    )
    row = conn.execute("SELECT azure_allowed FROM llm_routes WHERE run_id=?", (run_id,)).fetchone()
    if row is None or not any(slot != "azure" or row[0] for slot in admission.plan.slots):
        raise ProviderAdmissionError(UNAVAILABLE)


def available_slots(path: str) -> RoutingAdmission:
    require_enabled()
    slots: list[Slot] = []
    if os.getenv("OPENROUTER_API_KEY") and free_available(path, free_call_ceiling()):
        slots.append("openrouter")
    azure = None
    if not free_models_required():
        if os.getenv("ANTHROPIC_API_KEY"):
            try:
                require_credit_available(path)
                slots.append("anthropic")
            except ProviderAdmissionError:
                pass
        if all(
            os.getenv(name)
            for name in (
                "AZURE_OPENAI_API_KEY",
                "AZURE_OPENAI_ENDPOINT",
                "AZURE_OPENAI_DEPLOYMENT",
            )
        ):
            try:
                azure = paid_dispatch_config(path)
                slots.append("azure")
            except ProviderAdmissionError:
                pass
    return RoutingAdmission(tuple(slots), azure)


def express_estimate(goal: str, config: dict[str, Any], azure: SpendConfig) -> int:
    # The offline call meter's Express envelope is 57 calls / 720k requested output.
    # This is a forecast, not measured usage. Physical reserves remain hard.
    from decimal import ROUND_CEILING, Decimal

    price = model_profile(_LUNA).price
    if price is None:
        raise ProviderAdmissionError(UNAVAILABLE)
    # The offline meter measured four supervisor calls. Allow twelve, plus 45 worker calls,
    # 100k input bytes each, at the Luna tier those bytes fall in.
    input_bound = 100_000 + len(goal.encode("utf-8")) + 1024
    if input_bound > SHORT_CONTEXT_TOKENS:
        price = price.long_context or price
    inputs = (
        57
        * input_bound
        * (
            Decimal(str(price.prompt_usd_per_million))
            + 4 * Decimal(str(price.cache_write_usd_per_million))
        )
    )
    configured_calls = config.get("max_llm_calls", 1200)
    if type(configured_calls) is not int or configured_calls <= 0:
        raise ProviderAdmissionError(UNAVAILABLE)
    factor = max(Decimal(1), Decimal(configured_calls) / 1200)
    estimate = (
        (inputs + 720_000 * Decimal(str(price.completion_usd_per_million))) * factor * azure.fx
    )
    return int(estimate.to_integral_value(rounding=ROUND_CEILING))


class _BufferedStream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = iter(chunks)

    def __aiter__(self) -> _BufferedStream:
        return self

    async def __anext__(self) -> Any:
        try:
            return next(self._chunks)
        except StopIteration:
            raise StopAsyncIteration from None

    async def aclose(self) -> None:
        self._chunks = iter(())


def _field(value: Any, name: str, default: Any = None) -> Any:
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


# A free route that has shown no answer text by this point gives way to the
# next slot, so a slow free model cannot use the whole interview deadline.
_FREE_ANSWER_SECONDS: Final[float] = 90.0


def _answer_delta(chunk: Any) -> bool:
    choices = _field(chunk, "choices", ()) or ()
    for choice in choices:
        delta = _field(choice, "delta") or _field(choice, "message")
        if delta is not None and any(
            _field(delta, name) for name in ("content", "tool_calls", "function_call")
        ):
            return True
    return False


def _visible_delta(chunk: Any) -> bool:
    choices = _field(chunk, "choices", ()) or ()
    for choice in choices:
        delta = _field(choice, "delta") or _field(choice, "message")
        if delta is not None and any(
            _field(delta, name)
            for name in ("content", "reasoning_content", "reasoning", "tool_calls", "function_call")
        ):
            return True
    return False


def _record_provider_switch(
    path: str,
    scope: RoutingScope,
    previous: Slot,
    selected: Slot,
    reason: str,
    role: str,
    *,
    sticky: bool,
) -> None:
    if selected == "openrouter":
        reason = "free_route_back"
    if scope.run_id is not None:
        record_switch(path, scope.run_id, previous, selected, reason, role, sticky=sticky)
    logger.info(
        "Model provider switch from=%s to=%s reason=%s role=%s",
        previous,
        selected,
        reason,
        role,
        extra=diagnostic_extra(
            "llm.provider_switch",
            from_slot=previous,
            to_slot=selected,
            reason=reason,
            role=role,
        ),
    )


class _InterviewRoutedStream:
    def __init__(
        self,
        response: Any,
        args: dict[str, Any],
        slot: Slot,
        remaining: tuple[Slot, ...],
        *,
        request: dict[str, Any],
        original: str,
        dispatch: Callable[[dict[str, Any], str], Awaitable[Any]],
        prepare: Callable[[dict[str, Any], str], dict[str, Any]],
        refused: Callable[[Any], bool],
        scope: RoutingScope,
        path: str,
        previous: Slot | None,
        reason: str,
        sticky: bool,
        role: str,
    ) -> None:
        self._response = response
        self._iterator = response.__aiter__()
        self._active_closed = False
        self._args = args
        self._slot = slot
        self._remaining = list(remaining)
        self._request = request
        self._original = original
        self._dispatch = dispatch
        self._prepare = prepare
        self._refused = refused
        self._scope = scope
        self._path = path
        self._previous = previous
        self._reason = reason
        self._sticky = sticky
        self._role = role
        self._context = copy_context()
        now = asyncio.get_running_loop().time()
        self._deadline = now + float(args.get("timeout", 600))
        self._answer_deadline = (
            now + _FREE_ANSWER_SECONDS if slot == "openrouter" and self._remaining else None
        )
        self._visible = False
        self._answered = False
        self._done = False

    def __aiter__(self) -> _InterviewRoutedStream:
        return self

    def _remaining_seconds(self) -> float:
        remaining = self._deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise asyncio.TimeoutError
        return remaining

    async def _close_active(self) -> None:
        if self._active_closed:
            return
        self._active_closed = True
        close = getattr(self._response, "aclose", None)
        if close is not None:
            await close()

    async def _drain_active(self) -> None:
        while True:
            try:
                await asyncio.wait_for(
                    self._iterator.__anext__(), timeout=self._remaining_seconds()
                )
            except StopAsyncIteration:
                return

    def _switch(self, selected: Slot) -> None:
        if self._previous is not None and selected != self._previous:
            _record_provider_switch(
                self._path,
                self._scope,
                self._previous,
                selected,
                self._reason,
                self._role,
                sticky=self._sticky,
            )

    def _failure(self, slot: Slot, model: str, error: Exception) -> tuple[str, bool] | None:
        if isinstance(error, (AnthropicCreditUnavailableError, OpenRouterCapacityError)):
            long = isinstance(error, AnthropicPromptTooLongError)
            reason = "long_context" if long else "credit_or_free_cap"
            _note_failure(self._path, slot, model, error, reason)
            return (reason, self._sticky and not long)
        if isinstance(error, FreeModelEligibilityError):
            if slot != "openrouter":
                return None
            reason = _ineligible_reason(error)
            _note_failure(self._path, slot, model, error, reason)
            return reason, self._sticky
        if not _provider_quota(error):
            if not _free_route_error(slot, error):
                _note_last_failure(slot, model, error)
                return None
            _note_failure(self._path, slot, model, error, "free_route_error")
            return "free_route_error", self._sticky
        _note_failure(self._path, slot, model, error, "provider_quota")
        return "provider_quota", self._sticky

    async def _advance(self, reason: str, sticky: bool) -> bool:
        self._previous = self._slot
        self._reason = reason
        self._sticky = sticky
        while self._remaining:
            slot = self._remaining.pop(0)
            self._switch(slot)
            try:
                timeout = self._remaining_seconds()
                model = _model(slot, self._original)
                args = self._context.copy().run(self._prepare, self._request, model)
                timeout = min(timeout, self._remaining_seconds())

                async def dispatch_next(args: dict[str, Any] = args, slot: Slot = slot) -> Any:
                    with (
                        scoped_free_route(free_call_ceiling() if slot == "openrouter" else None),
                        scoped_run_spending(self._scope.run_id),
                    ):
                        return await self._dispatch(args, str(args["model"]))

                task = self._context.copy().run(asyncio.create_task, dispatch_next())
                response = await asyncio.wait_for(task, timeout=timeout)
            except asyncio.TimeoutError as error:
                raise LLMTimeoutError(
                    "Provider stream exceeded its deadline; outcome unknown"
                ) from error
            except Exception as error:
                if slot == "azure":
                    _note_last_failure(slot, model, error)
                    if isinstance(error, (ProviderAdmissionError, LLMTimeoutError)):
                        raise
                    raise ProviderAdmissionError(UNAVAILABLE) from error
                failure = self._failure(slot, model, error)
                if failure is None:
                    raise
                self._previous, self._reason = slot, failure[0]
                self._sticky = failure[1]
                continue
            self._slot = slot
            self._args = args
            self._response = response
            self._iterator = response.__aiter__()
            self._active_closed = False
            self._answer_deadline = None
            return True
        return False

    def _chunk_timeout(self) -> tuple[float, bool]:
        """Returns the wait for the next chunk and whether it ends at the
        free answer deadline rather than the whole stream deadline.
        """
        remaining = self._remaining_seconds()
        if self._answer_deadline is None or self._answered:
            return remaining, False
        answer = self._answer_deadline - asyncio.get_running_loop().time()
        if answer < remaining:
            return max(answer, 0.0), True
        return remaining, False

    async def _read_chunk(self) -> tuple[bool, Any]:
        cutoff = False
        try:
            timeout, cutoff = self._chunk_timeout()
            chunk = await asyncio.wait_for(self._iterator.__anext__(), timeout=timeout)
        except asyncio.TimeoutError as error:
            await self._close_active()
            if cutoff:
                # Shown reasoning is not an answer; a fresh draft replaces it.
                logger.warning(
                    "Free route gave no answer within %ss; switching provider",
                    _FREE_ANSWER_SECONDS,
                    extra={"diagnostic_event": "llm.free_route_slow"},
                )
                if await self._advance("slow_free_route", self._sticky):
                    return True, None
            self._done = True
            if self._visible:
                raise ProviderAdmissionError(
                    "The interview stream stopped after output was shown."
                ) from error
            raise LLMTimeoutError(
                "Provider stream exceeded its deadline; outcome unknown"
            ) from error
        except StopAsyncIteration:
            self._done = True
            raise
        except Exception as error:
            await self._close_active()
            if self._visible:
                self._done = True
                raise ProviderAdmissionError(
                    "The interview stream failed after output was shown."
                ) from error
            if self._slot == "azure":
                self._done = True
                _note_last_failure(self._slot, str(self._args["model"]), error)
                if isinstance(error, (ProviderAdmissionError, LLMTimeoutError)):
                    raise
                raise ProviderAdmissionError(UNAVAILABLE) from error
            failure = self._failure(self._slot, str(self._args["model"]), error)
            if failure is None:
                self._done = True
                raise
            if not await self._advance(*failure):
                self._done = True
                raise ProviderAdmissionError(UNAVAILABLE) from error
            return True, None
        return False, chunk

    async def _handle_terminal(self, chunk: Any) -> bool:
        declined = self._refused(chunk)
        limited = _output_limited(chunk)
        if not declined and not limited:
            return False
        try:
            await self._drain_active()
            await self._close_active()
        except asyncio.TimeoutError as error:
            await self._close_active()
            self._done = True
            if self._visible:
                raise ProviderAdmissionError(
                    "The interview stream stopped after output was shown."
                ) from error
            raise LLMTimeoutError(
                "Provider stream exceeded its deadline; outcome unknown"
            ) from error
        except Exception as error:
            await self._close_active()
            self._done = True
            if self._visible:
                raise ProviderAdmissionError(
                    "The interview stream failed after output was shown."
                ) from error
            raise
        if self._visible:
            self._done = True
            if declined:
                raise LLMContentFilteredError("The provider refused the response.")
            raise ProviderAdmissionError(
                "The provider truncated the interview response at its output limit."
            )
        reason = "refusal" if declined else "output_cap"
        _note_declined(self._slot, str(self._args["model"]), reason)
        if not await self._advance(reason, False):
            self._done = True
            raise ProviderAdmissionError(UNAVAILABLE)
        return True

    async def __anext__(self) -> Any:
        if self._done:
            raise StopAsyncIteration
        while True:
            switched, chunk = await self._read_chunk()
            if switched:
                continue
            if await self._handle_terminal(chunk):
                continue
            self._visible = self._visible or _visible_delta(chunk)
            self._answered = self._answered or _answer_delta(chunk)
            return chunk

    async def aclose(self) -> None:
        self._done = True
        await self._close_active()


def _output_limited(response: Any) -> bool:
    choices = (
        response.get("choices", ())
        if isinstance(response, dict)
        else getattr(response, "choices", ())
    )
    return any(
        (
            choice.get("finish_reason")
            if isinstance(choice, dict)
            else getattr(choice, "finish_reason", None)
        )
        in ("length", "max_tokens")
        for choice in choices
    )


async def _buffer(response: Any, refused: Callable[[Any], bool]) -> tuple[Any, bool, bool]:
    chunks: list[Any] = []
    declined = False
    limited = False
    size = 0
    try:
        async for chunk in response:
            declined = declined or refused(chunk)
            limited = limited or _output_limited(chunk)
            size += len(str(chunk))
            if size > 8 * 1024 * 1024 or len(chunks) >= 65536:
                raise LLMTimeoutError(
                    "Provider stream exceeded its bounded buffer; outcome unknown"
                )
            chunks.append(chunk)
    finally:
        close = getattr(response, "aclose", None)
        if close is not None:
            await close()
    return _BufferedStream(chunks), declined, limited


# A free route that is down would cost every call a full timeout. After this
# many failures in a row it is paused, and the next call after the pause tries
# it again: one more failure pauses it again.
_FREE_FAILURES_BEFORE_PAUSE: Final[int] = 3
_FREE_PAUSE_SECONDS: Final[float] = 600.0
# Failures in a row, per database. A restart forgets them.
_free_failures: dict[str, int] = {}


def _note_answer(path: str, slot: Slot, args: dict[str, Any]) -> None:
    """An answer from the free route ends its run of failures. A stream has
    not answered yet when it opens."""
    if slot == "openrouter" and not args.get("stream"):
        _free_failures.pop(path, None)


def _pause_free_route(path: str, model: str, error: Exception) -> float | None:
    """Count a free route failure and return when a pause it caused ends."""
    from co_scientist.platform.db import current_time

    status = getattr(error, "status_code", None)
    # A rejected request says nothing about whether the route is up.
    if isinstance(status, int) and 400 <= status < 500 and status != 408:
        return None
    _free_failures[path] = _free_failures.get(path, 0) + 1
    if _free_failures[path] < _FREE_FAILURES_BEFORE_PAUSE:
        return None
    # With no other provider, a pause would only fail calls that might succeed.
    if all(slot == "openrouter" for slot in available_slots(path).slots):
        return None
    until = current_time() + _FREE_PAUSE_SECONDS
    return exhaust_free_routes(path, until, reason="free_route_down", model=model)


# A rate limit with no reset hint is taken as per-minute; a catalog that
# could not be read is retried soon. Only a daily cap or a spent or rejected
# key blocks the free route to the end of the UTC day.
_FREE_RATE_LIMIT_BLOCK_SECONDS: Final[float] = 60.0
_FREE_CATALOG_BLOCK_SECONDS: Final[float] = 300.0


def _ineligible_reason(error: FreeModelEligibilityError) -> str:
    if isinstance(error, FreeCatalogUnavailableError):
        return "free_catalog_unavailable"
    return "free_route_unavailable"


def _free_route_block_until(error: Exception) -> float | None:
    """When the free route may be tried again after ``error``; None means the
    end of the UTC day.
    """
    from co_scientist.platform.db import current_time

    if isinstance(error, FreeCatalogUnavailableError):
        return current_time() + _FREE_CATALOG_BLOCK_SECONDS
    if getattr(error, "status_code", None) == 429 or is_rate_limited(error):
        reset = rate_limit_reset(error)
        if reset is None:
            return current_time() + _FREE_RATE_LIMIT_BLOCK_SECONDS
        resume_at, how = reset
        return None if how == "message_per_day" else resume_at
    return None


def _note_failure(path: str, slot: Slot, model: str, error: Exception, reason: str) -> None:
    """Block the free route when it failed, and log why the call moves on."""
    blocked = None
    if slot == "openrouter" and reason in ("free_catalog_unavailable", "provider_quota"):
        blocked = exhaust_free_routes(
            path, _free_route_block_until(error), reason=reason, model=model
        )
    elif slot == "openrouter" and reason == "free_route_error":
        blocked = _pause_free_route(path, model, error)
    log_provider_failure(slot=slot, model=model, error=error, reason=reason, blocked_until=blocked)


def _note_declined(slot: Slot, model: str, reason: str) -> None:
    """A refusal or cut-off answer raises nothing; without this line, a run it
    ends shows only "No model is available"."""
    logger.warning(
        "Provider %s gave no usable answer (%s)",
        slot,
        reason,
        extra=diagnostic_extra(
            "llm.response_declined",
            slot=slot,
            model=model,
            reason=reason,
            role=current_call_policy().role,
        ),
    )


def _note_last_failure(slot: Slot, model: str, error: Exception) -> None:
    """No other provider takes this call, so its cause would vanish behind "No
    model is available"."""
    log_provider_failure(slot=slot, model=model, error=error, reason="last_provider_failed")


def _free_route_error(slot: Slot, error: Exception) -> bool:
    """A free route that errors (an upstream 5xx, a dropped connection) moves
    the call to the next provider instead of failing it; refusals do not.
    """
    return slot == "openrouter" and not isinstance(error, (LLMContentFilteredError, ValueError))


def _provider_quota(error: Exception) -> bool:
    named = type(error).__name__ in {
        "RateLimitError",
        "AuthenticationError",
        "PermissionDeniedError",
    }
    if named:
        return True
    if type(error).__name__ == "HTTPStatusError":
        return getattr(getattr(error, "response", None), "status_code", None) in (
            401,
            402,
            403,
            429,
        )
    return getattr(error, "status_code", None) in (401, 402, 403, 429)


# Its only free host rate-limits most calls, so a run that stored it moves on.
_RETIRED_ROUTES = frozenset({"openrouter/z-ai/glm-5.3:free"})


def _model(slot: Slot, original: str) -> str:
    from co_scientist.core.config import DEFAULT_MODEL

    if slot == "openrouter":
        return (
            original
            if original.startswith("openrouter/")
            and is_free_route(original)
            and original not in _RETIRED_ROUTES
            else DEFAULT_MODEL
        )
    if slot == "anthropic":
        return HAIKU
    return _LUNA


def _choices(scope: RoutingScope, path: str) -> tuple[Slot, ...]:
    choices = available_slots(path).slots
    if scope.run_id is None:
        return choices
    with connect(path) as conn:
        run = conn.execute("SELECT 1 FROM runs WHERE id=?", (scope.run_id,)).fetchone()
    if run is None:
        raise ProviderAdmissionError(UNAVAILABLE)
    route = route_for_run(scope.run_id, path)
    if route is None:
        raise ProviderAdmissionError(UNAVAILABLE)
    choices = tuple(slot for slot in choices if slot != "azure" or route.azure_allowed)
    # A run stays on the paid provider it moved to, and returns to the free
    # route whenever that is available: a failed free call moves only itself.
    if route.slot != "openrouter" and route.slot in choices:
        free = tuple(slot for slot in choices if slot == "openrouter")
        choices = free + choices[choices.index(route.slot) :]
    return choices


async def _read_response(
    response: Any, args: dict[str, Any], slot: Slot, refused: Callable[[Any], bool]
) -> tuple[Any, bool, bool]:
    if not args.get("stream") or slot != "anthropic":
        return response, refused(response), _output_limited(response)
    try:
        return await asyncio.wait_for(
            _buffer(response, refused), timeout=float(args.get("timeout", 600))
        )
    except asyncio.TimeoutError as error:
        raise LLMTimeoutError("Provider stream exceeded its deadline; outcome unknown") from error


async def _read_routed_response(
    response: Any,
    args: dict[str, Any],
    slot: Slot,
    refused: Callable[[Any], bool],
    *,
    request: dict[str, Any],
    original: str,
    dispatch: Callable[[dict[str, Any], str], Awaitable[Any]],
    prepare: Callable[[dict[str, Any], str], dict[str, Any]],
    scope: RoutingScope,
    path: str,
    choices: tuple[Slot, ...],
    sticky: bool,
    role: str,
) -> tuple[Any, bool, bool]:
    if args.get("stream") and role == "interview":
        return (
            _InterviewRoutedStream(
                response,
                args,
                slot,
                choices[choices.index(slot) + 1 :],
                request=request,
                original=original,
                dispatch=dispatch,
                prepare=prepare,
                refused=refused,
                scope=scope,
                path=path,
                previous=slot,
                reason="unavailable",
                sticky=sticky,
                role=role,
            ),
            False,
            False,
        )
    return await _read_response(response, args, slot, refused)


async def routed_completion(
    request: dict[str, Any],
    original: str,
    *,
    dispatch: Callable[[dict[str, Any], str], Awaitable[Any]],
    prepare: Callable[[dict[str, Any], str], dict[str, Any]],
    refused: Callable[[Any], bool],
) -> Any:
    require_enabled()
    scope = _scope.get()
    if scope is None:
        return await dispatch(request, original)
    path = current_db_path()
    choices = _choices(scope, path)
    previous: Slot | None = None
    reason = "unavailable"
    sticky = True
    if scope.run_id is not None:
        route = route_for_run(scope.run_id, path)
        previous = route.slot if route else None
    for slot in choices:
        if previous is not None and slot != previous:
            _record_provider_switch(
                path,
                scope,
                previous,
                slot,
                reason,
                current_call_policy().role,
                sticky=sticky,
            )
        args = prepare(request, _model(slot, original))
        try:
            with (
                scoped_free_route(free_call_ceiling() if slot == "openrouter" else None),
                scoped_run_spending(scope.run_id),
            ):
                response = await dispatch(args, str(args["model"]))
                response, declined, limited = await _read_routed_response(
                    response,
                    args,
                    slot,
                    refused,
                    request=request,
                    original=original,
                    dispatch=dispatch,
                    prepare=prepare,
                    scope=scope,
                    path=path,
                    choices=choices,
                    sticky=sticky,
                    role=current_call_policy().role,
                )
            if declined or (limited and slot == "anthropic"):
                previous, reason, sticky = slot, "refusal" if declined else "output_cap", False
                _note_declined(slot, str(args["model"]), reason)
                continue
            _note_answer(path, slot, args)
            return response
        except (AnthropicCreditUnavailableError, OpenRouterCapacityError) as error:
            # Luna's long-context tier starts far higher; later calls return to Haiku.
            long = isinstance(error, AnthropicPromptTooLongError)
            previous, reason = slot, "long_context" if long else "credit_or_free_cap"
            sticky = sticky and not long
            _note_failure(path, slot, str(args["model"]), error, reason)
        except FreeModelEligibilityError as error:
            if slot != "openrouter":
                raise
            previous, reason = slot, _ineligible_reason(error)
            _note_failure(path, slot, str(args["model"]), error, reason)
        except Exception as error:
            if slot == "azure":
                _note_last_failure(slot, str(args["model"]), error)
                if isinstance(error, (ProviderAdmissionError, LLMTimeoutError)):
                    raise
                raise ProviderAdmissionError(UNAVAILABLE) from error
            if _provider_quota(error):
                reason = "provider_quota"
            elif _free_route_error(slot, error):
                reason = "free_route_error"
            else:
                _note_last_failure(slot, str(args["model"]), error)
                raise
            previous = slot
            _note_failure(path, slot, str(args["model"]), error, reason)
    raise ProviderAdmissionError(UNAVAILABLE)
