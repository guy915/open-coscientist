from __future__ import annotations

import calendar
import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any, Final

from co_scientist.core.exceptions import ProviderAdmissionError
from co_scientist.platform.db import connect, current_time, transaction
from co_scientist.platform.db.credit_ledger import (
    STATE_KEYS,
    UNAVAILABLE,
    CreditRecord,
    CreditReservation,
    CreditUnavailableError,
    PaidSlot,
    disable_credit,
)
from co_scientist.platform.db.llm_routes import lift_free_pause
from co_scientist.platform.llm.admission.switch import require_enabled
from co_scientist.platform.llm.profile import HAIKU, LUNA, model_profile
from co_scientist.platform.llm.roles import current_call_policy

# In order of preference while neither has run out.
PAID_MODELS: Final[dict[PaidSlot, str]] = {"openai": LUNA, "anthropic": HAIKU}
# A provider that runs out is asked again after this. New credit or a raised
# limit can arrive any day, and a refused call costs nothing.
_EXHAUSTED_HOLD_SECONDS = 3600.0
_blocked: set[tuple[str, PaidSlot]] = set()
_lock = threading.Lock()


def cycle_bounds(now: float, day: int) -> tuple[float, float]:
    if type(day) is not int or not 1 <= day <= 31:
        raise ProviderAdmissionError(UNAVAILABLE)
    current = datetime.fromtimestamp(now, timezone.utc)

    def boundary(offset: int) -> float:
        months = current.year * 12 + current.month - 1 + offset
        year, month = divmod(months, 12)
        month += 1
        actual_day = min(day, calendar.monthrange(year, month)[1])
        return datetime(year, month, actual_day, tzinfo=timezone.utc).timestamp()

    offset = 0 if now >= boundary(0) else -1
    return boundary(offset), boundary(offset + 1)


@dataclass(frozen=True)
class CreditConfig:
    credit: int
    limit: int
    cycle_start: float
    cycle_end: float


def paid_slot(model: Any) -> PaidSlot | None:
    """The slot whose credit pays for ``model`` as named here or on the wire."""
    name = str(model).replace("/responses/", "/")
    return next((slot for slot, paid in PAID_MODELS.items() if paid == name), None)


def credit_config(provider: PaidSlot) -> CreditConfig:
    require_enabled()
    try:
        credit = Decimal(os.getenv(f"{provider.upper()}_MONTHLY_CREDIT_USD", "100"))
        if not credit.is_finite() or credit <= 0:
            raise InvalidOperation
        limit = int((credit * 950_000).to_integral_value(rounding=ROUND_FLOOR))
        if not 0 < limit < 2**63:
            raise InvalidOperation
        # One day for every provider: this month bounds spend here; the provider
        # itself says when its credit is gone.
        day = int(os.getenv("ANTHROPIC_BILLING_RESET_DAY", "7"))
        start, end = cycle_bounds(current_time(), day)
    except (InvalidOperation, ValueError) as error:
        raise CreditUnavailableError(UNAVAILABLE) from error
    return CreditConfig(int(credit * 1_000_000), limit, start, end)


def _disabled_until(path: str, provider: PaidSlot) -> float:
    with connect(path) as conn:
        state = conn.execute(
            "SELECT disabled_until FROM anthropic_credit_state WHERE slot=?",
            (STATE_KEYS[provider],),
        ).fetchone()
    return float(state[0]) if state else 0.0


def open_paid_slots(path: str) -> list[PaidSlot]:
    """The paid providers that have a key and credit, best first.

    The one that ran out last goes last. So calls stay on one provider until
    its credit ends, move to the other, and return only when that one ends too:
    credit can move between providers without anyone changing a setting.
    """
    slots: list[PaidSlot] = []
    for provider in PAID_MODELS:
        if not os.getenv(f"{provider.upper()}_API_KEY"):
            continue
        try:
            require_credit_available(path, provider)
        except ProviderAdmissionError:
            continue
        slots.append(provider)
    if len(slots) > 1:
        slots.sort(key=lambda provider: _disabled_until(path, provider))
    return slots


def require_credit_available(
    path: str, provider: PaidSlot, *, dispatch: bool = False
) -> CreditConfig:
    config = credit_config(provider)
    disabled_until = _disabled_until(path, provider)
    with _lock:
        if (path, provider) in _blocked:
            raise CreditUnavailableError(UNAVAILABLE)
    with connect(path) as conn:
        charged = conn.execute(
            "SELECT COALESCE(SUM(charged_microusd),0) FROM anthropic_credit "
            "WHERE provider=? AND (cycle_start=? OR settled=0)",
            (provider, config.cycle_start),
        ).fetchone()[0]
    if (
        current_time() < disabled_until
        or charged > config.limit
        or (charged == config.limit and not dispatch)
    ):
        raise CreditUnavailableError(UNAVAILABLE)
    return config


def mark_credit_exhausted(path: str, provider: PaidSlot) -> None:
    with transaction(path, durable=True) as conn:
        disable_credit(conn, provider, current_time() + _EXHAUSTED_HOLD_SECONDS)
    if not open_paid_slots(path):
        with transaction(path) as conn:
            lift_free_pause(conn)


def block_credit(path: str, provider: PaidSlot) -> None:
    with _lock:
        _blocked.add((path, provider))


def prepare_credit(request: dict[str, Any], tokens: int, path: str) -> CreditReservation | None:
    provider = paid_slot(request.get("model"))
    if provider is None:
        return None
    config = require_credit_available(path, provider)
    output = request.get("max_completion_tokens", request.get("max_tokens"))
    if type(output) is not int or output <= 0:
        raise ProviderAdmissionError(UNAVAILABLE)
    inputs = tokens - output
    price = model_profile(PAID_MODELS[provider]).price
    if price is None or price.long_context is None:
        raise ProviderAdmissionError(UNAVAILABLE)
    # Count-token responses are estimates. Reserve at the higher tier and
    # full cache-write rate; real inclusive usage settles the correct tier.
    high = price.long_context
    amount = int(
        (
            inputs * Decimal(str(high.cache_write_usd_per_million))
            + output * Decimal(str(high.completion_usd_per_million))
        ).to_integral_value(rounding=ROUND_CEILING)
    )
    return CreditReservation(
        provider,
        config.cycle_start,
        config.cycle_end,
        config.limit,
        amount,
        current_call_policy().role,
        inputs,
        output,
        credit_rates(provider),
    )


def credit_rates(provider: PaidSlot) -> str:
    price = model_profile(PAID_MODELS[provider]).price
    if price is None or price.long_context is None:
        raise ProviderAdmissionError(UNAVAILABLE)
    return json.dumps(
        {
            "long_above": price.long_context_above,
            **{
                tier: {
                    "input": str(item.prompt_usd_per_million),
                    "output": str(item.completion_usd_per_million),
                    "cached": str(item.cached_prompt_usd_per_million),
                    "write": str(item.cache_write_usd_per_million),
                }
                for tier, item in (("short", price), ("long", price.long_context))
            },
        }
    )


def usage_cost(prompt: int, output: int, *, cached: int, written: int, rates: str) -> int:
    values = (prompt, output, cached, written)
    if any(type(value) is not int or value < 0 for value in values) or cached + written > prompt:
        raise ProviderAdmissionError(UNAVAILABLE)
    saved = json.loads(rates)
    price = saved["long" if prompt > saved["long_above"] else "short"]
    amount = (
        (prompt - cached - written) * Decimal(price["input"])
        + cached * Decimal(price["cached"])
        + written * Decimal(price["write"])
        + output * Decimal(price["output"])
    )
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def credit_settlement(
    row: CreditRecord,
    *,
    prompt: int | None,
    output: int | None,
    cached: int | None,
    written: int | None,
) -> tuple[int, int, int, int, int] | None:
    if row.settled:
        return None
    if row.provider == "openai" and written is None and prompt is not None:
        # The SDK drops OpenAI's cache write count. OpenAI writes nearly all of a
        # prompt it has not read back, so price the rest as written.
        written = prompt - (cached or 0)
    if any(type(value) is not int or value < 0 for value in (prompt, output, cached, written)):
        return None
    assert prompt is not None and output is not None and cached is not None and written is not None
    if prompt > row.input_bound or output > row.output_bound:
        raise ProviderAdmissionError(UNAVAILABLE)
    return (
        usage_cost(prompt, output, cached=cached, written=written, rates=row.rates),
        prompt,
        output,
        cached,
        written,
    )
