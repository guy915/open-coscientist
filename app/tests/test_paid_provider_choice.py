"""OpenAI and Anthropic credit take turns: whichever plan is paid for this
month has it, and nobody tells the app which one that is."""

# Pytest fixtures imported from the provider order tests are named as arguments.
# ruff: noqa: F401, F811

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from co_scientist.core.config import DEFAULT_MODEL
from co_scientist.core.exceptions import ProviderAdmissionError
from co_scientist.platform.db import connect
from co_scientist.platform.llm.admission import credit
from co_scientist.platform.llm.admission.service import scoped_client
from co_scientist.platform.llm.request.backend import LitellmBackend, using_backend
from co_scientist.platform.llm.request.transport import complete_request
from co_scientist.platform.llm.roles import CallRole, scoped_call_policy
from co_scientist.platform.llm.routing import scoped_operator_routing

from tests.test_provider_order import _message, path, providers

_HOUR = 3600.0
_OPENAI_EMPTY = {
    "error": {
        "message": "Your API credit balance is exhausted.",
        "type": "insufficient_quota",
        "param": None,
        "code": "credit_balance_exhausted",
    }
}
_ANTHROPIC_EMPTY = {
    "type": "error",
    "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API.",
    },
}


def _openai_answer(output_tokens: int = 2) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-6-luna",
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Luna answer", "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 2000,
            "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 1000},
            "output_tokens": output_tokens,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 2000 + output_tokens,
        },
    }


class _Providers:
    """Both provider APIs, each with or without credit."""

    def __init__(self, run_id: str, db: str) -> None:
        self.run_id = run_id
        self.db = db
        self.funded = {"openai", "anthropic"}
        self.openai_error: tuple[int, dict[str, Any]] = (429, _OPENAI_EMPTY)
        self.output_tokens = 2
        self.prompt_count = 20
        self.asked: list[str] = []
        self.bodies: list[dict[str, Any]] = []

    async def send(
        self, client: httpx.AsyncClient, request: httpx.Request, **kwargs: Any
    ) -> httpx.Response:
        if request.url.path.endswith("count_tokens"):
            return httpx.Response(200, request=request, json={"input_tokens": self.prompt_count})
        slot = request.url.host.split(".")[1]
        self.asked.append(slot)
        self.bodies.append(json.loads(request.content))
        if slot == "openai":
            if slot in self.funded:
                return httpx.Response(200, request=request, json=_openai_answer(self.output_tokens))
            status, body = self.openai_error
            return httpx.Response(status, request=request, json=body)
        if slot in self.funded:
            return httpx.Response(200, request=request, json=_message(refused=False))
        return httpx.Response(400, request=request, json=_ANTHROPIC_EMPTY)

    async def __call__(self, role: CallRole = "generation", content: str = "goal " * 500) -> str:
        """Returns the providers one call asked, joined."""
        start = len(self.asked)
        request = {
            "model": DEFAULT_MODEL,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": 1000,
            "temperature": 0.7,
            "drop_params": True,
        }
        with (
            using_backend(LitellmBackend()),
            scoped_client("owner", db_path=self.db),
            scoped_operator_routing(self.run_id),
            scoped_call_policy(role),
        ):
            await complete_request(request, DEFAULT_MODEL, byok=False, timeout_seconds=5)
        return "+".join(self.asked[start:])


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1_800_000_000.0]
    monkeypatch.setattr(credit, "current_time", lambda: now[0])
    monkeypatch.setattr("co_scientist.platform.db.admission.current_time", lambda: now[0])
    return now


@pytest.fixture
def ask(
    path: str, providers: str, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> _Providers:
    # The free route is out of the way; these calls need a paid provider.
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai")
    fake = _Providers(providers, path)

    async def send(client: httpx.AsyncClient, request: httpx.Request, **kwargs: Any) -> Any:
        return await fake.send(client, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    return fake


def _ledger(db: str) -> list[tuple[Any, ...]]:
    with connect(db) as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT provider,charged_microusd,settled FROM anthropic_credit ORDER BY rowid"
            )
        ]


async def test_calls_follow_the_credit_from_one_provider_to_the_other_and_back(
    path: str, ask: _Providers, clock: list[float]
) -> None:
    # OpenAI's plan is paid for this month.
    ask.funded = {"openai"}
    assert [await ask() for _ in range(3)] == ["openai"] * 3
    # Next month it is Anthropic's. One refused call finds out.
    ask.funded = {"anthropic"}
    assert [await ask() for _ in range(3)] == ["openai+anthropic", "anthropic", "anthropic"]
    # The empty provider is left alone while the other one answers.
    clock[0] += 20 * 24 * _HOUR
    assert [await ask() for _ in range(3)] == ["anthropic"] * 3
    # And back.
    ask.funded = {"openai"}
    assert [await ask() for _ in range(3)] == ["anthropic+openai", "openai", "openai"]
    assert {provider for provider, _, settled in _ledger(path) if not settled} == set()


async def test_both_empty_providers_are_asked_again_after_an_hour(
    ask: _Providers, clock: list[float]
) -> None:
    ask.funded = set()
    for _ in range(2):
        with pytest.raises(ProviderAdmissionError):
            await ask()
    assert ask.asked == ["openai", "anthropic"]
    ask.funded = {"openai"}
    clock[0] += _HOUR + 1
    assert await ask() == "anthropic+openai"
    assert await ask() == "openai"


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (429, {"error": {"message": "Limit", "type": "x", "code": "project_spend_limit_exceeded"}}),
        (401, {"error": {"message": "Incorrect API key", "code": "invalid_api_key"}}),
    ],
    ids=["spend limit", "revoked key"],
)
async def test_a_spend_limit_or_revoked_key_also_closes_the_provider(
    ask: _Providers, status: int, body: dict[str, Any]
) -> None:
    ask.funded = {"anthropic"}
    ask.openai_error = (status, body)
    assert [await ask() for _ in range(2)] == ["openai+anthropic", "anthropic"]


async def test_a_plain_rate_limit_moves_only_that_call(ask: _Providers) -> None:
    ask.funded = {"anthropic"}
    ask.openai_error = (429, {"error": {"message": "Rate limit reached for requests"}})
    assert await ask() == "openai+anthropic"
    with connect(ask.db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM anthropic_credit_state").fetchone()[0] == 0


async def test_a_run_keeps_its_paid_provider_and_can_still_leave_it(
    path: str, ask: _Providers
) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE llm_routes SET slot='anthropic'")
    assert await ask() == "anthropic"
    ask.funded = {"openai"}
    assert await ask() == "anthropic+openai"


async def test_a_prompt_too_long_for_haiku_goes_to_luna(path: str, ask: _Providers) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE llm_routes SET slot='anthropic'")
    ask.prompt_count = 100_001
    assert await ask() == "openai"


async def test_luna_gets_the_role_effort_and_is_charged_its_own_prices(
    path: str, ask: _Providers
) -> None:
    for role in ("generation", "ranking", "claims"):
        await ask(role)
    assert [body["reasoning"]["effort"] for body in ask.bodies] == ["medium", "low", "none"]
    body = ask.bodies[0]
    assert body["model"] == "gpt-6-luna"
    assert body["store"] is False
    assert "temperature" not in body
    # 1,000 tokens read from cache, 1,000 written, 2 answered.
    assert _ledger(path) == [("openai", 136, 1)] * 3


async def test_a_cut_off_luna_answer_moves_the_call_on(ask: _Providers) -> None:
    ask.output_tokens = 18_000
    assert await ask() == "openai+anthropic"


async def test_openai_spend_limit_here_leaves_anthropic_open(
    ask: _Providers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_MONTHLY_CREDIT_USD", "0.001")
    assert await ask() == "anthropic"
