"""Walk a source tree, run the per-language extractors, group tools into servers."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import goextract, jsextract, pyextract, rsextract
from .cparse import FileCtx, Project

JS_EXT = {".ts", ".tsx", ".mts", ".cts", ".js", ".mjs", ".cjs", ".jsx"}
LANG_EXT = {".py": "py", ".go": "go", ".rs": "rs", **{e: "js" for e in JS_EXT}}
OTHER_EXT = {".java": "java", ".kt": "kotlin", ".cs": "csharp", ".rb": "ruby", ".php": "php", ".swift": "swift"}
MANIFESTS = ("package.json", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "go.mod", "Cargo.toml",
             "pom.xml", "build.gradle", "build.gradle.kts", "wrangler.toml", "wrangler.jsonc", "wrangler.json")
SKIP_DIRS = {"node_modules", ".git", "dist", "build", "out", ".next", "coverage", "vendor", "__pycache__", ".venv", "venv",
             "test", "tests", "__tests__", "spec", "specs", "e2e", "examples", "example", "docs", "doc", "fixtures",
             "__fixtures__", "__mocks__", "mocks", "benchmark", "benchmarks", "bench", "scripts", "site-packages", ".github",
             "target", "testdata", "playground", "samples", "sample", "demo", "demos", "evals", "eval", "website", "templates"}
MAX_FILE_BYTES = 400_000
MAX_FILES_PER_LANG = 4000

SDK_PATTERNS = {
    "js": re.compile(r'"(@modelcontextprotocol/(sdk|server)|fastmcp|mcp-framework|@mastra/mcp|mcp-use|xmcp|mcp-handler|@vercel/mcp-adapter|tmcp|@cloudflare/agents|agents|@hono/mcp)"'),
    "py": re.compile(r'(?<![\w-])(mcp|fastmcp)(\[[\w,]+\])?\s*([<>=~!]=?|"|\'|$|,|\s)', re.M),
    "go": re.compile(r"(mark3labs/mcp-go|modelcontextprotocol/go-sdk|metoro-io/mcp-golang|ThinkInAIXYZ/go-mcp)"),
    "rs": re.compile(r"^\s*(rmcp|mcp-server|rust-mcp-sdk|mcp-core)\s*=", re.M),
}


# Code that runs an MCP *server* (as opposed to a client, or an agent with its
# own internal tools).
SERVER_MARKERS = {
    "js": re.compile(r"McpServer|@modelcontextprotocol/(?:sdk/server|server)\b|FastMCP|createMcpHandler|McpAgent|ListToolsRequestSchema|mcp-framework|from ['\"]xmcp|registerTool\("),
    "py": re.compile(r"FastMCP|MCPServer|from mcp\.server|import mcp\.server|mcp\.server\.|\.list_tools\(\)"),
    "go": re.compile(r"NewMCPServer|\.NewServer\(|\.AddTool\(|mcp-go/server"),
    "rs": re.compile(r"ServerHandler|tool_router|#\[tool\b"),
    "json": re.compile(r"inputSchema"),
}


JS_TOOL_HINT = re.compile(r"inputSchema|input_schema|\.tool\(|registerTool|addTool|parameters\s*:|argsShape|toolName")
IDENT_RE = re.compile(r"[A-Za-z_$][\w$]{2,}")
DECL_RE = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?(?:const|let|var|enum|function|async\s+function)\s+([A-Za-z_$][\w$]*)", re.M)


def _skip_file(name: str) -> bool:
    low = name.lower()
    return (low.endswith((".d.ts", ".min.js", ".test.ts", ".spec.ts", ".test.js", ".spec.js", "_test.go", ".test.tsx", ".bundle.js"))
            or low.startswith(("test_",)) or low.endswith("_test.py") or low == "conftest.py")


def walk(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            yield Path(dirpath) / fn


def read_text(p: Path) -> str | None:
    try:
        if p.stat().st_size > MAX_FILE_BYTES:
            return None
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def detect_sdks(root: Path) -> dict:
    """Which MCP server SDKs the manifests under root depend on."""
    found: dict[str, list[str]] = {}
    others = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn not in MANIFESTS and not fn.endswith(".csproj"):
                continue
            txt = read_text(Path(dirpath) / fn) or ""
            rel = str((Path(dirpath) / fn).relative_to(root))
            if fn == "package.json":
                try:
                    pj = json.loads(txt)
                    deps = {**pj.get("dependencies", {}), **pj.get("devDependencies", {}), **pj.get("peerDependencies", {})}
                    txt = json.dumps(list(deps))
                except (ValueError, AttributeError):
                    pass
                m = SDK_PATTERNS["js"].search(txt)
                if m:
                    found.setdefault("js", []).append(m.group(1))
            elif fn in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"):
                m = SDK_PATTERNS["py"].search(txt)
                if m:
                    found.setdefault("py", []).append(m.group(1))
            elif fn == "go.mod":
                m = SDK_PATTERNS["go"].search(txt)
                if m:
                    found.setdefault("go", []).append(m.group(1))
            elif fn == "Cargo.toml":
                m = SDK_PATTERNS["rs"].search(txt)
                if m:
                    found.setdefault("rs", []).append(m.group(1))
            elif re.search(r"modelcontextprotocol|ModelContextProtocol|spring-ai-mcp|mcp", txt, re.I):
                others.append(rel)
    return {"sdks": {k: sorted(set(v)) for k, v in found.items()}, "other_manifests": others[:20]}


def package_root(rel: Path, manifest_dirs: set) -> str:
    p = rel.parent
    while True:
        if str(p) in manifest_dirs:
            return str(p)
        if str(p) in ("", "."):
            return "."
        p = p.parent


def extract_dir(root: str | Path, langs: set | None = None) -> dict:
    """Extract every tool under ``root``. Returns a dict with ``tools`` (each
    with ``_package``), ``languages`` and ``sdk`` detection."""
    root = Path(root)
    by_lang: dict[str, dict[str, str]] = {}
    other_lang: dict[str, int] = {}
    manifest_dirs = set()
    for p in walk(root):
        rel = p.relative_to(root)
        if p.name in MANIFESTS:
            manifest_dirs.add(str(rel.parent))
        ext = p.suffix.lower()
        lang = LANG_EXT.get(ext)
        if lang is None:
            if ext in OTHER_EXT:
                other_lang[OTHER_EXT[ext]] = other_lang.get(OTHER_EXT[ext], 0) + 1
            elif ext == ".json" and p.name not in ("package.json", "package-lock.json", "tsconfig.json") and "tool" in p.name.lower():
                txt = read_text(p)
                if txt:
                    by_lang.setdefault("json", {})[str(rel)] = txt
            continue
        if langs and lang not in langs:
            continue
        if _skip_file(p.name):
            continue
        bucket = by_lang.setdefault(lang, {})
        if len(bucket) >= MAX_FILES_PER_LANG:
            continue
        txt = read_text(p)
        if txt is None:
            continue
        bucket[str(rel)] = txt

    tools: list[dict] = []
    errors: list[str] = []
    if "js" in by_lang:
        tool_files = {path: src for path, src in by_lang["js"].items() if JS_TOOL_HINT.search(src)}
        used = set()
        for src in tool_files.values():
            used |= set(IDENT_RE.findall(src))
        files = [FileCtx(path, src, "js") for path, src in tool_files.items()]
        # also parse files that declare a name the tool files use (constants, enums, helpers)
        for path, src in by_lang["js"].items():
            if path in tool_files or len(src) > 150_000:
                continue
            if any(m in used for m in DECL_RE.findall(src)):
                files.append(FileCtx(path, src, "js"))
        dialects = _js_dialects(root, manifest_dirs)
        for f in files:
            f.dialect = dialect_for(Path(f.path), dialects)
        if files:
            try:
                tools += [dict(t, _lang="js") for t in jsextract.extract_project(Project(files))]
            except Exception as e:  # noqa: BLE001 - record and keep going
                errors.append(f"js: {type(e).__name__}: {e}"[:200])
    if "py" in by_lang:
        try:
            tools += [dict(t, _lang="py") for t in pyextract.extract_project(by_lang["py"])]
        except Exception as e:  # noqa: BLE001
            errors.append(f"py: {type(e).__name__}: {e}"[:200])
    if "go" in by_lang:
        gosrc = by_lang["go"]
        files = [FileCtx(path, src, "go") for path, src in gosrc.items() if "mcp" in src]
        if files:
            try:
                tools += [dict(t, _lang="go") for t in goextract.extract_project(Project(files), gosrc)]
            except Exception as e:  # noqa: BLE001
                errors.append(f"go: {type(e).__name__}: {e}"[:200])
    if "rs" in by_lang:
        try:
            tools += [dict(t, _lang="rs") for t in rsextract.extract_project(by_lang["rs"])]
        except Exception as e:  # noqa: BLE001
            errors.append(f"rs: {type(e).__name__}: {e}"[:200])
    if "json" in by_lang:
        tools += [dict(t, _lang="json") for t in _json_tools(by_lang["json"])]

    tools = [_jsonable_tool(t) for t in tools]
    tools = [t for t in tools if _plausible_name(t.get("name"))]
    for t in tools:
        t["_package"] = package_root(Path(t["_src"]["file"]), manifest_dirs)
    # keep only tools that belong to MCP server code
    server_pkgs = set()
    text_of: dict[str, str] = {}
    for lang, files in by_lang.items():
        pat = SERVER_MARKERS.get(lang)
        for path, src in files.items():
            text_of[path] = src
            if pat and pat.search(src):
                server_pkgs.add(package_root(Path(path), manifest_dirs))
    before = len(tools)
    tools = [t for t in tools if server_pkgs and (t["_package"] in server_pkgs or "mcp" in text_of.get(t["_src"]["file"], "").lower())]
    dropped = before - len(tools)
    entry = {d for d in manifest_dirs if _is_entry_package(root / d)}
    return {
        "tools": tools,
        "entry_packages": sorted(entry),
        "files": {k: len(v) for k, v in by_lang.items()},
        "dropped_non_server_tools": dropped,
        "server_packages": sorted(server_pkgs),
        "other_languages": other_lang,
        "errors": errors,
        **detect_sdks(root),
    }


def _js_dialects(root: Path, manifest_dirs: set) -> dict[str, str]:
    """For each directory with a package.json: which JSON Schema dialect its
    MCP SDK emits for zod schemas."""
    out = {}
    for d in manifest_dirs:
        txt = read_text(root / d / "package.json")
        if not txt:
            continue
        try:
            pj = json.loads(txt)
        except ValueError:
            continue
        deps = {}
        for k in ("dependencies", "devDependencies", "peerDependencies"):
            if isinstance(pj.get(k), dict):
                deps.update(pj[k])
        if "@modelcontextprotocol/server" in deps:
            out[d] = "v2"
        elif "zod" in deps:
            out[d] = "zod4" if re.match(r"[\^~>=]*\s*4", str(deps["zod"])) else "zod3"
    return out


def dialect_for(rel: Path, dialects: dict[str, str]) -> str:
    p = rel.parent
    while True:
        if str(p) in dialects:
            return dialects[str(p)]
        if str(p) in ("", "."):
            return dialects.get(".", "zod3")
        p = p.parent


def _jsonable(v, bad: list):
    if isinstance(v, dict):
        return {str(k): _jsonable(x, bad) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x, bad) for x in v]
    if v is None or isinstance(v, (str, bool, int)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    bad.append(type(v).__name__)
    return None


def _jsonable_tool(t: dict) -> dict:
    bad: list = []
    out = _jsonable(t, bad)
    if bad:
        out["_unresolved"] = sorted(set((out.get("_unresolved") or []) + ["non-literal"]))
    if not isinstance(out.get("description"), str):
        out["description"] = ""
    return out


def _plausible_name(n) -> bool:
    """Reject names that are extraction artefacts: empty, no letters, or
    containing an unresolved template placeholder."""
    return (isinstance(n, str) and 0 < len(n) <= 200 and re.search(r"[A-Za-z]", n) is not None and "\n" not in n
            and "${" not in n and not re.search(r"\{[A-Za-z_?][\w.?]*\}", n))


def _is_entry_package(d: Path) -> bool:
    """Is this package something a user runs as a server (not a library)?"""
    pj = read_text(d / "package.json")
    if pj:
        try:
            data = json.loads(pj)
            if data.get("bin"):
                return True
        except ValueError:
            pass
    pp = read_text(d / "pyproject.toml")
    if pp and re.search(r"^\[(project\.scripts|tool\.poetry\.scripts)\]", pp, re.M):
        return True
    if any((d / w).exists() for w in ("wrangler.toml", "wrangler.jsonc", "wrangler.json")):
        return True
    if (d / "Cargo.toml").exists() and (d / "src" / "main.rs").exists():
        return True
    if (d / "go.mod").exists():
        return True
    return False


def _json_tools(files: dict[str, str]) -> list[dict]:
    out = []
    for path, txt in files.items():
        try:
            data = json.loads(txt)
        except ValueError:
            continue
        items = data.get("tools") if isinstance(data, dict) else data
        if not isinstance(items, list):
            continue
        for i, t in enumerate(items):
            if isinstance(t, dict) and isinstance(t.get("name"), str) and isinstance(t.get("inputSchema"), dict):
                d = {k: t[k] for k in ("name", "description", "inputSchema", "annotations", "title") if k in t}
                d["_src"] = {"file": path, "line": 0, "via": "json"}
                out.append(d)
    return out


def _richness(t: dict) -> tuple:
    return (not t.get("_unresolved"), len(t.get("description") or ""), len(json.dumps(t.get("inputSchema") or {})))


def group_servers(result: dict, split_min: int = 3) -> list[dict]:
    """Group extracted tools into servers. A repository is one server unless
    it holds ``split_min`` or more packages that each define tools, in which
    case each package is a server (monorepos such as the reference servers)."""
    by_pkg: dict[str, list[dict]] = {}
    for t in result["tools"]:
        by_pkg.setdefault(t["_package"], []).append(t)
    entries = set(result.get("entry_packages", []))
    entry_with_tools = [p for p in by_pkg if p in entries and p != "."]
    if len(entry_with_tools) >= split_min:
        groups = {p: ts for p, ts in by_pkg.items() if p in entry_with_tools}
        named = {t["name"] for p in entry_with_tools for t in by_pkg[p]}
        rest = [t for p, ts in by_pkg.items() if p not in entry_with_tools for t in ts if t["name"] not in named]
        if rest:
            groups["."] = rest
    else:
        groups = {".": [t for ts in by_pkg.values() for t in ts]} if by_pkg else {}
    servers = []
    for pkg, ts in sorted(groups.items()):
        best: dict[str, dict] = {}
        dup = 0
        for t in ts:
            n = t["name"]
            if n in best:
                dup += 1
                if _richness(t) > _richness(best[n]):
                    best[n] = t
            else:
                best[n] = t
        servers.append({"package": pkg, "tools": list(best.values()), "duplicate_definitions": dup})
    return servers


def clean_tool(t: dict) -> dict:
    """Drop the extractor's private keys (those starting with '_')."""
    return {k: v for k, v in t.items() if not k.startswith("_")}
