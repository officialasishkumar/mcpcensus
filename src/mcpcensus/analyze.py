"""Turn raw census output into tables and headline numbers."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from . import lint, tokens
from .lint import SERVER_BUDGETS

# Corrections made after reading the source of the largest outliers. Each is
# reported in RESULTS.md.
HAND_CORRECTIONS = {
    # generated catalog of Cloudflare API operations, searched through the code-mode
    # `search` tool; these are not listed by tools/list
    "cloudflare/mcp": {"drop_file_prefix": "src/generated/", "reason": "generated API catalog used by code-mode search, not MCP tools"},
    # marketplace integrations load only when named in --integrations (none by default)
    "google/mcp-security/server/secops-soar": {"drop_file_prefix": "server/secops-soar/secops_soar_mcp/marketplace/",
                                               "reason": "integration tools load only when named in --integrations"},
}

READ_WORDS = {"get", "list", "search", "read", "find", "fetch", "query", "describe", "show", "view", "lookup", "count", "check", "status", "info"}


def _q(xs, p):
    if not xs:
        return 0
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _pct(a, b):
    return round(100.0 * a / b, 1) if b else 0.0


def _lines(path: Path) -> list[str]:
    """Read a .jsonl file, or its .jsonl.gz version if only that exists."""
    if path.exists():
        return path.read_text().splitlines()
    import gzip

    with gzip.open(str(path) + ".gz", "rt") as f:
        return f.read().splitlines()


def load(out: Path):
    raw = out / "raw"
    servers = [json.loads(x) for x in _lines(raw / "servers.jsonl") if x.strip()]
    from .extract import _plausible_name

    tools = defaultdict(list)
    for x in _lines(raw / "tools.jsonl"):
        if x.strip():
            t = json.loads(x)
            hc = HAND_CORRECTIONS.get(t["server_id"])
            if hc and t["_src"]["file"].startswith(hc["drop_file_prefix"]):
                continue
            if _plausible_name(t["name"]):
                tools[t["server_id"]].append(t)
    # a split monorepo's leftover group must not repeat tools counted in its packages
    by_repo = defaultdict(list)
    for s in servers:
        by_repo[s["repo"]].append(s)
    for repo, ss in by_repo.items():
        if len(ss) > 1:
            named = {t["name"] for s in ss if s["package"] != "." for t in tools[s["server_id"]]}
            for s in ss:
                if s["package"] == ".":
                    tools[s["server_id"]] = [t for t in tools[s["server_id"]] if t["name"] not in named]
    # recompute per-server numbers from the filtered tools
    for s in servers:
        ts = tools[s["server_id"]]
        per = [tokens.count_tool(view(t)) for t in ts]
        s["tools"], s["tokens"] = len(ts), sum(per)
        s["max_tool_tokens"] = max(per) if per else 0
        s["unresolved_tools"] = sum(1 for t in ts if t.get("_unresolved"))
    servers = [s for s in servers if s["tools"] > 0]
    repos = [json.loads(x) for x in _lines(raw / "repos.jsonl") if x.strip()]
    pop = json.loads("\n".join(_lines(raw / "population.json")))
    return servers, tools, repos, pop


def signature(ts: list[dict]) -> str:
    h = hashlib.sha256()
    for t in sorted(ts, key=lambda t: t["name"]):
        h.update(t["name"].encode())
        h.update((t.get("description") or "").strip().encode())
    return h.hexdigest()


def view(t):
    return {k: t[k] for k in ("name", "description", "inputSchema", "annotations", "title") if k in t}


def main(out: Path):
    servers, tools, repos, pop = load(out)
    tables = out / "tables"
    tables.mkdir(exist_ok=True)
    S: dict = {}

    # ---- de-duplicate copies (same tool names and descriptions) -------------
    servers.sort(key=lambda s: (-s["stars"], s["server_id"]))
    seen_sig: dict[str, str] = {}
    copies = []
    kept = []
    for s in servers:
        ts = tools[s["server_id"]]
        sig = signature(ts)
        if len(ts) >= 2 and sig in seen_sig:
            copies.append((s["server_id"], seen_sig[sig]))
            continue
        seen_sig.setdefault(sig, s["server_id"])
        kept.append(s)
    servers = kept

    # ---- coverage -------------------------------------------------------------
    excl = Counter(r["excluded"] or "included" for r in pop)
    status = Counter(r["status"].split(":")[0] for r in repos)
    measure_set = [r for r in pop if not r["excluded"] and (r["stars"] >= 100 or "vendor" in r["sources"])]
    src = Counter(x for r in measure_set for x in r["sources"])
    other_lang = Counter()
    for r in repos:
        if r["status"] in ("no-mcp-sdk", "no-tools-found"):
            ol = r.get("other_languages") or {}
            if ol and sum(ol.values()) > sum((r.get("files") or {}).values()):
                other_lang[max(ol, key=ol.get)] += 1
    S["population"] = {"candidates": len(pop), "exclusions": dict(excl), "measure_set": len(measure_set),
                       "measure_set_by_source": dict(src), "repos_attempted": len(repos),
                       "repo_status": dict(status), "repos_measured": len({s["repo"] for s in servers}),
                       "servers_measured": len(servers), "copies_removed": len(copies),
                       "not_measured_mainly_other_language": dict(other_lang)}

    all_tools = [view(t) for s in servers for t in tools[s["server_id"]]]
    raw_tools = [t for s in servers for t in tools[s["server_id"]]]
    S["tools_total"] = len(all_tools)
    unresolved = sum(1 for t in raw_tools if t.get("_unresolved"))
    S["tools_with_unresolved_parts"] = {"n": unresolved, "pct": _pct(unresolved, len(raw_tools))}

    # ---- per-server size -------------------------------------------------------
    ntools = [s["tools"] for s in servers]
    ntok = [s["tokens"] for s in servers]
    S["tools_per_server"] = {"median": statistics.median(ntools), "p75": _q(ntools, .75), "p90": _q(ntools, .9), "max": max(ntools),
                             "mean": round(statistics.mean(ntools), 1)}
    S["tokens_per_server"] = {"median": statistics.median(ntok), "p75": round(_q(ntok, .75)), "p90": round(_q(ntok, .9)),
                              "max": max(ntok), "mean": round(statistics.mean(ntok)), "sum": sum(ntok)}
    S["servers_over_budget"] = {str(b): {"n": sum(1 for x in ntok if x > b), "pct": _pct(sum(1 for x in ntok if x > b), len(ntok))} for b in SERVER_BUDGETS}
    per_tool_tokens = [tokens.count_tool(t) for t in all_tools]
    desc_tokens = [tokens.count_text(t.get("description") or "") for t in all_tools]
    S["tokens_per_tool"] = {"median": statistics.median(per_tool_tokens), "p90": round(_q(per_tool_tokens, .9)), "max": max(per_tool_tokens),
                            "description_share_pct": _pct(sum(desc_tokens), sum(per_tool_tokens))}
    buckets = [(1, 1), (2, 5), (6, 10), (11, 20), (21, 50), (51, 100), (101, 10**9)]
    S["tools_histogram"] = {f"{a}-{b}" if b < 10**9 else f"{a}+": sum(1 for x in ntools if a <= x <= b) for a, b in buckets}
    tb = [(0, 1000), (1001, 2500), (2501, 5000), (5001, 10000), (10001, 20000), (20001, 10**9)]
    S["tokens_histogram"] = {f"{a}-{b}" if b < 10**9 else f"{a}+": sum(1 for x in ntok if a <= x <= b) for a, b in tb}

    # robustness: servers with every tool fully resolved
    clean_servers = [s for s in servers if s["unresolved_tools"] == 0]
    ct = [s["tokens"] for s in clean_servers]
    S["fully_resolved_servers"] = {"n": len(clean_servers), "median_tokens": statistics.median(ct) if ct else 0,
                                   "over_10k_pct": _pct(sum(1 for x in ct if x > 10000), len(ct)),
                                   "over_5k_pct": _pct(sum(1 for x in ct if x > 5000), len(ct))}

    # top servers by stars and by tokens
    with open(tables / "servers.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["server_id", "stars", "sources", "languages", "tools", "tokens", "max_tool_tokens", "unresolved_tools", "sha"])
        for s in servers:
            w.writerow([s["server_id"], s["stars"], ";".join(s["sources"]), ";".join(x for x in s["languages"] if x), s["tools"], s["tokens"],
                        s["max_tool_tokens"], s["unresolved_tools"], s["sha"]])

    # ---- description and parameter quality -------------------------------------
    missing = one_word = short = long_ = 0
    long_examples = []
    params = p_nodesc = p_notype = 0
    bad_names = Counter()
    for s in servers:
        for t in tools[s["server_id"]]:
            d = (t.get("description") or "").strip()
            if not d and "description" not in (t.get("_unresolved") or []):
                missing += 1
            elif d:
                wc = lint.word_count(d)
                if wc <= 1:
                    one_word += 1
                elif wc < lint.SHORT_DESCRIPTION_WORDS:
                    short += 1
                dt = tokens.count_text(d)
                if dt > lint.LONG_DESCRIPTION_TOKENS:
                    long_ += 1
                    long_examples.append((dt, s["server_id"], t["name"]))
            sch = t.get("inputSchema") or {}
            props = sch.get("properties") if isinstance(sch, dict) else None
            if isinstance(props, dict):
                for k, v in props.items():
                    if not isinstance(v, dict):
                        continue
                    params += 1
                    if not (v.get("description") or "").strip():
                        p_nodesc += 1
                    if not any(x in v for x in lint.TYPE_KEYS):
                        p_notype += 1
            n = t["name"]
            if not lint.SPEC_NAME_RE.match(n):
                bad_names["outside MCP spec charset/length"] += 1
            elif not lint.PROVIDER_NAME_RE.match(n):
                bad_names["rejected by Anthropic/OpenAI function-name rule"] += 1
            if len(n) > 64:
                bad_names["longer than 64 chars"] += 1
            if "." in n:
                bad_names["contains a dot"] += 1
            if " " in n:
                bad_names["contains a space"] += 1
    T = len(all_tools)
    resolved = [t for s in servers for t in tools[s["server_id"]] if not t.get("_unresolved")]
    bad_schema = sum(1 for t in resolved if not isinstance(t.get("inputSchema"), dict) or t["inputSchema"].get("type") != "object")
    S["schema_not_object_resolved"] = {"n": bad_schema, "of": len(resolved), "pct": _pct(bad_schema, len(resolved))}
    S["descriptions"] = {"missing": missing, "missing_pct": _pct(missing, T), "one_word": one_word, "one_word_pct": _pct(one_word, T),
                         "two_words": short, "over_500_tokens": long_, "over_500_tokens_pct": _pct(long_, T),
                         "longest": sorted(long_examples, reverse=True)[:10]}
    S["parameters"] = {"total": params, "without_description": p_nodesc, "without_description_pct": _pct(p_nodesc, params),
                       "without_type": p_notype, "without_type_pct": _pct(p_notype, params)}
    S["tool_names"] = dict(bad_names)
    servers_no_desc = sum(1 for s in servers if any(not (t.get("description") or "").strip() for t in tools[s["server_id"]]))
    S["servers_with_a_tool_missing_description"] = servers_no_desc

    # ---- collisions -------------------------------------------------------------
    owners: dict[str, set] = defaultdict(set)  # tool name -> repositories (not packages of one repo)
    for s in servers:
        for t in tools[s["server_id"]]:
            owners[t["name"]].add(s["repo"])
    coll = sorted(((n, len(v)) for n, v in owners.items() if len(v) >= 2), key=lambda x: -x[1])
    S["collisions"] = {"names_in_2plus_repos": len(coll), "repos_with_a_shared_name": len({sid for n, _ in coll for sid in owners[n]}),
                       "repos_measured": len({s["repo"] for s in servers}),
                       "top": coll[:30]}
    # among the 100 most-starred servers
    top_repos = []
    for s in servers:
        if s["repo"] not in top_repos:
            top_repos.append(s["repo"])
    top_repos = set(top_repos[:100])
    top_owner = defaultdict(set)
    for s in servers:
        if s["repo"] in top_repos:
            for t in tools[s["server_id"]]:
                top_owner[t["name"]].add(s["repo"])
    top_coll = sorted(((n, sorted(v)) for n, v in top_owner.items() if len(v) >= 2), key=lambda x: -len(x[1]))
    S["collisions_top100"] = {"names": len(top_coll), "servers_involved": len({x for _, v in top_coll for x in v}),
                              "examples": [(n, v[:6]) for n, v in top_coll[:15]]}
    with open(tables / "name_collisions.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["tool_name", "servers", "server_ids"])
        for n, c in coll:
            w.writerow([n, c, ";".join(sorted(owners[n])[:50])])

    # ---- annotations --------------------------------------------------------------
    ann_any = 0
    by_lang = defaultdict(lambda: [0, 0])
    destr = destr_none = destr_none_mcpgo = 0
    destr_examples = []
    mcpgo_readlike_default_destructive = mcpgo_tools = 0
    servers_any_ann = 0
    for s in servers:
        any_s = False
        for t in tools[s["server_id"]]:
            lang = t.get("_lang") or "?"
            explicit = t.get("_explicit_annotations") if t.get("_src", {}).get("via") == "mcp-go" else (t.get("annotations") or {})
            has = any(k in (explicit or {}) for k in lint.ANNOTATION_HINTS)
            by_lang[lang][1] += 1
            if has:
                ann_any += 1
                by_lang[lang][0] += 1
                any_s = True
            if lint.looks_destructive(t["name"]):
                destr += 1
                if not has:
                    destr_none += 1
                    if t.get("_src", {}).get("via") == "mcp-go":
                        destr_none_mcpgo += 1
                    destr_examples.append((s["stars"], s["server_id"], t["name"]))
            if t.get("_src", {}).get("via") == "mcp-go":
                mcpgo_tools += 1
                words = set(lint.name_words(t["name"]))
                if words & READ_WORDS and not lint.looks_destructive(t["name"]) and "readOnlyHint" not in (explicit or {}) and "destructiveHint" not in (explicit or {}):
                    mcpgo_readlike_default_destructive += 1
        servers_any_ann += any_s
    S["annotations"] = {"tools_with_any_hint": ann_any, "tools_with_any_hint_pct": _pct(ann_any, T),
                        "servers_with_any_hint": servers_any_ann, "servers_with_any_hint_pct": _pct(servers_any_ann, len(servers)),
                        "by_language": {k: {"with": v[0], "tools": v[1], "pct": _pct(v[0], v[1])} for k, v in by_lang.items()},
                        "destructive_named_tools": destr, "destructive_named_without_hints": destr_none,
                        "destructive_named_without_hints_pct": _pct(destr_none, destr),
                        "destructive_named_without_hints_mcp_go": destr_none_mcpgo,
                        "examples_top_starred": sorted(destr_examples, reverse=True)[:20],
                        "mcp_go_tools": mcpgo_tools, "mcp_go_readlike_left_at_default_destructive": mcpgo_readlike_default_destructive}

    # ---- model-directed instructions ------------------------------------------------
    rows = []
    cats = Counter()
    servers_with = defaultdict(set)
    for s in servers:
        for t in tools[s["server_id"]]:
            d = t.get("description") or ""
            for cat, m in lint.instruction_matches(d):
                i = d.find(m)
                ctx = d[max(0, i - 120): i + len(m) + 120].replace("\n", " ")
                own = {x["name"] for x in tools[s["server_id"]] if x["name"] != t["name"]}
                window = d[max(0, i - 200): i + len(m) + 200]
                refers_own = any(re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", window) for n in own if len(n) > 3)
                rows.append({"server_id": s["server_id"], "stars": s["stars"], "tool": t["name"], "category": cat, "match": m,
                             "refers_to_own_tool": refers_own, "context": ctx,
                             "file": t.get("_src", {}).get("file"), "line": t.get("_src", {}).get("line"), "sha": s["sha"]})
                cats[cat] += 1
                servers_with[cat].add(s["server_id"])
    shout = sum(1 for t in all_tools if lint.SHOUT_RE.search(t.get("description") or ""))
    tools_flagged = {(r["server_id"], r["tool"]) for r in rows}
    tools_outside = {(r["server_id"], r["tool"]) for r in rows if not r["refers_to_own_tool"]}
    S["instructions"] = {"tools_flagged": len(tools_flagged), "tools_flagged_pct": _pct(len(tools_flagged), T),
                         "servers_flagged": len({x for x, _ in tools_flagged}),
                         "tools_flagged_not_referring_to_own_tool": len(tools_outside),
                         "matches_by_category": dict(cats), "servers_by_category": {k: len(v) for k, v in servers_with.items()},
                         "tools_with_shouted_words": shout, "tools_with_shouted_words_pct": _pct(shout, T)}
    with open(tables / "instruction_candidates.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["category", "server_id", "stars", "tool", "match", "refers_to_own_tool", "context", "file", "line", "sha"])
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["category"], -r["stars"])):
            w.writerow(r)

    # ---- lint codes across servers ------------------------------------------------------
    codes = Counter()
    servers_with_code = Counter()
    for s in servers:
        fs = lint.lint_tools([view(t) for t in tools[s["server_id"]]])
        seen = set()
        for f in fs:
            codes[f.code] += 1
            seen.add(f.code)
        for c in seen:
            servers_with_code[c] += 1
    S["finding_counts"] = dict(sorted(codes.items()))
    S["servers_with_finding"] = dict(sorted(servers_with_code.items()))

    # ---- segments ----------------------------------------------------------------------------
    def seg(ss):
        if not ss:
            return {}
        tk = [x["tokens"] for x in ss]
        ts = [t for x in ss for t in tools[x["server_id"]]]
        with_hint = sum(1 for t in ts if any(k in ((t.get("_explicit_annotations") if t.get("_src", {}).get("via") == "mcp-go" else t.get("annotations")) or {}) for k in lint.ANNOTATION_HINTS))
        destr = [t for t in ts if lint.looks_destructive(t["name"])]
        destr_none = sum(1 for t in destr if not any(k in ((t.get("_explicit_annotations") if t.get("_src", {}).get("via") == "mcp-go" else t.get("annotations")) or {}) for k in lint.ANNOTATION_HINTS))
        params = [v for t in ts for v in ((t.get("inputSchema") or {}).get("properties") or {}).values() if isinstance(v, dict)] if True else []
        p_nodesc = sum(1 for v in params if not (v.get("description") or "").strip())
        return {"servers": len(ss), "tools": len(ts), "median_tools": statistics.median([x["tools"] for x in ss]),
                "median_tokens": statistics.median(tk), "p90_tokens": round(_q(tk, .9)),
                "over_10k_pct": _pct(sum(1 for x in tk if x > 10000), len(tk)),
                "tools_with_hint_pct": _pct(with_hint, len(ts)),
                "destructive_named_without_hints_pct": _pct(destr_none, len(destr)),
                "params_without_description_pct": _pct(p_nodesc, len(params))}

    S["segments"] = {
        "vendor": seg([x for x in servers if "vendor" in x["sources"]]),
        "stars>=1000": seg([x for x in servers if x["stars"] >= 1000]),
        "registry": seg([x for x in servers if "registry" in x["sources"]]),
        "all": seg(servers),
    }
    S["catalog_style_servers"] = [(x["server_id"], x["tools"], x["tokens"]) for x in servers if x["tools"] > 1000]

    # ---- named stacks ---------------------------------------------------------------------
    by_id = {s["server_id"]: s for s in servers}
    S["top_by_tokens"] = [(s["server_id"], s["stars"], s["tools"], s["tokens"]) for s in sorted(servers, key=lambda s: -s["tokens"])[:25]]
    S["top_by_stars"] = [(s["server_id"], s["stars"], s["tools"], s["tokens"], s["unresolved_tools"]) for s in servers[:40]]
    S["copies"] = copies[:50]
    S["hand_corrections"] = {k: v["reason"] for k, v in HAND_CORRECTIONS.items()}
    (out / "summary.json").write_text(json.dumps(S, indent=1, default=str))
    print(json.dumps({k: S[k] for k in ("population", "tools_total", "tools_per_server", "tokens_per_server", "servers_over_budget",
                                           "descriptions", "parameters", "annotations", "instructions", "collisions")}, indent=1, default=str)[:6000])
    return S
