"""A failed free call moves only itself, and a free route that stays down is
not waited on by every call."""

# Pytest fixtures imported from the provider order tests are named as arguments.
# ruff: noqa: F401, F811

from __future__ import annotations

from typing import Any

import httpx
import pytest
from co_scientist.core.config import DEFAULT_MODEL
from co_scientist.core.exceptions import LLMTimeoutError, ProviderAdmissionError
from co_scientist.platform.db import connect, llm_routes, transaction
from co_scientist.platform.llm import routing
from co_scientist.platform.llm.admission.service import scoped_client
from co_scientist.platform.llm.profile import HAIKU
from co_scientist.platform.llm.request.backend import LitellmBackend, using_backend
from co_scientist.platform.llm.request.transport import complete_request
from co_scientist.platform.llm.roles import scoped_call_policy

from tests.test_provider_order import _message, _ProviderError, path, providers

_DAY = 86400.0


class _Calls:
    """Sends one routed call at a time and records which models were asked."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.free_error: Exception | None = None
        self.models: list[str] = []

    async def __call__(self) -> str:
        """Returns the models this one call asked, joined."""
        start = len(self.models)

        async def dispatch(args: dict[str, Any], model: str) -> Any:
            self.models.append(model)
            if model == DEFAULT_MODEL and self.free_error is not None:
                raise self.free_error
            return {"choices": []}

        with routing.scoped_operator_routing(self.run_id):
            await routing.routed_completion(
                {"timeout": 2},
                DEFAULT_MODEL,
                dispatch=dispatch,
                prepare=lambda request, model: {**request, "model": model},
                refused=lambda response: False,
            )
        names = {DEFAULT_MODEL: "free", HAIKU: "haiku"}
        return "+".join(names.get(model, model) for model in self.models[start:])


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [20000 * _DAY + 100.0]
    monkeypatch.setattr(llm_routes, "current_time", lambda: now[0])
    monkeypatch.setattr("co_scientist.platform.db.current_time", lambda: now[0])
    monkeypatch.setattr("co_scientist.platform.llm.failure_log.time.time", lambda: now[0])
    return now


@pytest.fixture
def calls(providers: str, clock: list[float]) -> _Calls:
    routing._free_failures.clear()
    return _Calls(providers)


def _slot(db: str) -> str:
    with connect(db) as conn:
        return str(conn.execute("SELECT slot FROM llm_routes").fetchone()[0])


@pytest.mark.parametrize(
    "error", [LLMTimeoutError("deadline"), _ProviderError("upstream", 502)], ids=["slow", "502"]
)
async def test_one_free_failure_moves_only_that_call(
    path: str,
    calls: _Calls,
    error: Exception,
) -> None:
    calls.free_error = error
    assert await calls() == "free+haiku"
    calls.free_error = None
    assert await calls() == "free"
    assert _slot(path) == "openrouter"


async def test_a_free_route_that_stays_down_is_paused_and_retried(
    path: str,
    calls: _Calls,
    clock: list[float],
) -> None:
    calls.free_error = LLMTimeoutError("deadline")
    assert [await calls() for _ in range(3)] == ["free+haiku"] * 3
    # Paused: no call waits for another timeout.
    assert [await calls() for _ in range(20)] == ["haiku"] * 20
    clock[0] += 601
    # One try after the pause, then paused again at once.
    assert [await calls() for _ in range(3)] == ["free+haiku", "haiku", "haiku"]
    clock[0] += 601
    calls.free_error = None
    assert [await calls() for _ in range(2)] == ["free", "free"]
    # A success starts the count again.
    calls.free_error = LLMTimeoutError("deadline")
    assert [await calls() for _ in range(2)] == ["free+haiku"] * 2
    assert _slot(path) == "openrouter"


async def test_rejected_requests_do_not_pause_the_free_route(calls: _Calls) -> None:
    calls.free_error = _ProviderError("prompt too long", 400)
    assert [await calls() for _ in range(5)] == ["free+haiku"] * 5


async def test_the_daily_limit_stops_free_calls_until_the_next_day(
    path: str,
    calls: _Calls,
    clock: list[float],
) -> None:
    calls.free_error = _ProviderError(
        '{"error":{"message":"Rate limit exceeded: free-models-per-day","code":429}}', 429
    )
    assert await calls() == "free+haiku"
    calls.free_error = None
    clock[0] += 3600
    assert [await calls() for _ in range(5)] == ["haiku"] * 5
    clock[0] += _DAY
    assert await calls() == "free"
    assert _slot(path) == "openrouter"


async def test_a_spent_local_ceiling_skips_the_free_route(
    path: str,
    calls: _Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_OPENROUTER_CALLS_PER_DAY", "1")
    with transaction(path) as conn:
        llm_routes.reserve_free_call(conn, 1)
    assert [await calls() for _ in range(3)] == ["haiku"] * 3


async def test_a_per_minute_limit_skips_free_only_until_it_resets(
    calls: _Calls, clock: list[float]
) -> None:
    calls.free_error = _ProviderError("Rate limit exceeded", 429, {"retry-after": "30"})
    assert await calls() == "free+haiku"
    calls.free_error = None
    assert await calls() == "haiku"
    clock[0] += 31
    assert await calls() == "free"


async def test_a_run_admitted_on_haiku_returns_to_the_free_route(
    path: str,
    calls: _Calls,
) -> None:
    with transaction(path) as conn:
        conn.execute("UPDATE llm_routes SET slot='anthropic'")
    assert [await calls() for _ in range(2)] == ["free", "free"]
    assert _slot(path) == "openrouter"


async def test_a_run_that_left_haiku_for_luna_still_tries_free_first(
    path: str,
    calls: _Calls,
) -> None:
    with transaction(path) as conn:
        conn.execute("UPDATE llm_routes SET slot='azure'")
    calls.free_error = LLMTimeoutError("deadline")
    assert await calls() == "free+azure/gpt-6-luna-2026-09-22"


async def test_the_only_provider_is_never_paused(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY")
    calls.free_error = LLMTimeoutError("deadline")
    for _ in range(5):
        with pytest.raises(ProviderAdmissionError):
            await calls()
    calls.free_error = None
    assert await calls() == "free"


async def test_a_free_host_that_times_out_is_paused_through_the_real_sdk(
    path: str, providers: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    routing._free_failures.clear()
    hosts: list[str] = []

    async def send(
        client: httpx.AsyncClient, request: httpx.Request, **kwargs: Any
    ) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "openrouter.ai":
            raise httpx.ReadTimeout("free host gave nothing", request=request)
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, request=request, json={"input_tokens": 20})
        return httpx.Response(200, request=request, json=_message(refused=False))

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    request = {
        "model": DEFAULT_MODEL,
        "messages": [{"role": "user", "content": "goal"}],
        "max_tokens": 1000,
    }
    with (
        using_backend(LitellmBackend()),
        scoped_client("owner", db_path=path),
        routing.scoped_operator_routing(providers),
        scoped_call_policy("safety"),
    ):
        for _ in range(5):
            answer = await complete_request(request, DEFAULT_MODEL, byok=False, timeout_seconds=1)
            assert answer.choices[0].message.content == "Subscriber answer"
    # Three calls wait for the free host; the pause spares the other two.
    assert hosts.count("openrouter.ai") == 3
    assert _slot(path) == "openrouter"
