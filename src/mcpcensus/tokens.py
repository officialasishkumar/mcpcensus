"""Token counting for MCP tool definitions.

A tool definition is counted as the compact JSON of the three fields a client
forwards to the model: ``name``, ``description`` and ``inputSchema``.
Annotations, titles and ``outputSchema`` are not counted, because the common
clients do not send them to the model.

Tokenizer: OpenAI ``o200k_base`` through ``tiktoken``. Other model families
use other tokenizers; the counts are a consistent yardstick, not an invoice.
"""

from __future__ import annotations

import json
from functools import lru_cache

TOKENIZER = "o200k_base"


@lru_cache(maxsize=1)
def _encoder():
    import tiktoken

    return tiktoken.get_encoding(TOKENIZER)


def count_text(text: str) -> int:
    if not text:
        return 0
    return len(_encoder().encode(text, disallowed_special=()))


def model_view(tool: dict) -> dict:
    """The part of a tool definition that reaches the model."""
    out = {"name": tool.get("name", "")}
    if tool.get("description"):
        out["description"] = tool["description"]
    out["inputSchema"] = tool.get("inputSchema") or {"type": "object"}
    return out


def serialize(tool: dict) -> str:
    return json.dumps(model_view(tool), ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def count_tool(tool: dict) -> int:
    return count_text(serialize(tool))


def count_tools(tools: list[dict]) -> int:
    return sum(count_tool(t) for t in tools)
