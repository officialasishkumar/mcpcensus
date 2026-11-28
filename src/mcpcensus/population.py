"""Build the population of MCP server repositories to measure."""

from __future__ import annotations

import gzip
import json
import re
import time
import urllib.parse
import urllib.request
from importlib import resources
from pathlib import Path

from .github import GitHub, log

REGISTRY = "https://registry.modelcontextprotocol.io/v0/servers"
TOPICS = ["mcp-server", "mcp-servers", "model-context-protocol", "modelcontextprotocol", "mcp"]
GH_URL = re.compile(r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/#?].*)?$", re.I)

# Libraries, SDKs, clients and directories: they are not servers even when
# their examples define tools.
NOT_SERVERS = {
    "modelcontextprotocol/typescript-sdk", "modelcontextprotocol/python-sdk", "modelcontextprotocol/go-sdk",
    "modelcontextprotocol/rust-sdk", "modelcontextprotocol/java-sdk", "modelcontextprotocol/csharp-sdk",
    "modelcontextprotocol/kotlin-sdk", "modelcontextprotocol/swift-sdk", "modelcontextprotocol/ruby-sdk",
    "modelcontextprotocol/php-sdk", "modelcontextprotocol/inspector", "modelcontextprotocol/registry",
    "modelcontextprotocol/modelcontextprotocol", "modelcontextprotocol/create-python-server",
    "modelcontextprotocol/create-typescript-server", "modelcontextprotocol/ext-apps",
    "jlowin/fastmcp", "prefecthq/fastmcp", "punkpeye/fastmcp", "mark3labs/mcp-go", "metoro-io/mcp-golang",
    "punkpeye/awesome-mcp-servers", "wong2/awesome-mcp-servers", "appcypher/awesome-mcp-servers",
    "lastmile-ai/mcp-agent", "mcp-use/mcp-use", "langchain-ai/langchain-mcp-adapters", "cloudflare/agents",
    "vercel/mcp-handler", "QuantGeekDev/mcp-framework", "basicmachines-co/open-source-mcp",
    "microsoft/mcp-for-beginners", "liaokongVFX/MCP-Chinese-Getting-Started-Guide",
}


def _gh_repo(url: str | None) -> str | None:
    if not url:
        return None
    m = GH_URL.search(url.strip())
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}".rstrip(".")


def fetch_registry(out: Path, use_cache=True) -> list[dict]:
    """Download every latest server entry from the official registry."""
    if use_cache and out.exists():
        with gzip.open(out, "rt") as f:
            return [json.loads(line) for line in f]
    entries = []
    cursor = None
    seen: set = set()
    while True:
        params = {"limit": 100, "version": "latest"}
        if cursor:
            params["cursor"] = cursor
        url = REGISTRY + "?" + urllib.parse.urlencode(params)
        for attempt in range(6):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mcpcensus/0.1"}), timeout=60) as r:
                    data = json.loads(r.read())
                break
            except Exception as e:  # noqa: BLE001 - retry any network failure
                log(f"registry: {e}; retry")
                time.sleep(5 * (attempt + 1))
        else:
            raise RuntimeError("registry unreachable")
        entries += data.get("servers", [])
        nxt = (data.get("metadata") or {}).get("nextCursor")
        if not nxt or nxt == cursor or nxt in seen:
            break
        seen.add(nxt)
        cursor = nxt
        if len(entries) % 2000 < 100:
            log(f"registry: {len(entries)} entries")
        time.sleep(0.2)
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wt") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")
    return entries


def registry_repos(entries: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for e in entries:
        s = e.get("server", e)
        repo = s.get("repository") or {}
        r = _gh_repo(repo.get("url")) if repo.get("source", "github") in ("github", None, "") else None
        if not r:
            continue
        d = out.setdefault(r.lower(), {"repo": r, "registry_names": [], "subfolders": []})
        d["registry_names"].append(s.get("name"))
        if repo.get("subfolder"):
            d["subfolders"].append(repo["subfolder"])
    return out


def _search(gh: GitHub, q: str) -> list[dict]:
    items = []
    for page in range(1, 11):
        data = gh.get("/search/repositories", {"q": q, "sort": "stars", "order": "desc", "per_page": 100, "page": page})
        time.sleep(2.2)  # search API: 30 requests/minute
        batch = data.get("items", [])
        items += batch
        if len(batch) < 100:
            break
    return items


def search_topic(gh: GitHub, topic: str, min_stars: int, extra: str = "") -> list[dict]:
    """All repositories with this topic and at least min_stars, splitting
    star ranges so each query stays under the 1,000-result cap."""
    out = []
    ranges = [(min_stars, None)]
    while ranges:
        lo, hi = ranges.pop()
        star = f"stars:>={lo}" if hi is None else f"stars:{lo}..{hi}"
        q = f"topic:{topic} {star} fork:false {extra}".strip()
        head = gh.get("/search/repositories", {"q": q, "per_page": 1})
        time.sleep(2.2)
        total = head.get("total_count", 0)
        if total > 1000 and (hi is None or hi - lo > 1):
            top = hi if hi is not None else lo * 64
            mid = (lo + top) // 2
            ranges.append((lo, mid))
            ranges.append((mid + 1, hi))
            continue
        out += _search(gh, q)
    return out


def vendor_repos() -> list[str]:
    txt = resources.files("mcpcensus").joinpath("vendors.txt").read_text()
    return [ln.split("#")[0].strip() for ln in txt.splitlines() if ln.split("#")[0].strip()]


META_FIELDS = """nameWithOwner stargazerCount isFork isArchived diskUsage pushedAt description
  primaryLanguage { name } owner { login __typename } parent { nameWithOwner }
  defaultBranchRef { name target { oid } } repositoryTopics(first: 20) { nodes { topic { name } } }"""


def repo_metadata(gh: GitHub, repos: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(repos), 40):
        chunk = repos[i: i + 40]
        parts = []
        for j, r in enumerate(chunk):
            o, n = r.split("/", 1)
            parts.append(f'r{j}: repository(owner: {json.dumps(o)}, name: {json.dumps(n)}) {{ {META_FIELDS} }}')
        data = gh.graphql("query { " + "\n".join(parts) + " rateLimit { remaining } }")
        d = data.get("data") or {}
        for j, r in enumerate(chunk):
            node = d.get(f"r{j}")
            if node:
                out[r.lower()] = node
        if i and i % 400 == 0:
            log(f"metadata {i}/{len(repos)}")
    return out


def build(gh: GitHub, data_dir: Path, min_stars: int = 100, registry_min_stars: int = 10, use_cache=True) -> list[dict]:
    """Return the candidate repositories, de-duplicated, with metadata."""
    reg = fetch_registry(data_dir / "registry.jsonl.gz", use_cache=use_cache)
    log(f"registry entries: {len(reg)}")
    reg_repos = registry_repos(reg)
    cands: dict[str, dict] = {}
    for k, v in reg_repos.items():
        cands.setdefault(k, {"repo": v["repo"], "sources": set()})["sources"].add("registry")
        cands[k]["registry_names"] = v["registry_names"]
    for topic in TOPICS:
        items = search_topic(gh, topic, min_stars)
        log(f"topic:{topic} >= {min_stars} stars: {len(items)}")
        for it in items:
            if topic in ("mcp", "model-context-protocol", "modelcontextprotocol"):
                text = f"{it.get('full_name')} {it.get('description') or ''}".lower()
                if "server" not in text and "mcp-server" not in (it.get("topics") or []):
                    continue
            k = it["full_name"].lower()
            cands.setdefault(k, {"repo": it["full_name"], "sources": set()})["sources"].add("github-topic")
    for r in vendor_repos():
        cands.setdefault(r.lower(), {"repo": r, "sources": set()})["sources"].add("vendor")
    log(f"candidates before metadata: {len(cands)}")
    meta = repo_metadata(gh, [c["repo"] for c in cands.values()])
    final: dict[str, dict] = {}
    for k, c in cands.items():
        m = meta.get(k)
        if not m:
            continue
        name = m["nameWithOwner"]
        key = name.lower()
        rec = final.get(key)
        if rec is None:
            rec = {"repo": name, "sources": set(), "registry_names": []}
            final[key] = rec
        rec["sources"] |= c["sources"]
        rec["registry_names"] += c.get("registry_names", [])
        rec.update({
            "stars": m["stargazerCount"], "fork": m["isFork"], "archived": m["isArchived"],
            "disk_kb": m["diskUsage"], "pushed_at": m["pushedAt"], "owner_type": m["owner"]["__typename"],
            "language": (m.get("primaryLanguage") or {}).get("name"),
            "parent": (m.get("parent") or {}).get("nameWithOwner"),
            "branch": (m.get("defaultBranchRef") or {}).get("name"),
            "sha": ((m.get("defaultBranchRef") or {}).get("target") or {}).get("oid"),
            "description": (m.get("description") or "")[:200],
            "topics": [n["topic"]["name"] for n in (m.get("repositoryTopics") or {}).get("nodes", [])],
        })
    out = []
    for rec in final.values():
        rec["sources"] = sorted(rec["sources"])
        rec["excluded"] = None
        if rec["fork"]:
            rec["excluded"] = "fork"
        elif rec["archived"]:
            rec["excluded"] = "archived"
        elif rec["repo"].lower() in {x.lower() for x in NOT_SERVERS}:
            rec["excluded"] = "library-or-list"
        elif not rec.get("sha"):
            rec["excluded"] = "empty"
        elif rec["sources"] == ["registry"] and rec["stars"] < registry_min_stars:
            rec["excluded"] = f"registry-only-under-{registry_min_stars}-stars"
        out.append(rec)
    out.sort(key=lambda r: -r["stars"])
    return out
