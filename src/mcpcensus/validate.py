"""Ground truth for the static extractor.

``dump``: start a trusted MCP server inside a Docker container (no
credentials, no host mounts, 2 GB memory cap), speak JSON-RPC over stdio,
save the exact ``tools/list`` result.

``main`` (``mcpcensus validate``): statically extract the same servers from
source at the matching commit and compare tool names and token counts.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path

from . import tokens

PROTOCOL = "2025-06-18"


def _send(p, msg):
    p.stdin.write((json.dumps(msg) + "\n").encode())
    p.stdin.flush()


def _recv(p, want_id, deadline):
    buf = b""
    while time.time() < deadline:
        r, _, _ = select.select([p.stdout], [], [], 1.0)
        if not r:
            if p.poll() is not None:
                break
            continue
        chunk = os.read(p.stdout.fileno(), 1 << 16)
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"{"):
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == want_id:
                return msg
    raise TimeoutError(f"no response to id {want_id}")


def tools_list(cmd: list[str], timeout: float = 300) -> dict:
    """Run cmd (which must speak MCP over stdio) and return all tools."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + timeout
    try:
        _send(p, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "mcpcensus", "version": "0.1"}}})
        init = _recv(p, 1, deadline)
        _send(p, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools, cursor, rid = [], None, 2
        while True:
            params = {"cursor": cursor} if cursor else {}
            _send(p, {"jsonrpc": "2.0", "id": rid, "method": "tools/list", "params": params})
            res = _recv(p, rid, deadline)
            if "error" in res:
                raise RuntimeError(res["error"])
            tools += res["result"].get("tools", [])
            cursor = res["result"].get("nextCursor")
            rid += 1
            if not cursor:
                break
        return {"serverInfo": init.get("result", {}).get("serverInfo"),
                "protocolVersion": init.get("result", {}).get("protocolVersion"), "tools": tools}
    finally:
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()


def docker_cmd(name: str, image: str, args: list[str], env: dict | None = None) -> list[str]:
    cmd = ["docker", "run", "-i", "--rm", "--name", name, "--memory", "2g", "--cpus", "2",
           "--security-opt", "no-new-privileges", "--cap-drop", "ALL"]
    for k, v in (env or {}).items():
        cmd += ["-e", f"{k}={v}"]
    return cmd + [image] + args


def dump(spec: dict, out_dir: Path) -> Path:
    name = "mcpcensus-validate-" + spec["id"]
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    cmd = docker_cmd(name, spec["image"], spec["args"], spec.get("env"))
    print("running:", " ".join(cmd), file=sys.stderr)
    try:
        res = tools_list(cmd, timeout=spec.get("timeout", 600))
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    res["spec"] = spec
    res["dumped_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{spec['id']}.json"
    path.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    return path


def compare(static_tools: list[dict], live_tools: list[dict]) -> dict:
    s = {t["name"]: t for t in static_tools}
    live = {t["name"]: t for t in live_tools}
    both = sorted(set(s) & set(live))
    rows = []
    for n in both:
        st, lt = tokens.count_tool(s[n]), tokens.count_tool(live[n])
        rows.append({"name": n, "static": st, "live": lt,
                     "desc_equal": (s[n].get("description") or "").strip() == (live[n].get("description") or "").strip(),
                     "params_equal": sorted((s[n].get("inputSchema") or {}).get("properties", {}) or {}) ==
                     sorted((live[n].get("inputSchema") or {}).get("properties", {}) or {})})
    st_total = sum(tokens.count_tool(t) for t in static_tools)
    lv_total = sum(tokens.count_tool(t) for t in live_tools)
    return {
        "live_tools": len(live), "static_tools": len(s), "matched": len(both),
        "only_live": sorted(set(live) - set(s)), "only_static": sorted(set(s) - set(live)),
        "live_tokens": lv_total, "static_tokens": st_total,
        "token_ratio": round(st_total / lv_total, 4) if lv_total else None,
        "matched_live_tokens": sum(r["live"] for r in rows), "matched_static_tokens": sum(r["static"] for r in rows),
        "desc_equal": sum(r["desc_equal"] for r in rows), "params_equal": sum(r["params_equal"] for r in rows),
        "per_tool": rows,
    }


def run_dumps(spec_file: Path, dumps: Path, only: list[str] | None = None, force: bool = False) -> None:
    """Dump tools/list for every spec (one container at a time)."""
    for spec in json.loads(spec_file.read_text()):
        if only and spec["id"] not in only:
            continue
        if (dumps / f"{spec['id']}.json").exists() and not force:
            continue
        try:
            p = dump(spec, dumps)
            print(f"{spec['id']}: {len(json.loads(p.read_text())['tools'])} tools", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 - report and continue with the next server
            print(f"{spec['id']}: FAILED {e}", file=sys.stderr)


def main(dumps: Path, cache: Path, out: Path) -> int:
    from .extract import clean_tool, extract_dir, group_servers
    from .github import GitHub

    gh = GitHub(cache)
    results = []
    for path in sorted(dumps.glob("*.json")):
        d = json.loads(path.read_text())
        spec = d["spec"]
        o, n = spec["repo"].split("/")
        src = gh.fetch_source(o, n, spec["sha"], cache / "src")
        sub = Path(src) / spec.get("subdir", "")
        ex = extract_dir(sub)
        servers = group_servers(ex, split_min=10**9)
        st = [clean_tool(t) for s in servers for t in s["tools"]]
        live = d["tools"]
        if spec.get("static_filter"):
            st = [t for t in st if t["name"] in {x["name"] for x in live} or not spec["static_filter"] == "live-names"]
        c = compare(st, live)
        c.update({"id": spec["id"], "repo": spec["repo"], "sha": spec["sha"], "subdir": spec.get("subdir", ""),
                  "package": spec.get("package"), "version": (d.get("serverInfo") or {}).get("version")})
        results.append(c)
        print(f"{spec['id']:24} live {c['live_tools']:3} static {c['static_tools']:3} matched {c['matched']:3}  "
              f"tokens live {c['live_tokens']:6} static {c['static_tokens']:6} ratio {c['token_ratio']}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "comparison.json").write_text(json.dumps(results, indent=1))
    return 0
