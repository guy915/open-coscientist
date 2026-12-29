from __future__ import annotations

import pytest
from co_scientist.api import spend_api
from co_scientist.core.config import settings
from co_scientist.platform.db import transaction
from co_scientist.platform.db.spend_view import spend_snapshot
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_view_requires_operator_token_and_stays_readable_when_kill_switch_is_off(
    isolated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    app.include_router(spend_api.router)
    monkeypatch.setattr(settings, "logs_admin_token", "test-operator")
    monkeypatch.setenv("LLM_ENABLED", "false")
    with TestClient(app) as client:
        assert client.get("/api/spend").status_code == 404
        assert client.get("/api/spend", headers={"X-Logs-Token": "wrong"}).status_code == 404
        reply = client.get("/api/spend", headers={"X-Logs-Token": "test-operator"})
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    assert "azure" not in reply.json()
    assert not reply.json()["anthropic"]["available"]
    assert reply.json()["anthropic"]["remaining_credit_usd"] == 100
    assert not reply.json()["openai"]["available"]


def test_current_credit_keeps_unknown_calls_from_earlier_cycles(isolated_db: str) -> None:
    with transaction(isolated_db) as conn:
        for receipt, cycle, amount, settled in (
            ("current", 100, 2_000_000, 1),
            ("old-paid", 0, 10_000_000, 1),
            ("old-unknown", 0, 3_000_000, 0),
        ):
            conn.execute(
                "INSERT INTO anthropic_credit (id,cycle_start,created_at,role,"
                "reserved_microusd,charged_microusd,settled,input_bound,output_bound,rates,"
                "prompt_tokens,output_tokens,cached_tokens,cache_write_tokens) "
                "VALUES (?,?,100,'claims',?,?,?,1000,1000,'{}',100,10,40,20)",
                (receipt, cycle, amount, amount, settled),
            )
        result = spend_snapshot(
            conn,
            credit_microusd={"openai": 100_000_000, "anthropic": 100_000_000},
            cycle_start=100,
            cycle_end=200,
        )
    # Anthropic's spend leaves OpenAI's credit alone.
    assert result["openai"]["remaining_credit_usd"] == 100
    credit = result["anthropic"]
    assert credit["cycle_spent_usd"] == 2
    assert credit["reserved_usd"] == 3
    assert credit["remaining_credit_usd"] == 95
    assert credit["usable_allowance_usd"] == 90
    assert result["cache_by_role"][0]["cost"] == 12
    # Rows settled before the refused column existed stay unmeasured.
    assert result["cache_by_role"][0]["refusal_measured_calls"] == 0


def test_refusals_are_counted_per_role_beside_the_cost(isolated_db: str) -> None:
    with transaction(isolated_db) as conn:
        for receipt, role, refused in (
            ("a", "safety", 1),
            ("b", "safety", 0),
            ("c", "goal_text", 0),
            ("d", "goal_text", None),
        ):
            conn.execute(
                "INSERT INTO anthropic_credit (id,cycle_start,created_at,role,"
                "reserved_microusd,charged_microusd,settled,input_bound,output_bound,rates,"
                "prompt_tokens,output_tokens,refused) "
                "VALUES (?,100,100,?,10,10,1,1000,1000,'{}',100,10,?)",
                (receipt, role, refused),
            )
        result = spend_snapshot(
            conn,
            credit_microusd={"anthropic": None},
            cycle_start=100,
            cycle_end=200,
        )
    counts = {
        row["role"]: (row["calls"], row["refusal_measured_calls"], row["refusals"])
        for row in result["cache_by_role"]
    }
    assert counts == {"goal_text": (2, 1, 0), "safety": (2, 2, 1)}
