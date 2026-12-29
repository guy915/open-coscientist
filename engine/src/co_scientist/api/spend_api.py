from __future__ import annotations

import os
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from co_scientist.api.operator_access import is_operator
from co_scientist.core.async_bridge import off_loop
from co_scientist.core.exceptions import ProviderAdmissionError
from co_scientist.platform.db import connect, current_time
from co_scientist.platform.db.spend_view import spend_snapshot
from co_scientist.platform.llm.admission.credit import PAID_MODELS, cycle_bounds
from co_scientist.platform.llm.routing import available_slots

router = APIRouter(tags=["operations"])


def _configured_money(name: str, default: str = "") -> int | None:
    try:
        value = Decimal(os.getenv(name, default))
        if not value.is_finite() or value <= 0:
            return None
        amount = int((value * 1_000_000).to_integral_value(rounding=ROUND_FLOOR))
        return amount if 0 < amount < 2**63 else None
    except InvalidOperation:
        return None


@router.get("/api/spend")
@off_loop
def get_spend(request: Request, response: Response) -> dict[str, Any]:
    if not is_operator(request):
        raise HTTPException(404, "not found")
    response.headers["Cache-Control"] = "no-store"
    now = current_time()
    start: float | None
    end: float | None
    try:
        start, end = cycle_bounds(now, int(os.getenv("ANTHROPIC_BILLING_RESET_DAY", "7")))
    except (ValueError, ProviderAdmissionError):
        start, end = None, None
    with connect() as conn:
        conn.execute("BEGIN")
        snapshot = spend_snapshot(
            conn,
            credit_microusd={
                provider: _configured_money(f"{provider.upper()}_MONTHLY_CREDIT_USD", "100")
                if start is not None
                else None
                for provider in PAID_MODELS
            },
            cycle_start=start,
            cycle_end=end,
        )
        path = str(conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        slots = available_slots(path).slots
    except ProviderAdmissionError:
        slots = ()
    for provider in PAID_MODELS:
        snapshot[provider]["available"] = provider in slots
    return snapshot
