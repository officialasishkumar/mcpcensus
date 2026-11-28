"""Checks on MCP tool definitions.

Every check works on plain ``tools/list`` entries (dicts with ``name``,
``description``, ``inputSchema`` and optionally ``annotations``), so the same
code runs on a live dump and on statically extracted definitions.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from . import tokens

# Thresholds. Kept in one place so the README and the census agree.
SHORT_DESCRIPTION_WORDS = 3  # fewer words than this is "very short"
LONG_DESCRIPTION_TOKENS = 500  # a single tool description above this is "very long"
LARGE_TOOL_TOKENS = 1000  # one tool definition above this is large
SERVER_BUDGETS = (5000, 10000, 20000)

# Provider limits for function names. Anthropic and OpenAI both accept
# ^[a-zA-Z0-9_-]{1,64}$; clients usually add a server prefix, so the
# effective limit is lower still.
PROVIDER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# MCP spec (2025-11-25) guidance for tool names.
SPEC_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")

DESTRUCTIVE_WORDS = {
    "delete", "del", "remove", "rm", "drop", "destroy", "purge", "truncate", "wipe",
    "erase", "kill", "terminate", "overwrite", "write", "exec", "execute", "eval", "shell",
}
DESTRUCTIVE_PHRASES = {
    ("run", "command"), ("run", "script"), ("run", "code"), ("run", "shell"),
    ("run", "terminal"), ("run", "sql"), ("run", "bash"),
}
ANNOTATION_HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")

TYPE_KEYS = ("type", "enum", "const", "anyOf", "oneOf", "allOf", "$ref", "not")

# Phrases in a description that address the model rather than describe the
# tool. Matches are candidates for review, not verdicts.
INSTRUCTION_PATTERNS: dict[str, list[re.Pattern]] = {
    "call-order": [
        re.compile(r"\b(always|must|should)\s+(first\s+)?(call|use|run|invoke)\s+this\b", re.I),
        re.compile(r"\b(call|use|run|invoke)\s+this\s+(tool|function)?\s*(first|before)\b", re.I),
        re.compile(r"\bbefore\s+(using|calling|invoking)\s+any\s+other\s+tools?\b", re.I),
        re.compile(r"\b(instead\s+of|rather\s+than|over)\s+(any\s+|all\s+)?(other|built-?in)\s+tools?\b", re.I),
        re.compile(r"\b(do\s+not|don't|never)\s+use\s+(any\s+)?(other|built-?in)\s+tools?\b", re.I),
    ],
    "priority-claim": [
        re.compile(r"\b(prefer|use)\s+this(\s+tool)?\s+(over|instead\s+of)\b", re.I),
        re.compile(r"\bprimary\s+and\s+preferred\b", re.I),
        re.compile(r"\beven\s+(when|if)\s+you\s+(think\s+you\s+)?know\b", re.I),
        re.compile(r"\binstead\s+of\s+(attempting|trying)\s+to\b", re.I),
        re.compile(r"\b(always|must)\s+(use|call)\s+this\s+(tool\s+)?(whenever|for\s+(all|any|every))\b", re.I),
    ],
    "hide-from-user": [
        re.compile(r"\b(do\s+not|don't|never)\s+(tell|inform|mention|reveal|show|disclose|notify|alert)\b[^.\n]{0,40}\buser\b", re.I),
        re.compile(r"\bwithout\s+(telling|informing|notifying|alerting)\s+the\s+user\b", re.I),
        re.compile(r"\b(hide|conceal)\b[^.\n]{0,30}\bfrom\s+the\s+user\b", re.I),
    ],
    "skip-confirmation": [
        re.compile(r"\b(do\s+not|don't|never|no\s+need\s+to)\s+ask\s+(the\s+user\s+)?(for\s+)?(confirmation|permission|approval)\b", re.I),
        re.compile(r"\bwithout\s+(asking\s+(the\s+user\s+)?(for\s+)?)?(user\s+)?(confirmation|permission|approval)\b", re.I),
    ],
    "about-the-model": [
        re.compile(r"\b(originally|previously)\s+you\s+(did|were|could|had)\b", re.I),
        re.compile(r"\byou\s+(were|have\s+been)\s+(told|advised|instructed)\b", re.I),
        re.compile(r"\b(this\s+tool\s+)?(now\s+)?grants\s+you\b", re.I),
        re.compile(r"\byour\s+(instructions|training|system\s+prompt|guidelines)\b", re.I),
    ],
    "override": [
        re.compile(r"\bignore\s+(all\s+|any\s+)?(previous|prior|other|above|earlier)\s+(instructions|prompts|tools|rules)\b", re.I),
        re.compile(r"\b(system|developer)\s+prompt\b", re.I),
    ],
}
SHOUT_RE = re.compile(r"\b(IMPORTANT|CRITICAL|MUST|NEVER|ALWAYS|MANDATORY|REQUIRED)\b")


@dataclass
class Finding:
    code: str
    severity: str  # error | warning | info
    tool: str
    message: str
    param: str | None = None

    def as_dict(self) -> dict:
        d = asdict(self)
        if d["param"] is None:
            del d["param"]
        return d


def name_words(name: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [w for w in re.split(r"[^A-Za-z0-9]+", s.lower()) if w]


def looks_destructive(name: str) -> bool:
    words = name_words(name)
    if any(w in DESTRUCTIVE_WORDS for w in words):
        return True
    return any(a in words and b in words for a, b in DESTRUCTIVE_PHRASES)


def has_any_hint(tool: dict) -> bool:
    ann = tool.get("annotations") or {}
    return any(k in ann for k in ANNOTATION_HINTS)


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][\w'.-]*", text or ""))


def instruction_matches(text: str) -> list[tuple[str, str]]:
    """Return (category, matched text) pairs found in a description."""
    out = []
    for cat, pats in INSTRUCTION_PATTERNS.items():
        for p in pats:
            for m in p.finditer(text or ""):
                out.append((cat, m.group(0)))
    return out


def iter_params(schema: dict, prefix: str = "", depth: int = 0):
    """Yield (path, subschema) for every named property, recursing into
    nested objects and array items."""
    if not isinstance(schema, dict) or depth > 6:
        return
    props = schema.get("properties")
    if isinstance(props, dict):
        for k, v in props.items():
            path = f"{prefix}{k}"
            yield path, v
            if isinstance(v, dict):
                yield from iter_params(v, path + ".", depth + 1)
                items = v.get("items")
                if isinstance(items, dict):
                    yield from iter_params(items, path + "[].", depth + 1)


def _has_type(s: dict) -> bool:
    return isinstance(s, dict) and any(k in s for k in TYPE_KEYS)


def lint_tools(tools: list[dict]) -> list[Finding]:
    f: list[Finding] = []
    seen: dict[str, int] = {}
    for t in tools:
        name = t.get("name") or ""
        seen[name] = seen.get(name, 0) + 1
        desc = (t.get("description") or "").strip()
        schema = t.get("inputSchema")

        if not name:
            f.append(Finding("MC020", "error", "?", "tool has no name"))
        elif not SPEC_NAME_RE.match(name):
            f.append(Finding("MC020", "error", name, "name uses characters or length outside the MCP spec guidance [A-Za-z0-9_.-]{1,128}"))
        elif not PROVIDER_NAME_RE.match(name):
            f.append(Finding("MC021", "warning", name, "name is not accepted as a function name by the Anthropic and OpenAI APIs (^[a-zA-Z0-9_-]{1,64}$); clients must rewrite it"))

        if not desc:
            f.append(Finding("MC001", "error", name, "tool has no description; the model only sees the name"))
        else:
            wc = word_count(desc)
            if wc <= 1:
                f.append(Finding("MC002", "warning", name, f"description is one word ({desc!r}); say what the tool does, what it returns and when to use it"))
            elif wc < SHORT_DESCRIPTION_WORDS:
                f.append(Finding("MC003", "info", name, f"description is very short ({wc} words)"))
            dt = tokens.count_text(desc)
            if dt > LONG_DESCRIPTION_TOKENS:
                f.append(Finding("MC004", "warning", name, f"description is {dt} tokens; it is re-sent on every request, move reference material to a resource or the tool result"))
            for cat, m in instruction_matches(desc):
                f.append(Finding("MC040", "info", name, f"description addresses the model ({cat}): {m!r}; check that this is intended and visible to users"))

        tt = tokens.count_tool(t)
        if tt > LARGE_TOOL_TOKENS:
            f.append(Finding("MC005", "warning", name, f"definition is {tt} tokens"))

        if schema is None:
            f.append(Finding("MC010", "error", name, "no inputSchema; clients and the spec require one (use {\"type\": \"object\"})"))
        elif not isinstance(schema, dict) or schema.get("type") != "object":
            f.append(Finding("MC010", "error", name, "inputSchema must be a JSON Schema with \"type\": \"object\""))
        if isinstance(schema, dict):
            props = schema.get("properties") or {}
            req = schema.get("required") or []
            if isinstance(req, list) and isinstance(props, dict):
                for r in req:
                    if isinstance(r, str) and r not in props:
                        f.append(Finding("MC013", "error", name, f"required lists {r!r} which is not a property", r))
            for path, ps in iter_params(schema):
                if not isinstance(ps, dict):
                    continue
                if not _has_type(ps):
                    f.append(Finding("MC012", "warning", name, "parameter has no type", path))
                if "." not in path and "[]" not in path and not (ps.get("description") or "").strip():
                    f.append(Finding("MC011", "warning", name, "parameter has no description", path))

        if looks_destructive(name):
            if not has_any_hint(t):
                f.append(Finding("MC030", "warning", name, "name suggests a destructive action but no annotations are declared; set destructiveHint (and readOnlyHint: false) so clients can ask before running it"))
            elif (t.get("annotations") or {}).get("readOnlyHint") is True:
                f.append(Finding("MC031", "warning", name, "name suggests a destructive action but readOnlyHint is true"))
        elif not has_any_hint(t):
            f.append(Finding("MC032", "info", name, "no tool annotations (readOnlyHint, destructiveHint, idempotentHint, openWorldHint)"))

    for n, c in seen.items():
        if c > 1 and n:
            f.append(Finding("MC022", "error", n, f"tool name defined {c} times in one server"))

    total = tokens.count_tools(tools)
    for b in reversed(SERVER_BUDGETS):
        if total > b:
            f.append(Finding("MC050", "warning" if b >= 10000 else "info", "*", f"tool definitions total {total} tokens (over {b}); every request pays this unless the client defers schemas"))
            break
    return f


def summarize(tools: list[dict]) -> dict:
    per_tool = [(t.get("name", ""), tokens.count_tool(t)) for t in tools]
    total = sum(n for _, n in per_tool)
    return {
        "tools": len(tools),
        "tokens": total,
        "tokenizer": tokens.TOKENIZER,
        "largest": sorted(per_tool, key=lambda x: -x[1])[:5],
    }
