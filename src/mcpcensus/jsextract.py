"""Static extraction of MCP tool definitions from TypeScript/JavaScript."""

from __future__ import annotations

import re

from .cparse import BudgetExceeded, Evaluator, FileCtx, Func, Project, Unknown, Zod, is_zod_shape, to_json, zobject

FILE_BUDGET = 200_000  # parse_expr calls per file before giving up on it

SDK_SCHEMA_URI = "http://json-schema.org/draft-07/schema#"
SCHEMA_KEYS = ("inputSchema", "input_schema", "parameters", "argsSchema", "argsShape", "schema", "inputShape")
CALL_NAMES = ("tool", "registerTool", "addTool")
HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint", "title")


def _desc(v, unknowns):
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    unknowns.append("description")
    return ""


def _annotations(v):
    if isinstance(v, dict):
        out = {k: v[k] for k in HINTS if k in v and isinstance(v[k], (bool, str))}
        return out or None
    return None


DIALECT = {"v": "zod3"}  # set per file by extract_project


def _finish(s: dict) -> dict:
    """Apply the JSON Schema dialect the package's SDK/zod emits:
    zod3 + zod-to-json-schema: draft-07, additionalProperties false;
    zod4 toJSONSchema: 2020-12, additionalProperties false;
    SDK v2 (@modelcontextprotocol/server): 2020-12, input mode (no additionalProperties)."""
    d = DIALECT["v"]
    s = dict(s)
    if d == "v2":
        _strip_ap(s)
        s["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    elif d == "zod4":
        s["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    else:
        s["$schema"] = SDK_SCHEMA_URI
    return s


def _strip_ap(s):
    if isinstance(s, dict):
        if s.get("additionalProperties") is False:
            del s["additionalProperties"]
        for v in s.values():
            _strip_ap(v)
    elif isinstance(s, list):
        for v in s:
            _strip_ap(v)


def schema_from(v, unknowns, sdk: bool):
    """Turn an evaluated schema value into JSON Schema."""
    import copy

    if isinstance(v, Zod):
        s = copy.deepcopy(v.schema)
        return _finish(s) if sdk else s
    if is_zod_shape(v):
        s = copy.deepcopy(zobject(v, unknowns).schema)
        return _finish(s) if sdk else s
    if isinstance(v, dict):
        if not v and sdk:
            return {"type": "object", "properties": {}}
        return to_json(v, unknowns)
    if v is None:
        return None
    unknowns.append("inputSchema")
    return None


def _tool(name, desc, schema, ann, title, ctx, line, unknowns, how):
    t = {"name": name, "description": desc, "inputSchema": schema}
    if title:
        t["title"] = title
    if ann:
        t["annotations"] = ann
    t["_src"] = {"file": ctx.path, "line": line, "via": how}
    if unknowns:
        t["_unresolved"] = sorted(set(unknowns))
    return t


def _from_call(ev: Evaluator, ctx: FileCtx, i: int, method: str):
    """``x.tool(...)``, ``x.registerTool(...)``, ``x.addTool({...})``."""
    toks = ctx.toks
    args, _ = ev.parse_args(i + 1)
    unk: list = []
    ev.unknowns = unk
    line = toks[i].line
    if not args:
        return None
    if method == "registerTool" and isinstance(args[0], str):
        cfg = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        schema_v = cfg.get("inputSchema")
        schema = schema_from(schema_v, unk, sdk=True) if schema_v is not None else {"type": "object", "properties": {}}
        return _tool(args[0], _desc(cfg.get("description"), unk), schema, _annotations(cfg.get("annotations")),
                     cfg.get("title") if isinstance(cfg.get("title"), str) else None, ctx, line, unk, "registerTool")
    if method == "tool" and isinstance(args[0], str):
        name = args[0]
        desc = ""
        shape = None
        ann = None
        rest = args[1:]
        if rest and isinstance(rest[0], str):
            desc = rest[0]
            rest = rest[1:]
        elif rest and isinstance(rest[0], Unknown):
            unk.append("description")
            rest = rest[1:]
        if rest and not isinstance(rest[0], Func):
            if isinstance(rest[0], dict) and set(rest[0]) and set(rest[0]) <= set(HINTS):
                ann = _annotations(rest[0])
            else:
                shape = rest[0]
            rest = rest[1:]
        if rest and isinstance(rest[0], dict):
            ann = _annotations(rest[0])
        schema = schema_from(shape, unk, sdk=True) if shape is not None else {"type": "object", "properties": {}}
        return _tool(name, desc, schema, ann, None, ctx, line, unk, "tool")
    if method in ("addTool", "tool", "registerTool") and isinstance(args[0], dict):
        return _from_object(args[0], ev, ctx, line, unk, method, require_schema=False)
    return None


def _from_object(obj: dict, ev, ctx, line, unk, how, require_schema=True):
    name = obj.get("name")
    if not isinstance(name, str) or not name:
        return None
    # Toolkits such as paypal/agent-toolkit keep a display label in `name` and
    # register the MCP tool under `method`.
    method = obj.get("method")
    if " " in name and isinstance(method, str) and re.fullmatch(r"[A-Za-z_][\w.-]*", method):
        obj = dict(obj, name=method, title=obj.get("title") or name)
        name = method
    if how == "object" and (re.search(r"\s", name) or "uriTemplate" in obj or "uri" in obj):
        return None  # display labels and MCP resources, not tool names
    sk = next((k for k in SCHEMA_KEYS if k in obj), None)
    if sk is None and require_schema:
        return None
    sv = obj.get(sk) if sk else None
    if sk in ("parameters", "schema") and not (isinstance(sv, (Zod, dict)) or is_zod_shape(sv)):
        return None
    if isinstance(sv, dict) and not is_zod_shape(sv) and sv and "type" not in sv and "properties" not in sv and not any(isinstance(x, Zod) for x in sv.values()):
        # a dict under "schema" that is not a schema at all
        if sk != "inputSchema":
            return None
    if "description" not in obj and sk != "inputSchema":
        return None
    sdk_like = isinstance(sv, Zod) or is_zod_shape(sv)
    schema = schema_from(sv, unk, sdk=sdk_like) if sv is not None else {"type": "object", "properties": {}}
    ann = _annotations(obj.get("annotations"))
    title = obj.get("title") if isinstance(obj.get("title"), str) else None
    return _tool(name, _desc(obj.get("description"), unk), schema, ann, title, ctx, line, unk, how)


def _class_tools(ev: Evaluator, ctx: FileCtx):
    """Tools declared as class fields: ``name = "x"; description = "..."; argsShape = {...}``."""
    toks = ctx.toks
    out = []
    for i, t in enumerate(toks):
        if not (t.kind == "id" and t.val == "class" and toks[i + 1].kind == "id"):
            continue
        j = i + 2
        while toks[j].kind != "eof" and not (toks[j].kind == "punct" and toks[j].val == "{"):
            j += 1
        end = ctx.bm.get(j)
        if end is None:
            continue
        fields: dict = {}
        methods: set = set()
        k = j + 1
        unk: list = []
        ev.unknowns = unk
        line = t.line
        while k < end:
            tk = toks[k]
            if tk.kind == "punct" and tk.val in ("{", "(", "[") and k in ctx.bm:
                k = ctx.bm[k] + 1
                continue
            if tk.kind == "id" and tk.val in ("public", "protected", "private", "readonly", "static", "override", "declare", "abstract"):
                k += 1
                continue
            if tk.kind == "id" and toks[k + 1].kind == "punct" and toks[k + 1].val in ("(", "<"):
                methods.add(tk.val)
            if tk.kind == "id" and k + 1 < end:
                nk = k + 1
                if toks[nk].kind == "punct" and toks[nk].val in ("?", "!"):
                    nk += 1
                if toks[nk].kind == "punct" and toks[nk].val == ":":
                    nk = ctx.skip_type(nk + 1, stop={"=", ";"})
                if toks[nk].kind == "punct" and toks[nk].val == "=":
                    v, k2 = ev.parse_expr(nk + 1)
                    fields[tk.val] = v
                    k = max(k2, nk + 1)
                    continue
            k += 1
        name = fields.get("name")
        if not isinstance(name, str) and isinstance(fields.get("toolName"), str):
            name = fields["toolName"]
            fields["name"] = name
        schema_methods = methods & set(SCHEMA_KEYS)
        if isinstance(name, str) and name and "description" in fields and not any(s in fields for s in SCHEMA_KEYS) and schema_methods:
            unk.append("inputSchema")
            fields[sorted(schema_methods)[0]] = {}
            tool = _from_object(fields, ev, ctx, line, unk, "class", require_schema=True)
            if tool:
                tool["inputSchema"] = {"type": "object"}
                tool["_unresolved"] = sorted(set(unk))
                out.append((j, end, tool))
            continue
        if isinstance(name, str) and name and "description" in fields and any(s in fields for s in SCHEMA_KEYS):
            tool = _from_object(fields, ev, ctx, line, unk, "class", require_schema=True)
            if tool:
                # class-based tools are registered through the SDK
                sk = next(s for s in SCHEMA_KEYS if s in fields)
                sv = fields[sk]
                if is_zod_shape(sv) or isinstance(sv, Zod):
                    tool["inputSchema"] = schema_from(sv, unk, sdk=True)
                out.append((j, end, tool))
    return out


def extract_project(project: Project) -> list[dict]:
    tools: list[dict] = []
    for ctx in project.files:
        project.budget[:] = [0, FILE_BUDGET]
        try:
            tools += _extract_file(project, ctx)
        except (IndexError, KeyError, TypeError, ValueError, AttributeError, RecursionError, BudgetExceeded):
            continue  # a construct the evaluator cannot follow; skip this file
    return tools


def _extract_file(project: Project, ctx) -> list[dict]:
    tools: list[dict] = []
    if True:
        DIALECT["v"] = getattr(ctx, "dialect", "zod3")
        ev = Evaluator(project, ctx)
        toks = ctx.toks
        consumed: list[tuple[int, int]] = []
        for i, t in enumerate(toks):
            if t.kind == "id" and t.val in CALL_NAMES and i > 0 and toks[i - 1].kind == "punct" and toks[i - 1].val in (".", "?.") \
                    and toks[i + 1].kind == "punct" and toks[i + 1].val == "(":
                try:
                    tool = _from_call(ev, ctx, i, t.val)
                except RecursionError:
                    tool = None
                if tool:
                    tools.append(tool)
                    consumed.append((i, ctx.bm.get(i + 1, i + 1)))
        try:
            for s, e, tool in _class_tools(ev, ctx):
                tools.append(tool)
                consumed.append((s, e))
        except RecursionError:
            pass
        seen_open: set[int] = set()
        for i, t in enumerate(toks):
            if t.kind not in ("id", "str") or t.val not in SCHEMA_KEYS:
                continue
            if not (toks[i + 1].kind == "punct" and toks[i + 1].val == ":"):
                continue
            if not (toks[i - 1].kind == "punct" and toks[i - 1].val in ("{", ",")):
                continue
            o = _enclosing_brace(ctx, i)
            if o is None or o in seen_open or any(a <= o <= b for a, b in consumed):
                continue
            seen_open.add(o)
            unk: list = []
            ev.unknowns = unk
            try:
                obj, _ = ev.parse_object(o)
            except RecursionError:
                continue
            tool = _from_object(obj, ev, ctx, toks[o].line, unk, "object")
            if tool:
                tools.append(tool)
    return tools


def _enclosing_brace(ctx: FileCtx, i: int):
    toks, bm = ctx.toks, ctx.bm
    j = i - 1
    while j >= 0:
        t = toks[j]
        if t.kind == "punct":
            if t.val in (")", "]", "}") and j in bm:
                j = bm[j] - 1
                continue
            if t.val == "{":
                return j if j in bm else None
            if t.val in ("(", "["):
                return None
        j -= 1
    return None
