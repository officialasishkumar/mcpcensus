"""Run the census: population -> fetch source -> extract -> per-server records.

Results stream to JSONL files so a run can be interrupted and resumed.
"""

from __future__ import annotations

import csv
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import lint, population, tokens
from .extract import clean_tool, detect_sdks, extract_dir, group_servers
from .github import GitHub, log

LARGE_REPO_KB = 20_000  # above this, look at the snapshot size first
MAX_SNAPSHOT_BYTES = 150_000_000  # larger snapshots: fetch only paths containing "mcp"


def write_population(rows: list[dict], path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = ["repo", "stars", "sources", "excluded", "language", "owner_type", "fork", "archived", "disk_kb", "pushed_at", "sha", "registry_names"]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([";".join(r[c]) if isinstance(r.get(c), list) else r.get(c) for c in cols])


def server_record(repo: dict, pkg: dict, ex: dict) -> dict:
    tools = pkg["tools"]
    clean = [clean_tool(t) for t in tools]
    per_tool = [tokens.count_tool(t) for t in clean]
    findings = lint.lint_tools(clean)
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.code] = counts.get(f.code, 0) + 1
    return {
        "repo": repo["repo"],
        "package": pkg["package"],
        "server_id": repo["repo"] + ("" if pkg["package"] == "." else "/" + pkg["package"]),
        "stars": repo["stars"],
        "sources": repo["sources"],
        "fetch_mode": repo.get("fetch_mode"),
        "owner_type": repo.get("owner_type"),
        "sha": repo["sha"],
        "languages": sorted({t.get("_lang") for t in tools}),
        "sdks": ex["sdks"],
        "tools": len(tools),
        "tokens": sum(per_tool),
        "max_tool_tokens": max(per_tool) if per_tool else 0,
        "unresolved_tools": sum(1 for t in tools if t.get("_unresolved")),
        "duplicate_definitions": pkg["duplicate_definitions"],
        "finding_counts": counts,
    }


def run(cache: Path, out: Path, min_stars: int = 100, registry_min_stars: int = 10, limit: int | None = None,
        workers: int = 2, refresh_population: bool = False, measure_min_stars: int = 100):
    gh = GitHub(cache)
    out.mkdir(parents=True, exist_ok=True)
    raw = out / "raw"
    raw.mkdir(exist_ok=True)
    pop_file = raw / "population.json"
    gz = raw / "population.json.gz"
    if not pop_file.exists() and gz.exists() and not refresh_population:
        import gzip

        pop_file.write_bytes(gzip.decompress(gz.read_bytes()))
    if pop_file.exists() and not refresh_population:
        pop = json.loads(pop_file.read_text())
    else:
        pop = population.build(gh, raw, min_stars=min_stars, registry_min_stars=registry_min_stars, use_cache=not refresh_population)
        pop_file.write_text(json.dumps(pop, indent=0))
    write_population(pop, out / "population.csv")
    todo = [r for r in pop if not r["excluded"] and (r["stars"] >= measure_min_stars or "vendor" in r["sources"])]
    if limit:
        todo = todo[:limit]
    log(f"population: {len(pop)} repos, {len(todo)} to measure")

    status_file = raw / "repos.jsonl"
    done = set()
    if status_file.exists():
        for line in status_file.read_text().splitlines():
            done.add(json.loads(line)["repo"])
    todo = [r for r in todo if r["repo"] not in done]
    log(f"{len(done)} already done, {len(todo)} remaining")

    def fetch(r):
        o, n = r["repo"].split("/", 1)
        try:
            if (r.get("disk_kb") or 0) > LARGE_REPO_KB:
                # disk usage includes history; decide on the size of the snapshot itself
                tree = gh.get(f"/repos/{o}/{n}/git/trees/{r['sha']}", {"recursive": "1"})
                size = sum(e.get("size", 0) for e in tree.get("tree", []) if e.get("type") == "blob")
                if tree.get("truncated") or size > MAX_SNAPSHOT_BYTES or "tree" not in tree:
                    r["fetch_mode"] = "mcp-paths"
                    d = gh.fetch_mcp_paths(o, n, r["sha"], cache / "src")
                else:
                    r["fetch_mode"] = "tarball-large"
                    d = gh.fetch_source(o, n, r["sha"], cache / "src")
            else:
                r["fetch_mode"] = "tarball"
                d = gh.fetch_source(o, n, r["sha"], cache / "src")
        except Exception as e:  # noqa: BLE001
            return r, None, f"fetch-error:{type(e).__name__}"
        return r, d, None if d else "fetch-failed"

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool, \
            open(status_file, "a") as st, open(raw / "servers.jsonl", "a") as sv, open(raw / "tools.jsonl", "a") as tl:
        for i, (r, d, err) in enumerate(pool.map(fetch, todo)):
            status = {"repo": r["repo"], "stars": r["stars"], "sha": r["sha"], "status": err or "ok", "fetch_mode": r.get("fetch_mode")}
            if d is not None:
                try:
                    ex = extract_dir(d) if detect_sdks(d)["sdks"] else None
                    if ex is None:
                        status["status"] = "no-mcp-sdk"
                except Exception as e:  # noqa: BLE001 - keep going, record it
                    ex = None
                    status["status"] = f"extract-error:{type(e).__name__}:{e}"[:200]
                if ex is not None:
                    status.update({"files": ex["files"], "sdks": ex["sdks"], "dropped_non_server_tools": ex["dropped_non_server_tools"], "other_languages": ex["other_languages"],
                                   "other_manifests": ex["other_manifests"], "errors": ex["errors"]})
                    has_sdk = bool(ex["sdks"])
                    servers = group_servers(ex)
                    if not servers:
                        status["status"] = "no-tools-found" if has_sdk else "no-mcp-sdk"
                    elif not has_sdk and not any(t.get("_lang") == "json" for t in ex["tools"]):
                        status["status"] = "tools-without-sdk"
                    else:
                        status["servers"] = len(servers)
                        for pkg in servers:
                            rec = server_record(r, pkg, ex)
                            sv.write(json.dumps(rec) + "\n")
                            for t in pkg["tools"]:
                                tl.write(json.dumps({"server_id": rec["server_id"], "stars": r["stars"], **t}) + "\n")
            st.write(json.dumps(status) + "\n")
            st.flush()
            sv.flush()
            tl.flush()
            if i % 20 == 0:
                log(f"[{i + 1}/{len(todo)}] {r['repo']} -> {status['status']} ({time.time() - t0:.0f}s, api calls {gh.calls})")
    log("census run complete")


def reextract(cache: Path, out: Path, repos: list[str]):
    """Re-run extraction for some repositories from the source cache (after an
    extractor fix) and replace their lines in results/raw/*.jsonl."""
    raw = out / "raw"
    pop = {r["repo"]: r for r in json.loads((raw / "population.json").read_text())}
    status = [json.loads(x) for x in (raw / "repos.jsonl").read_text().splitlines()]
    servers = [json.loads(x) for x in (raw / "servers.jsonl").read_text().splitlines()]
    tools = [json.loads(x) for x in (raw / "tools.jsonl").read_text().splitlines()]
    target = set(repos)
    servers = [s for s in servers if s["repo"] not in target]
    tools = [t for t in tools if "/".join(t["server_id"].split("/")[:2]) not in target]
    for st in status:
        if st["repo"] not in target:
            continue
        r = dict(pop[st["repo"]], fetch_mode=st.get("fetch_mode"))
        o, n = r["repo"].split("/", 1)
        base = cache / "src" / f"{o}__{n}"
        d = base / (r["sha"][:12] + ("-mcp" if r["fetch_mode"] == "mcp-paths" else ""))
        ex = extract_dir(d)
        for pkg in group_servers(ex):
            rec = server_record(r, pkg, ex)
            servers.append(rec)
            tools += [{"server_id": rec["server_id"], "stars": r["stars"], **t} for t in pkg["tools"]]
        log(f"re-extracted {r['repo']}")
    (raw / "servers.jsonl").write_text("".join(json.dumps(s) + "\n" for s in servers))
    (raw / "tools.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tools))
