"""Command line interface.

  mcpcensus lint PATH        lint a tools/list JSON dump or a server source directory
  mcpcensus extract DIR      print statically extracted tools as a tools/list result
  mcpcensus census run       discover, fetch and measure the population
  mcpcensus census analyze   compute tables and numbers from a run
  mcpcensus validate ...     compare static extraction with live tools/list dumps
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import lint, tokens

SEV_ORDER = {"error": 0, "warning": 1, "info": 2}


def load_tools(path: Path) -> tuple[list[dict], dict]:
    """Load tools from a JSON dump (tools/list result, JSON-RPC response or a
    bare list) or by static extraction from a source directory."""
    if path.is_dir():
        from .extract import clean_tool, extract_dir, group_servers

        ex = extract_dir(path)
        servers = group_servers(ex, split_min=10**9)
        tools = [clean_tool(t) for s in servers for t in s["tools"]]
        unresolved = [t["name"] for s in servers for t in s["tools"] if t.get("_unresolved")]
        return tools, {"source": "static", "sdks": ex["sdks"], "unresolved": unresolved,
                       "locations": {t["name"]: t["_src"] for s in servers for t in s["tools"]}}
    data = json.loads(path.read_text())
    if isinstance(data, dict) and "result" in data:
        data = data["result"]
    if isinstance(data, dict):
        data = data.get("tools", [])
    if not isinstance(data, list):
        raise SystemExit(f"{path}: expected a tools/list result")
    return data, {"source": "dump"}


def cmd_lint(a) -> int:
    tools, meta = load_tools(Path(a.path))
    findings = lint.lint_tools(tools)
    if a.ignore:
        ign = set(a.ignore.split(","))
        findings = [f for f in findings if f.code not in ign]
    min_sev = SEV_ORDER[a.min_severity]
    findings = [f for f in findings if SEV_ORDER[f.severity] <= min_sev]
    summ = lint.summarize(tools)
    if a.json:
        print(json.dumps({"summary": summ, "meta": {k: v for k, v in meta.items() if k != "locations"},
                          "findings": [f.as_dict() for f in findings]}, indent=2))
    else:
        print(f"{summ['tools']} tools, {summ['tokens']:,} tokens of tool definitions per request ({tokens.TOKENIZER})")
        if summ["largest"]:
            print("largest: " + ", ".join(f"{n} ({c:,})" for n, c in summ["largest"]))
        if meta.get("unresolved"):
            print(f"note: {len(meta['unresolved'])} tool(s) had parts the static extractor could not resolve; "
                  "lint a live tools/list dump for exact numbers")
        locs = meta.get("locations", {})
        for f in sorted(findings, key=lambda f: (SEV_ORDER[f.severity], f.code, f.tool)):
            where = ""
            if f.tool in locs:
                where = f"  [{locs[f.tool]['file']}:{locs[f.tool]['line']}]"
            target = f.tool + (f".{f.param}" if f.param else "")
            print(f"{f.severity:7} {f.code} {target}: {f.message}{where}")
        n_err = sum(1 for f in findings if f.severity == "error")
        n_warn = sum(1 for f in findings if f.severity == "warning")
        print(f"\n{n_err} error(s), {n_warn} warning(s)")
    if any(f.severity == "error" for f in findings):
        return 1
    if a.strict and any(f.severity == "warning" for f in findings):
        return 1
    return 0


def cmd_extract(a) -> int:
    from .extract import clean_tool, extract_dir, group_servers

    ex = extract_dir(Path(a.dir))
    servers = group_servers(ex, split_min=a.split if a.split else 10**9)
    if a.raw:
        print(json.dumps({"servers": servers, "sdks": ex["sdks"], "files": ex["files"]}, indent=2, default=str))
    else:
        tools = [clean_tool(t) for s in servers for t in s["tools"]]
        print(json.dumps({"tools": tools}, indent=2, ensure_ascii=False))
    return 0


def cmd_census(a) -> int:
    if a.action == "run":
        from . import census

        census.run(Path(a.cache), Path(a.out), min_stars=a.min_stars, registry_min_stars=a.registry_min_stars,
                   limit=a.limit, workers=a.workers, refresh_population=a.refresh, measure_min_stars=a.measure_min_stars)
    elif a.action == "analyze":
        from . import analyze

        from . import report

        analyze.main(Path(a.out))
        report.render(Path(a.out))
    return 0


def cmd_validate(a) -> int:
    from . import validate

    if a.dump:
        validate.run_dumps(Path(a.spec), Path(a.dumps), a.only.split(",") if a.only else None, a.force)
    return validate.main(Path(a.dumps), Path(a.cache), Path(a.out))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="mcpcensus", description="Measure and lint MCP server tool definitions.")
    sub = p.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("lint", help="lint a tools/list JSON dump or a source directory")
    pl.add_argument("path")
    pl.add_argument("--json", action="store_true", help="machine-readable output")
    pl.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    pl.add_argument("--min-severity", choices=list(SEV_ORDER), default="warning")
    pl.add_argument("--ignore", help="comma-separated finding codes to skip")
    pl.set_defaults(fn=cmd_lint)

    pe = sub.add_parser("extract", help="statically extract tool definitions from a source directory")
    pe.add_argument("dir")
    pe.add_argument("--raw", action="store_true", help="include source locations and unresolved parts")
    pe.add_argument("--split", type=int, default=0, help="split into packages when at least N define tools")
    pe.set_defaults(fn=cmd_extract)

    pc = sub.add_parser("census", help="run or analyze the census")
    pc.add_argument("action", choices=["run", "analyze"])
    pc.add_argument("--cache", default=".cache")
    pc.add_argument("--out", default="results")
    pc.add_argument("--min-stars", type=int, default=100)
    pc.add_argument("--registry-min-stars", type=int, default=10)
    pc.add_argument("--limit", type=int)
    pc.add_argument("--measure-min-stars", type=int, default=100,
                    help="measure repositories with at least this many stars, plus every vendor repository")
    pc.add_argument("--workers", type=int, default=2)
    pc.add_argument("--refresh", action="store_true", help="rebuild the population from the network")
    pc.set_defaults(fn=cmd_census)

    pv = sub.add_parser("validate", help="compare static extraction with live tools/list dumps")
    pv.add_argument("--spec", default="validation/servers.json")
    pv.add_argument("--dump", action="store_true", help="run servers in Docker to dump tools/list first (trusted servers only)")
    pv.add_argument("--only", help="comma-separated spec ids")
    pv.add_argument("--force", action="store_true", help="re-dump even if a dump exists")
    pv.add_argument("--dumps", default="results/validation/dumps")
    pv.add_argument("--cache", default=".cache")
    pv.add_argument("--out", default="results/validation")
    pv.set_defaults(fn=cmd_validate)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
