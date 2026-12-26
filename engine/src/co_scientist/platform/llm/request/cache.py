from __future__ import annotations

from typing import Any

from co_scientist.core.exceptions import ProviderAdmissionError
from co_scientist.core.prompt_cache import CacheablePrompt
from co_scientist.platform.llm.roles import current_call_policy

HAIKU = "anthropic/claude-haiku-5-5"


def apply_prompt_cache(request: dict[str, Any], model: str) -> None:
    if model != HAIKU:
        return
    messages = []
    for message in request.get("messages", ()):
        content = message.get("content")
        if isinstance(content, CacheablePrompt):
            ends = (content.run_end, content.item_end, len(content))
            blocks = []
            start = 0
            for index, end in enumerate(ends):
                text = str(content)[start:end]
                if text:
                    block: dict[str, Any] = {"type": "text", "text": text}
                    # Only sibling calls re-read the run block. An item block is
                    # read back only on a retry, too rarely to repay its write.
                    if index == 0:
                        block["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
                    blocks.append(block)
                start = end
            message = {**message, "content": blocks}
        messages.append(message)
    count = sum(
        bool(block.get("cache_control"))
        for message in messages
        if isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict)
    )
    automatic = bool(request.get("tools")) or current_call_policy().role in ("chat", "interview")
    if count + int(automatic) > 4:
        raise ProviderAdmissionError("Too many prompt cache boundaries")
    request["messages"] = messages
    if automatic:
        request["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
