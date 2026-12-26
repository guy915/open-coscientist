from __future__ import annotations

import os

from co_scientist.core.exceptions import UNAVAILABLE, ProviderAdmissionError


def require_enabled() -> None:
    """``LLM_ENABLED=false`` stops all model dispatch; it is read at each call."""
    value = os.getenv("LLM_ENABLED")
    # An unreadable value fails closed.
    if value is not None and value.lower() not in ("1", "true"):
        raise ProviderAdmissionError(UNAVAILABLE)
