from __future__ import annotations

from typing import Any

from co_scientist.platform.db import Connection


def spend_snapshot(
    conn: Connection,
    *,
    now: float,
    credit_microusd: int | None,
    cycle_start: float | None,
    cycle_end: float | None,
) -> dict[str, Any]:
    # One read snapshot keeps the displayed remainder consistent with totals.
    spent, held = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN cycle_start=? AND settled=1 THEN charged_microusd END),0),"
        "COALESCE(SUM(CASE WHEN settled=0 THEN charged_microusd END),0) FROM anthropic_credit",
        (cycle_start,),
    ).fetchone()
    credit_left = max(0, credit_microusd - spent - held) if credit_microusd is not None else None
    cache: list[dict[str, Any]] = []
    cache.extend(
        {
            "currency": "USD",
            "role": row[0],
            "calls": row[1],
            "prompt_tokens": row[2],
            "cache_read_tokens": row[3],
            "cache_write_tokens": row[4],
            "cost": row[5] / 1_000_000,
            "refusal_measured_calls": row[6],
            "refusals": row[7],
        }
        for row in conn.execute(
            "SELECT role,COUNT(*),SUM(prompt_tokens),SUM(COALESCE(cached_tokens,0)),"
            "SUM(COALESCE(cache_write_tokens,0)),SUM(charged_microusd),COUNT(refused),"
            "COALESCE(SUM(refused),0) "
            "FROM anthropic_credit WHERE settled=1 GROUP BY role ORDER BY role"
        )
    )
    return {
        "anthropic": {
            "cycle_spent_usd": spent / 1_000_000,
            "reserved_usd": held / 1_000_000,
            "grant_usd": credit_microusd / 1_000_000 if credit_microusd is not None else None,
            "remaining_credit_usd": credit_left / 1_000_000 if credit_left is not None else None,
            "usable_allowance_usd": max(0, credit_microusd * 95 // 100 - spent - held) / 1_000_000
            if credit_microusd is not None
            else None,
            "reset_at": cycle_end,
        },
        "cache_by_role": cache,
    }
