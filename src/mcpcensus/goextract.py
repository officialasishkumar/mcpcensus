"""Static extraction of MCP tool definitions from Go.

Supports mark3labs/mcp-go (``mcp.NewTool(name, mcp.WithDescription(...),
mcp.WithString(...))``) and the official modelcontextprotocol/go-sdk
(``mcp.Tool{Name: ..., Description: ..., InputSchema: ...}``, with the input
schema inferred from the handler's argument struct when not given).
"""

from __future__ import annotations

import re

from .cparse import Evaluator, FileCtx, GoCall, Namespace, Project, Unknown, to_json

MCPGO_DEFAULT_ANNOTATIONS = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
TYPE_OF = {"WithString": "string", "WithNumber": "number", "WithInteger": "integer", "WithBoolean": "boolean",
           "WithArray": "array", "WithObject": "object", "WithAny": None}
HINT_OPTS = {"WithReadOnlyHintAnnotation": "readOnlyHint", "WithDestructiveHintAnnotation": "destructiveHint",
             "WithIdempotentHintAnnotation": "idempotentHint", "WithOpenWorldHintAnnotation": "openWorldHint"}
ANN_FIELDS = {"ReadOnlyHint": "readOnlyHint", "DestructiveHint": "destructiveHint", "IdempotentHint": "idempotentHint",
              "OpenWorldHint": "openWorldHint", "Title": "title"}


def _prop_opts(opts, unk):
    p: dict = {}
    required = False
    for o in opts:
        if not isinstance(o, GoCall):
            continue
        f, a = o.fn, o.args
        a0 = a[0] if a else None
        if f == "Required":
            required = True
        elif f == "Description":
            if isinstance(a0, str):
                p["description"] = a0
            else:
                unk.append("param-description")
                p["description"] = ""
        elif f == "Title" and isinstance(a0, str):
            p["title"] = a0
        elif f == "Enum":
            p["enum"] = [x for x in a if isinstance(x, (str, int, float))]
        elif f.startswith("Default") and a:
            p["default"] = to_json(a0)
        elif f in ("Min", "Max", "MinLength", "MaxLength", "MinItems", "MaxItems", "MultipleOf"):
            key = {"Min": "minimum", "Max": "maximum"}.get(f, f[0].lower() + f[1:])
            p[key] = a0
        elif f == "Pattern" and isinstance(a0, str):
            p["pattern"] = a0
        elif f == "UniqueItems":
            p["uniqueItems"] = bool(a0)
        elif f == "Items":
            p["items"] = _go_schema(a0, unk)
        elif f == "WithStringItems":
            p["items"] = {"type": "string", **_prop_opts(a, unk)[0]}
        elif f == "WithNumberItems":
            p["items"] = {"type": "number", **_prop_opts(a, unk)[0]}
        elif f == "WithBooleanItems":
            p["items"] = {"type": "boolean"}
        elif f == "WithStringEnumItems":
            p["items"] = {"type": "string", "enum": a0 if isinstance(a0, list) else []}
        elif f == "Properties":
            p["properties"] = _go_schema(a0, unk) if isinstance(a0, dict) else {}
        elif f == "AdditionalProperties":
            p["additionalProperties"] = _go_schema(a0, unk)
    return p, required


def _go_schema(v, unk):
    """Convert a Go value (map literal or jsonschema.Schema literal) to JSON."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if not isinstance(k, str):
                continue
            # jsonschema.Schema struct fields are capitalised; map keys are not
            key = k if not re.match(r"^[A-Z]", k) else {"Ref": "$ref", "Defs": "$defs", "Schema": "$schema", "ID": "$id", "Types": "type"}.get(k, k[0].lower() + k[1:])
            out[key] = _go_schema(x, unk)
        return out
    if isinstance(v, list):
        return [_go_schema(x, unk) for x in v]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, GoCall):
        if v.fn in ("ToBoolPtr", "Ptr"):
            return _go_schema(v.args[0] if v.args else None, unk)
    unk.append("go-value")
    return {}


def _from_newtool(args, ctx, line):
    unk: list = []
    if not args or not isinstance(args[0], str):
        return None
    name = args[0]
    desc = ""
    props: dict = {}
    req: list = []
    ann = dict(MCPGO_DEFAULT_ANNOTATIONS)
    explicit: dict = {}
    schema_override = None
    for o in args[1:]:
        if isinstance(o, str):  # NewToolWithRawSchema(name, desc, raw)
            desc = o
            continue
        if isinstance(o, dict) and schema_override is None and ("type" in o or "properties" in o):
            schema_override = o
            continue
        if not isinstance(o, GoCall):
            unk.append("option")
            continue
        f = o.fn
        a0 = o.args[0] if o.args else None
        if f == "WithDescription":
            if isinstance(a0, str):
                desc = a0
            else:
                unk.append("description")
        elif f in TYPE_OF:
            if not isinstance(a0, str):
                unk.append("param-name")
                continue
            p, r = _prop_opts(o.args[1:], unk)
            t = TYPE_OF[f]
            prop = {"type": t} if t else {}
            prop.update(p)
            props[a0] = prop
            if r:
                req.append(a0)
        elif f in HINT_OPTS:
            ann[HINT_OPTS[f]] = bool(a0)
            explicit[HINT_OPTS[f]] = bool(a0)
        elif f == "WithTitleAnnotation" and isinstance(a0, str):
            ann["title"] = a0
            explicit["title"] = a0
        elif f == "WithToolAnnotation" and isinstance(a0, dict):
            for k, v in a0.items():
                if k in ANN_FIELDS:
                    ann[ANN_FIELDS[k]] = v
                    explicit[ANN_FIELDS[k]] = v
        elif f in ("WithRawInputSchema",):
            if isinstance(a0, dict):
                schema_override = a0
            else:
                unk.append("raw-schema")
        elif f in ("WithInputSchema",):
            unk.append("typed-schema")
    schema = schema_override if schema_override is not None else {"type": "object", "properties": props}
    if schema_override is None and req:
        schema["required"] = req
    t = {"name": name, "description": desc, "inputSchema": schema, "annotations": ann,
         "_explicit_annotations": explicit, "_src": {"file": ctx.path, "line": line, "via": "mcp-go"}}
    if unk:
        t["_unresolved"] = sorted(set(unk))
    return t


# --- go-sdk -----------------------------------------------------------------

STRUCT_RE = re.compile(r"type\s+(\w+)\s+struct\s*\{")
FIELD_RE = re.compile(r"^\s*(\w+)\s+([^\s`/]+)\s*(`[^`]*`)?")


def _struct_index(sources: dict[str, str]) -> dict[str, str]:
    out = {}
    for src in sources.values():
        for m in STRUCT_RE.finditer(src):
            depth = 1
            i = m.end()
            while i < len(src) and depth:
                if src[i] == "{":
                    depth += 1
                elif src[i] == "}":
                    depth -= 1
                i += 1
            out.setdefault(m.group(1), src[m.end(): i - 1])
    return out


def _type_schema(tp: str, structs: dict, depth: int) -> dict:
    tp = tp.lstrip("*")
    if tp.startswith("[]"):
        return {"type": "array", "items": _type_schema(tp[2:], structs, depth + 1)}
    if tp.startswith("map["):
        val = tp[tp.index("]") + 1:]
        return {"type": "object", "additionalProperties": _type_schema(val, structs, depth + 1)}
    base = tp.split(".")[-1]
    if base == "string":
        return {"type": "string"}
    if re.match(r"u?int\d*$", base):
        return {"type": "integer"}
    if base in ("float32", "float64"):
        return {"type": "number"}
    if base == "bool":
        return {"type": "boolean"}
    if base == "Time":
        return {"type": "string"}
    if base in structs and depth < 5:
        return _struct_schema(base, structs, depth + 1)
    return {}


def _struct_schema(name: str, structs: dict, depth: int = 0) -> dict | None:
    body = structs.get(name)
    if body is None:
        return None
    props = {}
    req = []
    for line in body.splitlines():
        m = FIELD_RE.match(line)
        if not m or m.group(1)[0].islower():
            continue
        fname, ftype, tag = m.group(1), m.group(2), m.group(3) or ""
        jm = re.search(r'json:"([^"]*)"', tag)
        jname = fname
        opt = False
        if jm:
            bits = jm.group(1).split(",")
            if bits[0] == "-":
                continue
            jname = bits[0] or fname
            opt = "omitempty" in bits or "omitzero" in bits
        s = _type_schema(ftype, structs, depth)
        dm = re.search(r'jsonschema:"((?:[^"\\]|\\.)*)"', tag)
        if dm:
            d = dm.group(1)
            if d.startswith("description="):
                d = d[len("description="):]
            s["description"] = d.replace('\\"', '"')
        props[jname] = s
        if not opt:
            req.append(jname)
    out = {"type": "object"}
    if req:
        out["required"] = req
    out["properties"] = props
    out["additionalProperties"] = False
    return out


def _handler_input_type(src: str, fn: str) -> str | None:
    m = re.search(r"func\s+(?:\([^)]*\)\s*)?" + re.escape(fn) + r"\s*\(([^)]*)\)", src)
    if not m:
        return None
    params = [p.strip() for p in m.group(1).split(",") if p.strip()]
    if params:
        last = params[-1].split()
        return last[-1].lstrip("*").split(".")[-1] if last else None
    return None


def extract_project(project: Project, sources: dict[str, str]) -> list[dict]:
    tools = []
    structs_box: list = [None]
    for ctx in project.files:
        project.budget[:] = [0, 200_000]
        try:
            tools += _extract_go_file(project, ctx, sources, structs_box)
        except Exception:  # noqa: BLE001 - includes BudgetExceeded; skip the file
            continue
    return tools


def _extract_go_file(project, ctx, sources, structs_box):
    tools = []
    if True:
        toks = ctx.toks
        ev = Evaluator(project, ctx)
        for i, t in enumerate(toks):
            if t.kind != "id":
                continue
            if t.val in ("NewTool", "NewToolWithRawSchema") and toks[i + 1].kind == "punct" and toks[i + 1].val == "(":
                ev.unknowns = []
                try:
                    args, _ = ev.parse_args(i + 1)
                except RecursionError:
                    continue
                tool = _from_newtool(args, ctx, t.line)
                if tool:
                    tools.append(tool)
            elif t.val == "Tool" and i > 0 and toks[i - 1].val == "." and toks[i + 1].kind == "punct" and toks[i + 1].val == "{" \
                    and toks[i - 2].kind == "id" and toks[i - 2].val == "mcp":
                unk: list = []
                ev.unknowns = unk
                try:
                    fields, end = ev.parse_composite(i + 1)
                except RecursionError:
                    continue
                if not isinstance(fields, dict):
                    continue
                name = fields.get("Name")
                if not isinstance(name, str):
                    continue
                desc = fields.get("Description")
                if not isinstance(desc, str):
                    if desc is not None:
                        unk.append("description")
                    desc = ""
                schema = None
                if "InputSchema" in fields:
                    sv = fields["InputSchema"]
                    if isinstance(sv, GoCall):
                        inner = next((a for a in sv.args if isinstance(a, dict)), None)
                        if inner is not None:
                            unk.append("schema-wrapper")  # e.g. WithPagination(&jsonschema.Schema{...})
                            sv = inner
                    if isinstance(sv, dict):
                        schema = _go_schema(sv, unk)
                    else:
                        unk.append("inputSchema")
                if schema is None:
                    # infer from the handler: next function-ish argument after the literal
                    if structs_box[0] is None:
                        structs_box[0] = _struct_index(sources)
                    schema = _infer_from_handler(ctx, ev, end, structs_box[0], sources, unk)
                ann = None
                if isinstance(fields.get("Annotations"), dict):
                    ann = {ANN_FIELDS[k]: v for k, v in fields["Annotations"].items() if k in ANN_FIELDS and isinstance(v, (bool, str))}
                tool = {"name": name, "description": desc, "inputSchema": schema}
                if ann:
                    tool["annotations"] = ann
                tool["_src"] = {"file": ctx.path, "line": t.line, "via": "go-sdk"}
                if unk:
                    tool["_unresolved"] = sorted(set(unk))
                tools.append(tool)
    return tools


def _infer_from_handler(ctx, ev, end, structs, sources, unk):
    toks = ctx.toks
    # look at the following few tokens for a handler: either an inline func literal or an identifier
    j = end
    depth = 0
    for k in range(end, min(end + 400, len(toks) - 1)):
        tk = toks[k]
        if tk.kind == "punct" and tk.val in ("(", "{", "["):
            depth += 1
        elif tk.kind == "punct" and tk.val in (")", "}", "]"):
            depth -= 1
            if depth < 0:
                break
        if tk.kind == "id" and tk.val == "func" and toks[k + 1].val == "(":
            close = ctx.bm.get(k + 1)
            if close:
                params = []
                cur = []
                for x in toks[k + 2: close]:
                    if x.kind == "punct" and x.val == ",":
                        params.append(cur)
                        cur = []
                    else:
                        cur.append(x)
                params.append(cur)
                last = params[-1]
                if last:
                    tname = last[-1].val if last[-1].kind == "id" else None
                    if tname and tname in structs:
                        return _struct_schema(tname, structs)
                    if tname in ("any",) or (tname == "}" if False else False):
                        return {"type": "object"}
            break
        if tk.kind == "id" and depth == 0 and k > end and toks[k - 1].val == "," and toks[k + 1].val in (",", ")"):
            fn = tk.val
            for src in sources.values():
                tn = _handler_input_type(src, fn)
                if tn and tn in structs:
                    return _struct_schema(tn, structs)
    unk.append("inferred-schema")
    return {"type": "object"}
