"""Read-only GitHub access with an on-disk cache and polite back-off.

The token is read from GH_TOKEN or GITHUB_TOKEN at runtime and never stored.
Repository source is fetched as a tarball and streamed: only source files
and manifests are written to disk, regular files only, with sanitised paths.
Nothing fetched is ever executed.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

from .extract import LANG_EXT, MANIFESTS, OTHER_EXT, SKIP_DIRS

API = "https://api.github.com"
UA = "mcpcensus/0.1 (+research; read-only)"
KEEP_MAX_BYTES = 400_000


def _token() -> str | None:
    return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class GitHub:
    def __init__(self, cache_dir: str | Path, max_age_s: float = 14 * 86400):
        self.cache = Path(cache_dir)
        (self.cache / "api").mkdir(parents=True, exist_ok=True)
        self.max_age = max_age_s
        self.calls = 0
        self.last_cached = False

    def _headers(self, accept="application/vnd.github+json"):
        h = {"User-Agent": UA, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
        tok = _token()
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        return h

    def _open(self, req: urllib.request.Request, timeout=60):
        delay = 5.0
        for attempt in range(7):
            try:
                self.calls += 1
                return urllib.request.urlopen(req, timeout=timeout)
            except urllib.error.HTTPError as e:
                if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
                    reset = int(e.headers.get("X-RateLimit-Reset", time.time() + 60))
                    wait = max(5, min(reset - time.time() + 3, 3700))
                    log(f"rate limited; sleeping {wait:.0f}s")
                    time.sleep(wait)
                    continue
                if e.code in (403, 429, 500, 502, 503, 504):
                    ra = e.headers.get("Retry-After")
                    wait = float(ra) if ra and ra.isdigit() else delay
                    log(f"HTTP {e.code} on {req.full_url}; retry in {wait:.0f}s")
                    time.sleep(wait)
                    delay = min(delay * 2, 300)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                log(f"network error {e}; retry in {delay:.0f}s")
                time.sleep(delay)
                delay = min(delay * 2, 300)
        raise RuntimeError(f"giving up on {req.full_url}")

    def _cache_path(self, key: str) -> Path:
        return self.cache / "api" / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")

    def get(self, path: str, params: dict | None = None, use_cache=True):
        url = path if path.startswith("http") else API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        cp = self._cache_path("GET " + url)
        self.last_cached = False
        if use_cache and cp.exists() and time.time() - cp.stat().st_mtime < self.max_age:
            self.last_cached = True
            return json.loads(cp.read_text())
        try:
            with self._open(urllib.request.Request(url, headers=self._headers())) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (404, 451, 409):
                data = {"_error": e.code}
            else:
                raise
        cp.write_text(json.dumps(data))
        return data

    def graphql(self, query: str, variables: dict | None = None, use_cache=True):
        body = json.dumps({"query": query, "variables": variables or {}})
        cp = self._cache_path("GQL " + body)
        if use_cache and cp.exists() and time.time() - cp.stat().st_mtime < self.max_age:
            return json.loads(cp.read_text())
        req = urllib.request.Request(API + "/graphql", data=body.encode(), headers=self._headers(), method="POST")
        with self._open(req) as r:
            data = json.loads(r.read())
        cp.write_text(json.dumps(data))
        return data

    # -- source
    def fetch_source(self, owner: str, repo: str, sha: str, dest_root: str | Path) -> Path | None:
        """Stream the tarball of owner/repo@sha and keep only source files.
        Returns the directory, or None if unavailable."""
        dest = Path(dest_root) / f"{owner}__{repo}" / sha[:12]
        if (dest / ".mcpcensus-complete").exists():
            return dest
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        url = f"{API}/repos/{owner}/{repo}/tarball/{sha}"
        try:
            resp = self._open(urllib.request.Request(url, headers=self._headers()), timeout=300)
        except urllib.error.HTTPError as e:
            log(f"tarball {owner}/{repo}: HTTP {e.code}")
            shutil.rmtree(tmp, ignore_errors=True)
            return None
        kept = 0
        try:
            with resp, tarfile.open(fileobj=resp, mode="r|gz") as tar:
                for m in tar:
                    if not m.isfile() or m.size > KEEP_MAX_BYTES:
                        continue
                    parts = PurePosixPath(m.name).parts[1:]  # drop top-level dir
                    if not parts or any(p in ("..", "") or p.startswith("/") for p in parts):
                        continue
                    if any(p.lower() in SKIP_DIRS or p.startswith(".") for p in parts[:-1]):
                        continue
                    name = parts[-1]
                    ext = PurePosixPath(name).suffix.lower()
                    keep = (ext in LANG_EXT or name in MANIFESTS or name.endswith(".csproj") or ext in OTHER_EXT
                            or (ext == ".json" and "tool" in name.lower()))
                    if not keep:
                        continue
                    f = tar.extractfile(m)
                    if f is None:
                        continue
                    out = tmp.joinpath(*parts)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with open(out, "wb") as fh:
                        shutil.copyfileobj(f, fh)
                    kept += 1
        except (tarfile.TarError, OSError, EOFError) as e:
            log(f"tarball {owner}/{repo}: {e}")
            shutil.rmtree(tmp, ignore_errors=True)
            return None
        (tmp / ".mcpcensus-complete").write_text(json.dumps({"owner": owner, "repo": repo, "sha": sha, "files": kept,
                                                             "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)
        return dest


    def fetch_mcp_paths(self, owner: str, repo: str, sha: str, dest_root: str | Path, max_files: int = 800) -> Path | None:
        """For large repositories: list the git tree and download only source
        files under a path containing "mcp", plus the manifests of their
        ancestor directories. Returns the directory, or None."""
        dest = Path(dest_root) / f"{owner}__{repo}" / (sha[:12] + "-mcp")
        if (dest / ".mcpcensus-complete").exists():
            return dest
        tree = self.get(f"/repos/{owner}/{repo}/git/trees/{sha}", {"recursive": "1"})
        if "tree" not in tree:
            return None
        blobs = {e["path"]: e.get("size", 0) for e in tree["tree"] if e.get("type") == "blob"}
        chosen = []
        for path, size in blobs.items():
            parts = PurePosixPath(path).parts
            if size > KEEP_MAX_BYTES or any(p.lower() in SKIP_DIRS or p.startswith(".") for p in parts[:-1]):
                continue
            ext = PurePosixPath(path).suffix.lower()
            if (ext in LANG_EXT or ext in OTHER_EXT) and "mcp" in path.lower():
                chosen.append(path)
        if not chosen:
            dest.mkdir(parents=True, exist_ok=True)
            (dest / ".mcpcensus-complete").write_text(json.dumps({"files": 0, "mode": "mcp-paths"}))
            return dest
        chosen = sorted(chosen)[:max_files]
        dirs = {str(PurePosixPath(p).parent) for p in chosen}
        anc = set()
        for d in dirs:
            q = PurePosixPath(d)
            while True:
                anc.add("" if str(q) == "." else str(q))
                if str(q) in (".", ""):
                    break
                q = q.parent
        for d in anc:
            for m in MANIFESTS:
                path = f"{d}/{m}" if d else m
                if path in blobs:
                    chosen.append(path)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)

        def get_raw(path):
            url = f"https://raw.githubusercontent.com/{owner}/{repo}/{sha}/" + urllib.parse.quote(path)
            data = None
            for attempt in range(2):
                try:
                    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20) as r:
                        data = r.read(KEEP_MAX_BYTES + 1)
                    break
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        return
                    time.sleep(3)
                except Exception:  # noqa: BLE001 - stalled connection; retry once
                    time.sleep(3)
            if data is None:
                failed.append(path)
                return
            out = tmp.joinpath(*PurePosixPath(path).parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)

        from concurrent.futures import ThreadPoolExecutor

        failed: list = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(get_raw, chosen))
        (tmp / ".mcpcensus-complete").write_text(json.dumps({"owner": owner, "repo": repo, "sha": sha, "files": len(chosen),
                                                             "failed": len(failed), "mode": "mcp-paths"}))
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)
        return dest
