"""Static extraction of MCP tool definitions from Rust servers built on rmcp.

Handles ``#[tool(name = "...", description = "...")]`` methods whose input is
``Parameters<T>`` (or the older ``#[tool(aggr)] T``), with ``T`` a
``#[derive(JsonSchema)]`` struct. Schemas imitate schemars output for
common field types. Best effort; macros generating tools are not expanded.
"""

from __future__ import annotations

import re

TOOL_ATTR = re.compile(r"#\[tool\s*(\((?P<args>(?:[^()]|\([^()]*\))*)\))?\s*\]")
FN_RE = re.compile(r"\s*(?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+(\w+)\s*(?:<[^>]*>)?\s*\(")
STRUCT_RE = re.compile(r"struct\s+(\w+)\s*(?:<[^>]*>)?\s*\{")
STR_ARG = re.compile(r'(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"')
HINT_ARG = re.compile(r"(read_only_hint|destructive_hint|idempotent_hint|open_world_hint)\s*=\s*(true|false)")
HINT_KEYS = {"read_only_hint": "readOnlyHint", "destructive_hint": "destructiveHint",
             "idempotent_hint": "idempotentHint", "open_world_hint": "openWorldHint"}


def _unescape(s: str) -> str:
    return s.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")


def _doc_before(src: str, pos: int) -> str:
    lines = src[:pos].rstrip().splitlines()
    docs = []
    for line in reversed(lines):
        s = line.strip()
        if s.startswith("///"):
            docs.append(s[3:].strip())
        elif s.startswith("#[") or not s:
            if docs and not s:
                break
            continue
        else:
            break
    return "\n".join(reversed(docs))


def _rust_type(t: str, structs: dict, depth: int) -> tuple[dict, bool]:
    t = t.strip().rstrip(",")
    opt = False
    m = re.match(r"Option\s*<(.*)>$", t)
    if m:
        s, _ = _rust_type(m.group(1), structs, depth)
        if isinstance(s.get("type"), str):
            s = dict(s)
            s["type"] = [s["type"], "null"]
        else:
            s = {"anyOf": [s, {"type": "null"}]}
        return s, True
    m = re.match(r"Vec\s*<(.*)>$", t)
    if m:
        return {"type": "array", "items": _rust_type(m.group(1), structs, depth + 1)[0]}, opt
    m = re.match(r"(?:Hash|BTree)Map\s*<\s*[^,]+,(.*)>$", t)
    if m:
        return {"type": "object", "additionalProperties": _rust_type(m.group(1), structs, depth + 1)[0]}, opt
    base = t.split("::")[-1]
    if base in ("String", "str", "&str", "PathBuf"):
        return {"type": "string"}, opt
    if re.match(r"[iu](8|16|32|64|128|size)$", base):
        s = {"type": "integer", "format": ("u" if base[0] == "u" else "") + "int" + base[1:].replace("size", "")}
        if base[0] == "u":
            s["minimum"] = 0
        return s, opt
    if base in ("f32", "f64"):
        return {"type": "number", "format": "float" if base == "f32" else "double"}, opt
    if base == "bool":
        return {"type": "boolean"}, opt
    if base in ("Value", "JsonValue"):
        return {}, opt
    if base in structs and depth < 4:
        return _struct_schema(base, structs, depth + 1), opt
    return {}, opt


def _struct_schema(name: str, structs: dict, depth: int = 0) -> dict:
    body = structs.get(name, "")
    props = {}
    req = []
    pending_doc: list[str] = []
    pending_desc = None
    skip = False
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("///"):
            pending_doc.append(s[3:].strip())
            continue
        if s.startswith("#["):
            m = re.search(r'description\s*=\s*"((?:[^"\\]|\\.)*)"', s)
            if m:
                pending_desc = _unescape(m.group(1))
            if "skip" in s and "serde" in s and "skip_serializing_if" not in s:
                skip = True
            if "default" in s and "serde" in s:
                pending_doc.append("\x00default")
            continue
        m = re.match(r"(?:pub(?:\([^)]*\))?\s+)?(\w+)\s*:\s*(.+?),?\s*$", s)
        if m:
            fname, ftype = m.group(1), m.group(2)
            has_default = "\x00default" in pending_doc
            doc = "\n".join(d for d in pending_doc if d != "\x00default")
            if not skip:
                sch, opt = _rust_type(ftype, structs, depth)
                desc = pending_desc or doc
                if desc:
                    sch = {"description": desc, **sch}
                props[fname] = sch
                if not opt and not has_default:
                    req.append(fname)
            pending_doc, pending_desc, skip = [], None, False
    out = {"title": name, "type": "object", "properties": props}
    if req:
        out["required"] = req
    return out


def _struct_index(sources: dict[str, str]) -> dict[str, str]:
    out = {}
    for src in sources.values():
        for m in STRUCT_RE.finditer(src):
            depth = 1
            i = m.end()
            while i < len(src) and depth:
                c = src[i]
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                i += 1
            out.setdefault(m.group(1), src[m.end(): i - 1])
    return out


def extract_project(sources: dict[str, str]) -> list[dict]:
    structs = None
    tools = []
    for path, src in sources.items():
        if "#[tool" not in src:
            continue
        if structs is None:
            structs = _struct_index(sources)
        for m in TOOL_ATTR.finditer(src):
            args = m.group("args") or ""
            if args.strip() in ("router", "tool_box", "aggr", "param") or "tool_box" in args:
                continue
            fm = FN_RE.match(src, m.end())
            if not fm:
                continue
            fname = fm.group(1)
            kv = {k: _unescape(v) for k, v in STR_ARG.findall(args)}
            name = kv.get("name", fname)
            desc = kv.get("description") or _doc_before(src, m.start())
            # parameters
            depth = 1
            i = fm.end()
            while i < len(src) and depth:
                if src[i] == "(":
                    depth += 1
                elif src[i] == ")":
                    depth -= 1
                i += 1
            params = src[fm.end(): i - 1]
            schema = {"type": "object", "properties": {}}
            pm = re.search(r"Parameters\s*<\s*(\w+)\s*>", params) or re.search(r"#\[tool\(aggr\)\]\s*\w+(?:\s*\{[^}]*\})?\s*:\s*(\w+)", params)
            if pm and pm.group(1) in structs:
                schema = _struct_schema(pm.group(1), structs)
            t = {"name": name, "description": desc, "inputSchema": schema}
            hints = {HINT_KEYS[k]: v == "true" for k, v in HINT_ARG.findall(args)}
            if hints:
                t["annotations"] = hints
            t["_src"] = {"file": path, "line": src.count("\n", 0, m.start()) + 1, "via": "rmcp"}
            if pm and pm.group(1) not in structs:
                t["_unresolved"] = ["params-struct"]
            tools.append(t)
    return tools
