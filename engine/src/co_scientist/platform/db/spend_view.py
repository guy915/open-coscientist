from __future__ import annotations

from typing import Any

from co_scientist.platform.db import Connection
from co_scientist.platform.db.credit_ledger import PaidSlot


def _credit(
    conn: Connection,
    provider: PaidSlot,
    grant: int | None,
    cycle_start: float | None,
    cycle_end: float | None,
) -> dict[str, Any]:
    spent, held = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN cycle_start=? AND settled=1 THEN charged_microusd END),0),"
        "COALESCE(SUM(CASE WHEN settled=0 THEN charged_microusd END),0) FROM anthropic_credit "
        "WHERE provider=?",
        (cycle_start, provider),
    ).fetchone()
    left = max(0, grant - spent - held) if grant is not None else None
    return {
        "cycle_spent_usd": spent / 1_000_000,
        "reserved_usd": held / 1_000_000,
        "grant_usd": grant / 1_000_000 if grant is not None else None,
        "remaining_credit_usd": left / 1_000_000 if left is not None else None,
        "usable_allowance_usd": max(0, grant * 95 // 100 - spent - held) / 1_000_000
        if grant is not None
        else None,
        "reset_at": cycle_end,
    }


def spend_snapshot(
    conn: Connection,
    *,
    credit_microusd: dict[PaidSlot, int | None],
    cycle_start: float | None,
    cycle_end: float | None,
) -> dict[str, Any]:
    # The caller's one read transaction keeps the remainders consistent with
    # the totals.
    return {
        **{
            provider: _credit(conn, provider, grant, cycle_start, cycle_end)
            for provider, grant in credit_microusd.items()
        },
        "cache_by_role": [
            {
                "provider": row[0],
                "currency": "USD",
                "role": row[1],
                "calls": row[2],
                "prompt_tokens": row[3],
                "cache_read_tokens": row[4],
                "cache_write_tokens": row[5],
                "cost": row[6] / 1_000_000,
                "refusal_measured_calls": row[7],
                "refusals": row[8],
            }
            for row in conn.execute(
                "SELECT provider,role,COUNT(*),SUM(prompt_tokens),SUM(COALESCE(cached_tokens,0)),"
                "SUM(COALESCE(cache_write_tokens,0)),SUM(charged_microusd),COUNT(refused),"
                "COALESCE(SUM(refused),0) "
                "FROM anthropic_credit WHERE settled=1 GROUP BY provider,role "
                "ORDER BY provider,role"
            )
        ],
    }
