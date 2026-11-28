"""Render the markdown tables used in RESULTS.md from summary.json and the
validation comparison. Hand-written prose lives in RESULTS.md itself."""

from __future__ import annotations

import json
from pathlib import Path


def _table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---:" if i else "---" for i in range(len(header))) + "|"]
    for r in rows:
        out.append("| " + " | ".join(f"{x:,}" if isinstance(x, int) else str(x) for x in r) + " |")
    return "\n".join(out)


def render(out: Path) -> str:
    S = json.loads((out / "summary.json").read_text())
    parts = []
    parts.append("### Tools per server\n\n" + _table(["tools", "servers"], [[k, v] for k, v in S["tools_histogram"].items()]))
    parts.append("### Tool-definition tokens per server\n\n" + _table(["tokens", "servers"], [[k, v] for k, v in S["tokens_histogram"].items()]))
    parts.append("### Largest servers by tool-definition tokens\n\n" + _table(
        ["server", "stars", "tools", "tokens"], [[f"`{a}`", b, c, d] for a, b, c, d in S["top_by_tokens"][:20]]))
    parts.append("### The 40 most-starred servers measured\n\n" + _table(
        ["server", "stars", "tools", "tokens", "tools with unresolved parts"], [[f"`{a}`", b, c, d, e] for a, b, c, d, e in S["top_by_stars"]]))
    parts.append("### Tool names shared by the most servers\n\n" + _table(
        ["tool name", "servers"], [[f"`{n}`", c] for n, c in S["collisions"]["top"][:20]]))
    parts.append("### Annotation hints by language\n\n" + _table(
        ["language", "tools", "with any hint", "%"], [[k, v["tools"], v["with"], v["pct"]] for k, v in sorted(S["annotations"]["by_language"].items(), key=lambda x: -x[1]["tools"])]))
    parts.append("### Lint findings across all servers\n\n" + _table(
        ["code", "findings", "servers with at least one"], [[k, v, S["servers_with_finding"].get(k, 0)] for k, v in S["finding_counts"].items()]))
    vp = out / "validation" / "comparison.json"
    if vp.exists():
        V = json.loads(vp.read_text())
        rows = []
        for c in V:
            r = c["matched_static_tokens"] / c["matched_live_tokens"] if c["matched_live_tokens"] else 0
            rows.append([c["id"], c.get("package") or "", c["live_tools"], c["static_tools"], c["matched"], c["live_tokens"],
                         c["matched_live_tokens"], c["matched_static_tokens"], f"{r:.3f}", f"{c['desc_equal']}/{c['matched']}"])
        parts.append("### Validation: live `tools/list` vs static extraction\n\n" + _table(
            ["server", "package", "live tools", "static tools", "live tools found statically", "live tokens",
             "live tokens (matched)", "static tokens (matched)", "static/live", "identical descriptions"], rows))
    md = "\n\n".join(parts) + "\n"
    (out / "tables.md").write_text(md)
    return md
