"""Static extraction of MCP tool definitions from Python, using ``ast`` only.

Covers FastMCP-style decorators (``@mcp.tool()`` in the official ``mcp``
SDK and in ``fastmcp``) whose schema comes from the function signature, and
low-level ``Tool(name=..., description=..., inputSchema=...)`` constructions
whose schema may come from ``SomeModel.model_json_schema()``. The schema
generation imitates pydantic v2 for the common annotations.
"""

from __future__ import annotations

import ast
import inspect
import json
import textwrap

HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint", "title")
SKIP_PARAM_TYPES = {"Context", "FastMCPContext", "RequestContext", "ServerSession"}


class _Unknown:
    def __init__(self, why=""):
        self.why = why


UNK = _Unknown()


def _title(name: str) -> str:
    return " ".join(w.capitalize() for w in name.replace("-", "_").split("_") if w) or name


class PyProject:
    def __init__(self, files: dict[str, str]):
        self.trees: dict[str, ast.Module] = {}
        for path, src in files.items():
            try:
                self.trees[path] = ast.parse(src)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                continue
        self.assigns: dict[str, list[ast.AST]] = {}
        self.classes: dict[str, ast.ClassDef] = {}
        self.funcs: dict[str, ast.AST] = {}
        for tree in self.trees.values():
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            self.assigns.setdefault(t.id, []).append(node.value)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                    self.assigns.setdefault(node.target.id, []).append(node.value)
                elif isinstance(node, ast.ClassDef):
                    self.classes.setdefault(node.name, node)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.funcs.setdefault(node.name, node)
        self._resolving: set = set()

    # -- literal evaluation
    def ev(self, node, unk: list, depth: int = 0):
        if depth > 30 or node is None:
            return UNK
        d = depth + 1
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.JoinedStr):
            out = []
            for v in node.values:
                if isinstance(v, ast.Constant):
                    out.append(str(v.value))
                elif isinstance(v, ast.FormattedValue):
                    x = self.ev(v.value, unk, d)
                    if isinstance(x, (str, int, float)) and not isinstance(x, bool):
                        out.append(str(x))
                    else:
                        unk.append("fstring")
                        out.append("{" + _src(v.value) + "}")
            return "".join(out)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            a, b = self.ev(node.left, unk, d), self.ev(node.right, unk, d)
            if isinstance(a, str) and isinstance(b, str):
                return a + b
            if isinstance(a, list) and isinstance(b, list):
                return a + b
            if isinstance(a, str) or isinstance(b, str):
                unk.append("concat")
                return (a if isinstance(a, str) else "") + (b if isinstance(b, str) else "")
            return UNK
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            a = self.ev(node.left, unk, d)
            if isinstance(a, str):
                unk.append("format")
                return a
            return UNK
        if isinstance(node, ast.Dict):
            out = {}
            for k, v in zip(node.keys, node.values):
                if k is None:
                    sub = self.ev(v, unk, d)
                    if isinstance(sub, dict):
                        out.update(sub)
                    continue
                kk = self.ev(k, unk, d)
                if isinstance(kk, (str, int)):
                    out[kk] = self.ev(v, unk, d)
            return out
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            out = []
            for e in node.elts:
                if isinstance(e, ast.Starred):
                    v = self.ev(e.value, unk, d)
                    if isinstance(v, list):
                        out.extend(v)
                else:
                    out.append(self.ev(e, unk, d))
            return out
        if isinstance(node, ast.Name):
            if node.id in ("True", "False", "None"):
                return {"True": True, "False": False, "None": None}[node.id]
            vals = self.assigns.get(node.id)
            if vals and node.id not in self._resolving:
                self._resolving.add(node.id)
                try:
                    return self.ev(vals[0], unk, d)
                finally:
                    self._resolving.discard(node.id)
            return _Unknown("name:" + node.id)
        if isinstance(node, ast.Attribute):
            if node.attr == "value":
                return self.ev(node.value, unk, d)
            base = node.value
            if isinstance(base, ast.Name) and base.id in self.classes:
                cls = self.classes[base.id]
                for st in cls.body:
                    if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == node.attr for t in st.targets):
                        return self.ev(st.value, unk, d)
                    if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.target.id == node.attr and st.value is not None:
                        return self.ev(st.value, unk, d)
            return _Unknown("attr:" + node.attr)
        if isinstance(node, ast.Call):
            fn = node.func
            fname = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if fname in ("model_json_schema", "schema") and isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                s = self.model_schema(fn.value.id, unk)
                return s if s is not None else UNK
            if fname in ("dedent", "cleandoc") and node.args:
                s = self.ev(node.args[0], unk, d)
                return (textwrap.dedent(s) if fname == "dedent" else inspect.cleandoc(s)) if isinstance(s, str) else UNK
            if isinstance(fn, ast.Attribute) and fname in ("strip", "rstrip", "lstrip", "format", "join", "replace"):
                base = self.ev(fn.value, unk, d)
                if isinstance(base, str):
                    if fname == "join":
                        arg = self.ev(node.args[0], unk, d) if node.args else UNK
                        if isinstance(arg, list):
                            return base.join(x if isinstance(x, str) else "" for x in arg)
                        return UNK
                    if fname == "format":
                        unk.append("format")
                        return base
                    if fname == "replace" and len(node.args) == 2:
                        a, b = self.ev(node.args[0], unk, d), self.ev(node.args[1], unk, d)
                        if isinstance(a, str) and isinstance(b, str):
                            return base.replace(a, b)
                        return base
                    return getattr(base, fname)()
            if fname == "loads" and node.args:
                s = self.ev(node.args[0], unk, d)
                if isinstance(s, str):
                    try:
                        return json.loads(s)
                    except ValueError:
                        return UNK
            if fname == "dict":
                return {kw.arg: self.ev(kw.value, unk, d) for kw in node.keywords if kw.arg}
            if fname == "ToolAnnotations":
                return {kw.arg: self.ev(kw.value, unk, d) for kw in node.keywords if kw.arg}
            return _Unknown("call:" + fname)
        if isinstance(node, ast.IfExp):
            unk.append("ifexp")
            return self.ev(node.body, unk, d)
        return _Unknown(type(node).__name__)

    # -- pydantic-like schemas
    def ann_schema(self, ann, unk: list, defs: dict, depth: int = 0) -> tuple[dict, dict]:
        """Return (schema, field_info) for a type annotation. field_info may
        carry description/default from Annotated[..., Field(...)]."""
        info: dict = {}
        if ann is None:
            return {}, info
        if depth > 8:
            return {}, info
        d = depth + 1
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return {}, info
        if isinstance(ann, ast.Constant) and ann.value is None:
            return {"type": "null"}, info
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            parts = _flatten_union(ann)
            return self._union([self.ann_schema(p, unk, defs, d)[0] for p in parts]), info
        name = _ann_name(ann)
        if isinstance(ann, ast.Subscript):
            base = _ann_name(ann.value)
            sl = ann.slice
            args = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            if base == "Annotated":
                s, _ = self.ann_schema(args[0], unk, defs, d)
                for extra in args[1:]:
                    info.update(self.field_info(extra, unk))
                return s, info
            if base == "Optional":
                return self._union([self.ann_schema(args[0], unk, defs, d)[0], {"type": "null"}]), info
            if base == "Union":
                return self._union([self.ann_schema(a, unk, defs, d)[0] for a in args]), info
            if base in ("list", "List", "Sequence", "set", "Set", "tuple", "Tuple", "Iterable", "frozenset"):
                items = self.ann_schema(args[0], unk, defs, d)[0] if args else {}
                s = {"items": items, "type": "array"}
                if base in ("set", "Set", "frozenset"):
                    s["uniqueItems"] = True
                return s, info
            if base in ("dict", "Dict", "Mapping"):
                val = self.ann_schema(args[1], unk, defs, d)[0] if len(args) > 1 else {}
                return {"additionalProperties": val if val else True, "type": "object"}, info
            if base == "Literal":
                vals = [self.ev(a, unk) for a in args]
                vals = [v for v in vals if isinstance(v, (str, int, float, bool))]
                if len(vals) == 1:
                    return {"const": vals[0], "type": _jtype(vals[0])}, info
                t = {_jtype(v) for v in vals}
                s = {"enum": vals}
                if len(t) == 1:
                    s["type"] = t.pop()
                return s, info
            return {}, info
        simple = {"str": "string", "int": "integer", "float": "number", "bool": "boolean", "bytes": "string"}
        if name in simple:
            return {"type": simple[name]}, info
        if name in ("list", "List"):
            return {"items": {}, "type": "array"}, info
        if name in ("dict", "Dict"):
            return {"additionalProperties": True, "type": "object"}, info
        if name in ("Any", "object", ""):
            return {}, info
        if name in ("AnyUrl", "HttpUrl", "AnyHttpUrl", "FileUrl"):
            s = {"format": "uri", "minLength": 1, "type": "string"}
            if name == "HttpUrl":
                s["maxLength"] = 2083
            return s, info
        if name in ("Path", "PurePath", "FilePath", "DirectoryPath"):
            return {"format": "path", "type": "string"}, info
        if name in ("UUID", "UUID4"):
            return {"format": "uuid", "type": "string"}, info
        if name in ("EmailStr",):
            return {"format": "email", "type": "string"}, info
        if name in ("datetime",):
            return {"format": "date-time", "type": "string"}, info
        if name in ("date",):
            return {"format": "date", "type": "string"}, info
        if name in self.classes:
            cls = self.classes[name]
            bases = {_ann_name(b) for b in cls.bases}
            if bases & {"Enum", "StrEnum", "IntEnum", "str"} and not bases & {"BaseModel"}:
                vals = []
                for st in cls.body:
                    if isinstance(st, ast.Assign):
                        v = self.ev(st.value, unk)
                        if isinstance(v, (str, int)):
                            vals.append(v)
                s = {"enum": vals, "title": name}
                if vals and all(isinstance(v, str) for v in vals):
                    s["type"] = "string"
                defs[name] = s
                return {"$ref": f"#/$defs/{name}"}, info
            if name not in defs:
                defs[name] = {}
                defs[name] = self._model(cls, unk, defs, d)
            return {"$ref": f"#/$defs/{name}"}, info
        unk.append("type:" + name)
        return {}, info

    def _union(self, schemas: list[dict]) -> dict:
        return {"anyOf": schemas}

    def field_info(self, node, unk) -> dict:
        info: dict = {}
        if isinstance(node, ast.Call) and _ann_name(node.func) in ("Field", "Parameter", "Param"):
            if node.args:
                v = self.ev(node.args[0], unk)
                if not (isinstance(v, _Unknown) or (isinstance(node.args[0], ast.Constant) and node.args[0].value is Ellipsis)):
                    info["default"] = v
            for kw in node.keywords:
                if kw.arg == "description":
                    v = self.ev(kw.value, unk)
                    info["description"] = v if isinstance(v, str) else ""
                    if not isinstance(v, str):
                        unk.append("param-description")
                elif kw.arg == "default":
                    v = self.ev(kw.value, unk)
                    if not isinstance(v, _Unknown):
                        info["default"] = v
                elif kw.arg in ("ge", "gt", "le", "lt", "min_length", "max_length", "pattern", "title", "examples"):
                    v = self.ev(kw.value, unk)
                    key = {"ge": "minimum", "gt": "exclusiveMinimum", "le": "maximum", "lt": "exclusiveMaximum",
                           "min_length": "minLength", "max_length": "maxLength"}.get(kw.arg, kw.arg)
                    if not isinstance(v, _Unknown):
                        info[key] = v
                elif kw.arg == "default_factory":
                    info["_has_default"] = True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            pass
        return info

    def _model(self, cls: ast.ClassDef, unk, defs, depth) -> dict:
        props = {}
        req = []
        for st in cls.body:
            if not (isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)):
                continue
            fname = st.target.id
            if fname.startswith("_") or _ann_name(st.annotation) == "ClassVar":
                continue
            s, info = self.ann_schema(st.annotation, unk, defs, depth)
            has_default = False
            if st.value is not None:
                fi = self.field_info(st.value, unk) if isinstance(st.value, ast.Call) else {}
                if fi:
                    info.update(fi)
                    has_default = "default" in fi or fi.get("_has_default", False)
                else:
                    v = self.ev(st.value, unk)
                    if not isinstance(v, _Unknown):
                        info["default"] = v
                    has_default = True
            props[fname] = _merge_field(s, info, fname)
            if not has_default and "default" not in info and not info.get("_has_default"):
                req.append(fname)
        out: dict = {}
        doc = ast.get_docstring(cls)
        if doc:
            out["description"] = doc
        out["properties"] = props
        if req:
            out["required"] = req
        out["title"] = cls.name
        out["type"] = "object"
        return out

    def model_schema(self, name: str, unk: list) -> dict | None:
        cls = self.classes.get(name)
        if cls is None:
            return None
        defs: dict = {}
        s = self._model(cls, unk, defs, 0)
        defs.pop(name, None)
        if defs:
            s = {"$defs": defs, **s}
        return s


def _merge_field(s: dict, info: dict, fname: str) -> dict:
    out = dict(s)
    for k, v in info.items():
        if k.startswith("_"):
            continue
        if k == "default":
            out["default"] = v if not isinstance(v, _Unknown) else None
        else:
            out[k] = v
    out.setdefault("title", _title(fname))
    if "$ref" in out and len(out) > 1:
        # pydantic keeps sibling keys next to $ref in v2
        pass
    return out


def _flatten_union(node) -> list:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flatten_union(node.left) + _flatten_union(node.right)
    return [node]


def _ann_name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _ann_name(node.value)
    return ""


def _jtype(v) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    return "string"


def _src(node) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return "?"


def _strip_titles(s):
    if isinstance(s, dict):
        return {k: _strip_titles(v) for k, v in s.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(s, list):
        return [_strip_titles(x) for x in s]
    return s


def _is_tool_decorator(dec) -> tuple[bool, ast.Call | None]:
    call = dec if isinstance(dec, ast.Call) else None
    target = dec.func if call else dec
    if isinstance(target, ast.Attribute) and target.attr == "tool":
        return True, call
    if isinstance(target, ast.Name) and target.id in ("tool", "mcp_tool"):
        return True, call
    return False, None


def function_tool(proj: PyProject, fn, kw: dict, flavor: str, path: str, unk: list) -> dict | None:
    name = kw.get("name")
    if not isinstance(name, str):
        name = fn.name
    desc = kw.get("description")
    if not isinstance(desc, str):
        raw = ast.get_docstring(fn, clean=False)
        if raw is None:
            desc = ""
        else:
            desc = inspect.cleandoc(raw) if flavor == "fastmcp" else raw
    defs: dict = {}
    props = {}
    req = []
    a = fn.args
    params = list(a.posonlyargs) + list(a.args)
    defaults = [None] * (len(params) - len(a.defaults)) + list(a.defaults)
    params += list(a.kwonlyargs)
    defaults += list(a.kw_defaults)
    for p, dflt in zip(params, defaults):
        if p.arg in ("self", "cls"):
            continue
        aname = _ann_name(p.annotation) if p.annotation is not None else ""
        if aname in SKIP_PARAM_TYPES or (isinstance(p.annotation, ast.Subscript) and _ann_name(p.annotation.value) in SKIP_PARAM_TYPES):
            continue
        if p.arg in ("ctx", "context") and (aname.endswith("Context") or p.annotation is None):
            continue
        s, info = proj.ann_schema(p.annotation, unk, defs) if p.annotation is not None else ({}, {})
        has_default = dflt is not None
        if dflt is not None:
            if isinstance(dflt, ast.Call) and _ann_name(dflt.func) in ("Field", "Parameter"):
                fi = proj.field_info(dflt, unk)
                info.update(fi)
                has_default = "default" in fi or fi.get("_has_default", False)
            else:
                v = proj.ev(dflt, unk)
                info["default"] = None if isinstance(v, _Unknown) else v
        if "default" in info:
            has_default = True
        props[p.arg] = _merge_field(s, info, p.arg)
        if not has_default:
            req.append(p.arg)
    schema: dict = {}
    if defs:
        schema["$defs"] = defs
    schema["properties"] = props
    if req:
        schema["required"] = req
    schema["title"] = f"{fn.name}Arguments"
    schema["type"] = "object"
    if flavor == "fastmcp":
        schema = _strip_titles(schema)
        schema.pop("title", None)
    t = {"name": name, "description": desc, "inputSchema": schema}
    title = kw.get("title")
    if isinstance(title, str):
        t["title"] = title
    ann = kw.get("annotations")
    if isinstance(ann, dict):
        ann = {k: v for k, v in ann.items() if k in HINTS and isinstance(v, (bool, str))}
        if ann:
            t["annotations"] = ann
    t["_src"] = {"file": path, "line": fn.lineno, "via": f"decorator:{flavor}"}
    return t


def extract_project(files: dict[str, str]) -> list[dict]:
    proj = PyProject(files)
    tools = []
    for path, tree in proj.trees.items():
        src = files[path]
        flavor = "fastmcp" if ("from fastmcp" in src or "import fastmcp" in src) else "mcp"
        mentions_mcp = "mcp" in src.lower()
        if not mentions_mcp:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    ok, call = _is_tool_decorator(dec)
                    if not ok:
                        continue
                    unk: list = []
                    kw = {k.arg: proj.ev(k.value, unk) for k in (call.keywords if call else []) if k.arg}
                    if call and call.args:
                        v = proj.ev(call.args[0], unk)
                        if isinstance(v, str):
                            kw.setdefault("name", v)
                    t = function_tool(proj, node, kw, flavor, path, unk)
                    if t:
                        if unk:
                            t["_unresolved"] = sorted(set(unk))
                        tools.append(t)
                    break
            elif isinstance(node, ast.Call):
                fname = _ann_name(node.func)
                if fname == "Tool" and node.keywords:
                    unk = []
                    kw = {k.arg: k.value for k in node.keywords if k.arg}
                    if "name" not in kw:
                        continue
                    name = proj.ev(kw["name"], unk)
                    if not isinstance(name, str):
                        continue
                    desc = proj.ev(kw["description"], unk) if "description" in kw else ""
                    if not isinstance(desc, str):
                        unk.append("description")
                        desc = ""
                    schema = None
                    sk = kw.get("inputSchema") or kw.get("input_schema") or kw.get("parameters")
                    if sk is not None:
                        schema = proj.ev(sk, unk)
                        if not isinstance(schema, dict):
                            unk.append("inputSchema")
                            schema = None
                        else:
                            schema = _plain(schema, unk)
                    t = {"name": name, "description": desc, "inputSchema": schema}
                    if "annotations" in kw:
                        ann = proj.ev(kw["annotations"], unk)
                        if isinstance(ann, dict):
                            ann = {k: v for k, v in ann.items() if k in HINTS and isinstance(v, (bool, str))}
                            if ann:
                                t["annotations"] = ann
                    t["_src"] = {"file": path, "line": node.lineno, "via": "Tool()"}
                    if unk:
                        t["_unresolved"] = sorted(set(unk))
                    tools.append(t)
                elif fname == "add_tool" and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id in proj.funcs:
                    unk = []
                    kw = {k.arg: proj.ev(k.value, unk) for k in node.keywords if k.arg}
                    t = function_tool(proj, proj.funcs[node.args[0].id], kw, flavor, path, unk)
                    if t:
                        t["_src"]["via"] = "add_tool"
                        if unk:
                            t["_unresolved"] = sorted(set(unk))
                        tools.append(t)
    return tools


def _plain(v, unk):
    if isinstance(v, dict):
        return {str(k): _plain(x, unk) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x, unk) for x in v]
    if isinstance(v, _Unknown):
        unk.append("schema-part")
        return None
    return v
