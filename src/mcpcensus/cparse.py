"""A small tokenizer and literal evaluator for C-like languages (JS/TS, Go).

It does not execute anything. It understands enough of the expression
grammar to evaluate string/number/array/object literals, string
concatenation, template literals, references to constants, TS enums, and
method chains on zod schemas. Everything else evaluates to ``Unknown``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# tokens


@dataclass
class Tok:
    kind: str  # id str num punct tpl regex eof
    val: object
    line: int
    pos: int = 0


PUNCTS = sorted(
    """>>>= ... === !== **= <<= >>= >>> ?.( ?. ?? ??= &&= ||= => == != <= >= && || ++ -- += -= *= /= %= &= |= ^= << >> ** := <- { } ( ) [ ] ; , < > + - * / % & | ^ ! ~ ? : = . @ #""".split(),
    key=len,
    reverse=True,
)
REGEX_PREV = set("( , = : [ ! & | ? { } ; + - * % < > ~ ^ => == === != !== && || ?? return typeof case do else in of new delete void throw yield await".split())
ID_RE = re.compile(r"[A-Za-z_$À-￿][\w$À-￿]*")
NUM_RE = re.compile(r"0[xXoObB][0-9a-fA-F_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?")
ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": ""}


def _unescape(s: str, i: int, quote: str) -> tuple[str, int]:
    out = []
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n:
            d = s[i + 1]
            if d in ESC:
                out.append(ESC[d])
                i += 2
            elif d == "u":
                if i + 2 < n and s[i + 2] == "{":
                    j = s.find("}", i)
                    try:
                        out.append(chr(int(s[i + 3 : j], 16)))
                    except ValueError:
                        pass
                    i = j + 1
                else:
                    try:
                        out.append(chr(int(s[i + 2 : i + 6], 16)))
                    except ValueError:
                        pass
                    i += 6
            elif d == "x":
                try:
                    out.append(chr(int(s[i + 2 : i + 4], 16)))
                except ValueError:
                    pass
                i += 4
            elif d == "\r":
                i += 3 if s[i + 2 : i + 3] == "\n" else 2
            else:
                out.append(d)
                i += 2
        elif c == quote:
            return "".join(out), i + 1
        elif c == "\n" and quote in "\"'":
            return "".join(out), i  # unterminated; stop at line end
        else:
            out.append(c)
            i += 1
    return "".join(out), i


def tokenize(src: str, lang: str = "js") -> list[Tok]:
    toks: list[Tok] = []
    i = 0
    n = len(src)
    line = 1
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r﻿ ":
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            line += src.count("\n", i, j)
            i = j
            continue
        start_line = line
        if c in "\"'":
            if lang == "go" and c == "'":
                j = i + 1
                while j < n and src[j] != "'":
                    j += 2 if src[j] == "\\" else 1
                toks.append(Tok("num", 0, line, i))
                i = j + 1
                continue
            s, j = _unescape(src, i + 1, c)
            toks.append(Tok("str", s, line, i))
            i = j
            continue
        if c == "`":
            if lang == "go":
                j = src.find("`", i + 1)
                j = n if j < 0 else j
                toks.append(Tok("str", src[i + 1 : j], line, i))
                line += src.count("\n", i, j)
                i = j + 1
                continue
            parts, j = _template(src, i + 1)
            line += src.count("\n", i, j)
            toks.append(Tok("tpl", parts, start_line, i))
            i = j
            continue
        if c == "/" and lang == "js":
            prev = toks[-1] if toks else None
            if prev is None or (prev.kind == "punct" and prev.val in REGEX_PREV) or (prev.kind == "id" and prev.val in REGEX_PREV):
                j = i + 1
                in_class = False
                while j < n and src[j] != "\n":
                    ch = src[j]
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == "[":
                        in_class = True
                    elif ch == "]":
                        in_class = False
                    elif ch == "/" and not in_class:
                        break
                    j += 1
                if j < n and src[j] == "/":
                    body = src[i + 1 : j]
                    j += 1
                    while j < n and src[j].isalpha():
                        j += 1
                    toks.append(Tok("regex", body, line, i))
                    i = j
                    continue
        m = ID_RE.match(src, i)
        if m:
            toks.append(Tok("id", m.group(0), line, i))
            i = m.end()
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = NUM_RE.match(src, i)
            if m and m.end() > i:
                txt = m.group(0).replace("_", "").rstrip("n")
                try:
                    v: object = int(txt, 0) if not re.search(r"[.eE]", txt) or txt.startswith(("0x", "0X")) else float(txt)
                except ValueError:
                    try:
                        v = float(txt)
                    except ValueError:
                        v = 0
                toks.append(Tok("num", v, line, i))
                i = m.end()
                continue
        for p in PUNCTS:
            if src.startswith(p, i):
                if p == "?.(":
                    p = "?."
                toks.append(Tok("punct", p, line, i))
                i += len(p)
                break
        else:
            i += 1
    for _ in range(8):  # padding so look-ahead never runs off the end
        toks.append(Tok("eof", None, line, n))
    return toks


def _template(src: str, i: int) -> tuple[list, int]:
    """Parse a template literal body starting after the backtick.
    Returns parts: str or ("expr", source)."""
    parts: list = []
    buf: list[str] = []
    n = len(src)
    while i < n:
        c = src[i]
        if c == "\\" and i + 1 < n:
            d = src[i + 1]
            if d in ESC:
                buf.append(ESC[d])
            elif d in "u":
                try:
                    buf.append(chr(int(src[i + 2 : i + 6], 16)))
                    i += 4
                except ValueError:
                    pass
            else:
                buf.append(d)
            i += 2
            continue
        if c == "`":
            if buf:
                parts.append("".join(buf))
            return parts, i + 1
        if c == "$" and i + 1 < n and src[i + 1] == "{":
            if buf:
                parts.append("".join(buf))
                buf = []
            depth = 1
            j = i + 2
            while j < n and depth:
                ch = src[j]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                elif ch in "\"'":
                    _, j = _unescape(src, j + 1, ch)
                    continue
                elif ch == "`":
                    _, j = _template(src, j + 1)
                    continue
                j += 1
            parts.append(("expr", src[i + 2 : j - 1]))
            i = j
            continue
        buf.append(c)
        i += 1
    if buf:
        parts.append("".join(buf))
    return parts, n


def bracket_map(toks: list[Tok]) -> dict[int, int]:
    """Map index of each opening bracket to its closing bracket (and back)."""
    m: dict[int, int] = {}
    stack: list[int] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    for i, t in enumerate(toks):
        if t.kind != "punct":
            continue
        v = t.val
        if v in ("(", "[", "{"):
            stack.append(i)
        elif v in pairs:
            # tolerate mismatches: pop until matching kind
            while stack and toks[stack[-1]].val != pairs[v]:
                stack.pop()
            if stack:
                o = stack.pop()
                m[o] = i
                m[i] = o
    return m


def enclosing_open(toks: list[Tok], bm: dict[int, int], idx: int, kind: str = "{") -> int | None:
    """Nearest opening bracket of ``kind`` that encloses idx."""
    j = idx - 1
    while j >= 0:
        t = toks[j]
        if t.kind == "punct":
            if t.val in (")", "]", "}") and j in bm:
                j = bm[j] - 1
                continue
            if t.val in ("(", "[", "{"):
                if t.val == kind:
                    return j
                # crossing a different bracket kind: keep looking outward
        j -= 1
    return None


# --------------------------------------------------------------------------
# values


@dataclass
class Unknown:
    why: str = ""

    def __bool__(self):
        return False


@dataclass
class Func:
    """A function value. If its body is a single expression (arrow body or a
    block that starts with ``return``), calls to it can be inlined."""

    start: int = 0
    params: list = field(default_factory=list)
    body: int | None = None  # token index of the returned expression
    ctx: object = None


@dataclass
class Method:
    obj: object
    name: str


@dataclass
class Namespace:
    """A module-like identifier such as ``z`` (zod) or ``mcp`` (Go)."""

    name: str
    path: tuple = ()


class Zod:
    """A zod schema, converted to JSON Schema the way zod-to-json-schema does."""

    def __init__(self, schema: dict, optional: bool = False, shape: dict | None = None, kind: str = ""):
        self.schema = schema
        self.optional = optional
        self.shape = shape  # for objects: name -> Zod
        self.kind = kind

    def copy(self, **kw) -> "Zod":
        z = Zod(dict(self.schema), self.optional, self.shape, self.kind)
        for k, v in kw.items():
            setattr(z, k, v)
        return z

    def __repr__(self):
        return f"Zod({self.kind}, {self.schema}, opt={self.optional})"


def to_json(v, unknowns: list | None = None):
    """Convert an evaluated value to plain JSON, turning zod into schema."""
    if isinstance(v, Zod):
        return to_json(v.schema, unknowns)
    if isinstance(v, dict):
        return {str(k): to_json(x, unknowns) for k, x in v.items() if not isinstance(x, (Func, Method))}
    if isinstance(v, list):
        return [to_json(x, unknowns) for x in v]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if unknowns is not None:
        unknowns.append(getattr(v, "why", type(v).__name__))
    return None


def zobject(shape: dict, unknowns: list | None = None) -> Zod:
    props = {}
    req = []
    clean_shape = {}
    for k, v in shape.items():
        if isinstance(v, Zod):
            props[k] = v.schema
            clean_shape[k] = v
            if not v.optional:
                req.append(k)
        elif isinstance(v, (Func, Method)):
            continue
        else:
            if unknowns is not None:
                unknowns.append(f"shape:{k}")
            props[k] = {}
            clean_shape[k] = Zod({}, False, kind="any")
            req.append(k)
    s: dict = {"type": "object", "properties": props}
    if req:
        s["required"] = req
    s["additionalProperties"] = False
    return Zod(s, shape=clean_shape, kind="object")


def is_zod_shape(v) -> bool:
    return isinstance(v, dict) and len(v) > 0 and all(isinstance(x, Zod) for x in v.values())


def _primitive_type(z) -> str | None:
    if isinstance(z, Zod):
        s = z.schema
        if set(s) == {"type"} and isinstance(s["type"], str):
            return s["type"]
    return None


def zod_factory(name: str, args: list, unknowns: list) -> object:
    a0 = args[0] if args else None
    simple = {
        "string": "string", "number": "number", "boolean": "boolean", "bigint": "integer",
        "null": "null", "int": "integer", "float32": "number", "float64": "number", "int32": "integer",
    }
    if name in simple:
        return Zod({"type": simple[name]}, kind=name)
    if name in ("any", "unknown", "json"):
        return Zod({}, kind="any")
    if name in ("undefined", "void", "never"):
        return Zod({"not": {}}, kind="never")
    if name == "date":
        return Zod({"type": "string", "format": "date-time"}, kind="date")
    if name in ("email", "url", "uuid", "iso"):
        fmt = {"email": "email", "url": "uri", "uuid": "uuid"}.get(name, "date-time")
        return Zod({"type": "string", "format": fmt}, kind="string")
    if name in ("object", "strictObject", "looseObject"):
        if isinstance(a0, dict):
            z = zobject(a0, unknowns)
            if name == "looseObject":
                z.schema["additionalProperties"] = True
            return z
        unknowns.append("z.object(?)")
        return Zod({"type": "object"}, kind="object", shape={})
    if name == "array":
        items = a0.schema if isinstance(a0, Zod) else {}
        return Zod({"type": "array", "items": items}, kind="array")
    if name in ("enum", "nativeEnum"):
        vals = a0
        if isinstance(vals, dict):
            vals = [v for v in vals.values() if not isinstance(v, (int, float)) or isinstance(v, bool)] or list(vals.values())
        if isinstance(vals, list) and all(isinstance(x, (str, int, float)) for x in vals):
            t = "string" if all(isinstance(x, str) for x in vals) else ("number" if all(isinstance(x, (int, float)) for x in vals) else None)
            s = {"type": t, "enum": vals} if t else {"enum": vals}
            return Zod(s, kind="enum")
        unknowns.append("z.enum(?)")
        return Zod({"type": "string", "enum": []}, kind="enum")
    if name == "literal":
        if isinstance(a0, bool):
            return Zod({"type": "boolean", "const": a0}, kind="literal")
        if isinstance(a0, (int, float)):
            return Zod({"type": "number", "const": a0}, kind="literal")
        if isinstance(a0, str):
            return Zod({"type": "string", "const": a0}, kind="literal")
        return Zod({}, kind="literal")
    if name in ("union", "discriminatedUnion"):
        opts = args[-1] if args else None
        if isinstance(opts, list):
            return zunion([o for o in opts if isinstance(o, Zod)])
        return Zod({}, kind="union")
    if name == "intersection":
        return Zod({"allOf": [x.schema for x in args if isinstance(x, Zod)]}, kind="and")
    if name == "record":
        v = args[-1] if args else None
        return Zod({"type": "object", "additionalProperties": v.schema if isinstance(v, Zod) else {}}, kind="record")
    if name == "tuple":
        items = [x.schema for x in (a0 or []) if isinstance(x, Zod)] if isinstance(a0, list) else []
        return Zod({"type": "array", "minItems": len(items), "maxItems": len(items), "items": items}, kind="tuple")
    if name in ("optional", "nullable"):
        z = a0 if isinstance(a0, Zod) else Zod({})
        return zod_method(z, name, [], unknowns)
    if name in ("lazy", "custom", "instanceof", "function", "promise", "map", "set", "preprocess", "pipe"):
        if name == "preprocess" and len(args) > 1 and isinstance(args[1], Zod):
            return args[1]
        return Zod({}, kind="any")
    unknowns.append(f"z.{name}")
    return Zod({}, kind="any")


def zunion(opts: list[Zod]) -> Zod:
    types = [_primitive_type(o) for o in opts]
    if opts and all(types):
        uniq = []
        for t in types:
            if t not in uniq:
                uniq.append(t)
        return Zod({"type": uniq if len(uniq) > 1 else uniq[0]}, kind="union")
    return Zod({"anyOf": [o.schema for o in opts]}, kind="union")


STRING_FORMATS = {"email": "email", "url": "uri", "uuid": "uuid", "datetime": "date-time", "date": "date", "time": "time", "ip": "ipv4", "cuid": "cuid", "base64": "base64"}


def zod_method(z: Zod, name: str, args: list, unknowns: list) -> object:
    a0 = args[0] if args else None
    s = dict(z.schema)
    if name == "describe" or name == "meta":
        d = a0 if name == "describe" else (a0.get("description") if isinstance(a0, dict) else None)
        if isinstance(d, str):
            s["description"] = d
        elif d is not None:
            unknowns.append("describe(?)")
            s["description"] = ""
        return z.copy(schema=s)
    if name in ("optional", "nullish"):
        r = z.copy(optional=True)
        if name == "nullish":
            r = zod_method(r, "nullable", [], unknowns)
            r.optional = True
        return r
    if name == "nullable":
        t = s.get("type")
        if isinstance(t, str) and set(s) <= {"type", "description", "default"} :
            s["type"] = [t, "null"]
            return z.copy(schema=s)
        return z.copy(schema={"anyOf": [s, {"type": "null"}]})
    if name == "default" or name == "prefault":
        if isinstance(a0, (str, int, float, bool, list, dict)) or a0 is None:
            s["default"] = to_json(a0)
        return z.copy(schema=s, optional=True)
    if name in ("catch",):
        return z
    if name in ("min", "max", "length", "gte", "lte", "gt", "lt", "positive", "negative", "nonnegative", "nonpositive", "nonempty", "int", "step", "multipleOf", "finite", "safe"):
        t = s.get("type")
        num = a0 if isinstance(a0, (int, float)) and not isinstance(a0, bool) else None
        if t == "string":
            key = {"min": "minLength", "max": "maxLength"}.get(name)
            if key and num is not None:
                s[key] = num
            elif name == "length" and num is not None:
                s["minLength"] = num
                s["maxLength"] = num
            elif name == "nonempty":
                s["minLength"] = 1
        elif t == "array":
            key = {"min": "minItems", "max": "maxItems"}.get(name)
            if key and num is not None:
                s[key] = num
            elif name == "length" and num is not None:
                s["minItems"] = num
                s["maxItems"] = num
            elif name == "nonempty":
                s["minItems"] = 1
        elif t in ("number", "integer"):
            if name == "int":
                s["type"] = "integer"
            elif name in ("min", "gte") and num is not None:
                s["minimum"] = num
            elif name in ("max", "lte") and num is not None:
                s["maximum"] = num
            elif name == "gt" and num is not None:
                s["exclusiveMinimum"] = num
            elif name == "lt" and num is not None:
                s["exclusiveMaximum"] = num
            elif name == "positive":
                s["exclusiveMinimum"] = 0
            elif name == "nonnegative":
                s["minimum"] = 0
            elif name == "negative":
                s["exclusiveMaximum"] = 0
            elif name == "nonpositive":
                s["maximum"] = 0
            elif name in ("multipleOf", "step") and num is not None:
                s["multipleOf"] = num
        return z.copy(schema=s)
    if name in STRING_FORMATS:
        s["format"] = STRING_FORMATS[name]
        return z.copy(schema=s)
    if name == "regex":
        if isinstance(a0, str):
            s["pattern"] = a0
        return z.copy(schema=s)
    if name in ("startsWith", "endsWith", "includes"):
        if isinstance(a0, str):
            s["pattern"] = ("^" + re.escape(a0)) if name == "startsWith" else (re.escape(a0) + "$" if name == "endsWith" else re.escape(a0))
        return z.copy(schema=s)
    if name in ("trim", "toLowerCase", "toUpperCase", "refine", "superRefine", "transform", "brand", "readonly", "pipe", "check", "overwrite", "openapi"):
        return z
    if name == "array":
        return Zod({"type": "array", "items": s}, kind="array")
    if name == "or":
        if isinstance(a0, Zod):
            return zunion([z, a0])
        return z
    if name == "and":
        if isinstance(a0, Zod):
            return Zod({"allOf": [s, a0.schema]}, kind="and")
        return z
    if z.kind == "object":
        shape = dict(z.shape or {})
        if name in ("extend", "merge", "safeExtend"):
            add = a0.shape if isinstance(a0, Zod) else a0
            if isinstance(add, dict):
                shape.update(add)
            else:
                unknowns.append("extend(?)")
            return _reshape(z, shape, unknowns)
        if name in ("pick", "omit"):
            if isinstance(a0, dict):
                keys = {k for k, v in a0.items() if v}
                shape = {k: v for k, v in shape.items() if (k in keys) == (name == "pick")}
            return _reshape(z, shape, unknowns)
        if name in ("partial", "deepPartial"):
            keys = set(a0) if isinstance(a0, dict) else None
            shape = {k: (v.copy(optional=True) if keys is None or k in keys else v) for k, v in shape.items()}
            return _reshape(z, shape, unknowns)
        if name == "required":
            shape = {k: v.copy(optional=False) for k, v in shape.items()}
            return _reshape(z, shape, unknowns)
        if name in ("passthrough", "loose"):
            s["additionalProperties"] = True
            return z.copy(schema=s)
        if name == "strict" or name == "strip":
            return z
        if name == "catchall":
            s["additionalProperties"] = a0.schema if isinstance(a0, Zod) else {}
            return z.copy(schema=s)
        if name == "keyof":
            return Zod({"type": "string", "enum": list(shape)}, kind="enum")
    if name == "unwrap":
        return z.copy(optional=False)
    if name in ("parse", "safeParse", "parseAsync", "safeParseAsync"):
        return Unknown("parse")
    return z


def _reshape(z: Zod, shape: dict, unknowns: list) -> Zod:
    r = zobject(shape, unknowns)
    for k in ("description", "default"):
        if k in z.schema:
            r.schema[k] = z.schema[k]
    if z.schema.get("additionalProperties") is True:
        r.schema["additionalProperties"] = True
    r.optional = z.optional
    return r


# --------------------------------------------------------------------------
# evaluator


class FileCtx:
    def __init__(self, path: str, src: str, lang: str = "js"):
        self.path = path
        self.lang = lang
        self.toks = tokenize(src, lang)
        self.bm = bracket_map(self.toks)
        self.decls: dict[str, list[tuple[int, int, str]]] = {}  # name -> [(depth, idx, kind)]
        self._index_decls()

    def _index_decls(self):
        toks = self.toks
        depth = 0
        n = len(toks)
        i = 0
        js = self.lang == "js"
        while i < n:
            t = toks[i]
            if t.kind == "punct":
                if t.val in ("{", "(", "["):
                    depth += 1
                elif t.val in ("}", ")", "]"):
                    depth -= 1
            elif t.kind == "id":
                if js and t.val in ("const", "let", "var") and toks[i + 1].kind == "id":
                    name = toks[i + 1].val
                    j = i + 2
                    if toks[j].val == ":":
                        j = self.skip_type(j + 1, stop={"="})
                    if toks[j].val == "=":
                        self.decls.setdefault(name, []).append((depth, j + 1, "expr"))
                elif js and t.val == "function" and toks[i + 1].kind == "id" and toks[i + 2].val in ("(", "<"):
                    self.decls.setdefault(toks[i + 1].val, []).append((depth, i, "func"))
                elif js and t.val == "enum" and toks[i + 1].kind == "id" and toks[i + 2].val == "{":
                    self.decls.setdefault(toks[i + 1].val, []).append((depth, i + 2, "enum"))
                elif not js and t.val in ("const", "var") and depth <= 1:
                    j = i + 1
                    if toks[j].val == "(":
                        end = self.bm.get(j, j)
                        k = j + 1
                        while k < end:
                            if toks[k].kind == "id" and toks[k - 1].val in ("(", ";") or (toks[k].kind == "id" and toks[k].line != toks[k - 1].line):
                                # NAME [type] = expr
                                name = toks[k].val
                                m = k + 1
                                while m < end and toks[m].val not in ("=",) and toks[m].line == toks[k].line:
                                    m += 1
                                if m < end and toks[m].val == "=":
                                    self.decls.setdefault(name, []).append((0, m + 1, "expr"))
                                    k = m + 1
                                    continue
                            k += 1
                    elif toks[j].kind == "id":
                        name = toks[j].val
                        m = j + 1
                        while toks[m].val != "=" and toks[m].line == toks[j].line and toks[m].kind != "eof":
                            m += 1
                        if toks[m].val == "=":
                            self.decls.setdefault(name, []).append((0, m + 1, "expr"))
                elif not js and t.val == "func" and depth == 0 and toks[i + 1].kind == "id" and toks[i + 2].val in ("(", "["):
                    self.decls.setdefault(toks[i + 1].val, []).append((0, i, "func"))
            if not js and t.kind == "punct" and t.val == ":=" and toks[i - 1].kind == "id":
                self.decls.setdefault(toks[i - 1].val, []).append((depth, i + 1, "expr"))
            i += 1

    def skip_type(self, j: int, stop: set) -> int:
        """Skip a TS type annotation starting at j; stop at a token in ``stop``
        at angle/bracket depth 0."""
        toks = self.toks
        angle = 0
        while toks[j].kind != "eof":
            v = toks[j].val if toks[j].kind == "punct" else None
            if v in ("(", "[", "{") and j in self.bm:
                j = self.bm[j] + 1
                continue
            if v == "<":
                angle += 1
            elif v == ">":
                angle -= 1
            elif v == ">>":
                angle -= 2
            elif angle <= 0 and v in stop:
                return j
            elif angle <= 0 and v in (",", ")", "]", "}", ";") and v not in stop:
                return j
            j += 1
        return j


class BudgetExceeded(Exception):
    """Too much evaluation work for one file; the file is skipped."""


class Project:
    """All files of one package, for cross-file constant lookup."""

    def __init__(self, files: list[FileCtx]):
        self.files = files
        self.budget = [0, 10**9]  # [used, limit] of parse_expr calls
        self.global_decls: dict[str, list[tuple[FileCtx, int, int, str]]] = {}
        for f in files:
            for name, lst in f.decls.items():
                for depth, idx, kind in lst:
                    self.global_decls.setdefault(name, []).append((f, depth, idx, kind))


MAX_DEPTH = 40


class Evaluator:
    def __init__(self, project: Project, ctx: FileCtx):
        self.project = project
        self.ctx = ctx
        self.toks = ctx.toks
        self.bm = ctx.bm
        self.unknowns: list[str] = []
        self.resolving: set = set()
        self.depth = 0
        self.scope: dict = {}
        if getattr(project, "_cache", None) is None:
            project._cache = {}
        self.cache: dict = project._cache

    # -- helpers
    def peek(self, i, v=None):
        t = self.toks[min(i, len(self.toks) - 1)]
        if v is None:
            return t
        return t.kind == "punct" and t.val == v

    def is_id(self, i, v=None):
        t = self.toks[min(i, len(self.toks) - 1)]
        return t.kind == "id" and (v is None or t.val == v)

    def sub(self, ctx: FileCtx) -> "Evaluator":
        e = Evaluator(self.project, ctx)
        e.unknowns = self.unknowns
        e.resolving = self.resolving
        e.depth = self.depth
        return e

    # -- identifiers
    def resolve(self, name: str, at: int):
        if name in ("undefined",):
            return None
        if name == "null" or name == "nil":
            return None
        if name in ("true", "false"):
            return name == "true"
        if self.ctx.lang == "js" and name in ("z", "zod"):
            return Namespace("z")
        if self.ctx.lang == "go" and name in ("t", "tr", "T", "translate", "translator"):
            return Namespace(name)  # translation helpers are usually function parameters
        if name in self.scope:
            return self.scope[name]
        if self.ctx.lang == "js" and at < len(self.toks) and self._is_param(name, at):
            return Unknown(f"param:{name}")
        cands = self.ctx.decls.get(name)
        target = None
        if cands:
            top = [c for c in cands if c[0] == 0]
            if top:
                target = (self.ctx, top[0][1], top[0][2])
            else:
                before = [c for c in cands if c[1] < at]
                c = before[-1] if before else cands[0]
                target = (self.ctx, c[1], c[2])
        else:
            g = self.project.global_decls.get(name)
            if g:
                top = [x for x in g if x[1] == 0] or g
                f, _, idx, kind = top[0]
                target = (f, idx, kind)
        if target is None:
            if self.ctx.lang == "go":
                return Namespace(name)
            if name in ("Object", "JSON", "String", "Array", "Math", "Number", "Boolean", "process", "console", "Symbol", "Promise", "Date", "Buffer"):
                return Namespace(name)
            return Unknown(f"id:{name}")
        key = (target[0].path, target[1])
        if key in self.cache:
            return self.cache[key]
        if key in self.resolving or self.depth > MAX_DEPTH:
            return Unknown(f"cycle:{name}")
        self.resolving.add(key)
        self.depth += 1
        try:
            ev = self.sub(target[0])
            if target[2] == "enum":
                val = ev.parse_enum(target[1])
            elif target[2] == "func":
                val, _ = ev._expr(target[1])
            else:
                val, _ = ev.parse_expr(target[1])
        except RecursionError:
            val = Unknown("recursion")
        finally:
            self.depth -= 1
            self.resolving.discard(key)
        self.cache[key] = val
        return val

    def _is_param(self, name: str, at: int) -> bool:
        """Is ``name`` a parameter of a function that encloses token ``at``?"""
        toks, bm = self.toks, self.bm
        j = at
        for _ in range(40):
            o = enclosing_open(toks, bm, j, "{")
            if o is None:
                return False
            k = o - 1
            if toks[k].kind == "punct" and toks[k].val == "=>":
                k -= 1
                if toks[k].kind == "id":
                    if toks[k].val == name:
                        return True
                    j = o
                    continue
            # skip a return type annotation: ... ) : Type {
            m = k
            while m > 0 and m > k - 40 and not (toks[m].kind == "punct" and toks[m].val == ")"):
                if toks[m].kind == "punct" and toks[m].val in (";", "{", "}", "="):
                    break
                m -= 1
            is_body = m == k or (toks[m + 1].kind == "punct" and toks[m + 1].val == ":")
            if is_body and toks[m].kind == "punct" and toks[m].val == ")" and m in bm:
                po = bm[m]
                if any(t.kind == "id" and t.val == name for t in toks[po + 1: m]):
                    # ensure it is a function, not `if (...) {` / `for (...) {`
                    prev = toks[po - 1]
                    if not (prev.kind == "id" and prev.val in ("if", "for", "while", "switch", "catch", "with")):
                        return True
            j = o
        return False

    def parse_enum(self, i: int):
        end = self.bm.get(i)
        if end is None:
            return Unknown("enum")
        out = {}
        j = i + 1
        counter = 0
        while j < end:
            t = self.toks[j]
            if t.kind in ("id", "str"):
                key = t.val
                if self.peek(j + 1, "="):
                    v, j = self.parse_expr(j + 2)
                    if isinstance(v, (int, float)):
                        counter = int(v) + 1
                else:
                    v = counter
                    counter += 1
                    j += 1
                out[key] = v
                if self.peek(j, ","):
                    j += 1
            else:
                j += 1
        return out

    # -- expressions
    def parse_args(self, i: int) -> tuple[list, int]:
        """i points at '('. Returns (args, index after ')')."""
        end = self.bm.get(i)
        if end is None:
            return [], i + 1
        args = []
        j = i + 1
        while j < end:
            if self.peek(j, "..."):
                v, j = self.parse_expr(j + 1)
                if isinstance(v, list):
                    args.extend(v)
                else:
                    args.append(Unknown("spread"))
            else:
                v, j = self.parse_expr(j)
                args.append(v)
            if self.peek(j, ","):
                j += 1
            elif j < end:
                # could not parse the rest of this argument; skip to next comma at depth 0
                j = self._skip_to(j, end, {","})
                if self.peek(j, ","):
                    j += 1
        return args, end + 1

    def _skip_to(self, j: int, end: int, stops: set) -> int:
        while j < end:
            t = self.toks[j]
            if t.kind == "punct":
                if t.val in ("(", "[", "{") and j in self.bm:
                    j = self.bm[j] + 1
                    continue
                if t.val in stops:
                    return j
            j += 1
        return end

    def parse_expr(self, i: int) -> tuple[object, int]:
        if self.depth > MAX_DEPTH:
            return Unknown("depth"), i + 1
        b = self.project.budget
        b[0] += 1
        if b[0] > b[1]:
            raise BudgetExceeded()
        self.depth += 1
        try:
            return self._expr(i)
        finally:
            self.depth -= 1

    def _expr(self, i: int):
        toks = self.toks
        t = toks[i]
        # arrow functions and function expressions
        if t.kind == "id" and t.val == "async" and (self.peek(i + 1, "(") or (toks[i + 1].kind == "id" and self.peek(i + 2, "=>")) or self.is_id(i + 1, "function")):
            i += 1
            t = toks[i]
        if t.kind == "id" and t.val == "function":
            j = i + 1
            params: list = []
            while toks[j].kind != "eof" and not self.peek(j, "{"):
                if self.peek(j, "(") and j in self.bm:
                    params = self._param_names(j)
                    j = self.bm[j]
                j += 1
            return self._func(i, params, j), self.bm.get(j, j) + 1
        if self.ctx.lang == "go" and t.kind == "id" and t.val == "func":
            j = i + 1
            params: list = []
            first = True
            while toks[j].kind != "eof" and not self.peek(j, "{"):
                if self.peek(j, "(") and j in self.bm:
                    if first:
                        params = self._param_names(j)
                        first = False
                    j = self.bm[j]
                elif self.peek(j, "[") and j in self.bm:
                    j = self.bm[j]
                j += 1
            return self._func(i, params, j), self.bm.get(j, j) + 1
        if t.kind == "punct" and t.val == "(" and i in self.bm:
            close = self.bm[i]
            k = close + 1
            if self.peek(k, ":"):  # return type annotation
                k = self.ctx.skip_type(k + 1, stop={"=>"})
            if self.peek(k, "=>"):
                return self._arrow_body(i, k + 1)
        if t.kind == "id" and self.peek(i + 1, "=>"):
            return self._arrow_body(i, i + 2)
        if t.kind == "punct" and t.val == "<" and self.ctx.lang == "js":
            # generic arrow <T>(...) => ...
            j = i
            while toks[j].kind != "eof" and not self.peek(j, "("):
                j += 1
            if j in self.bm and self.peek(self.bm[j] + 1, "=>"):
                return self._arrow_body(j, self.bm[j] + 2)
        v, j = self._ternary(i)
        return v, j

    STMT_WORDS = {"const", "let", "var", "export", "function", "return", "if", "for", "while", "import", "class", "async", "await", "type", "interface"}

    def _skip_expr(self, j: int) -> int:
        """Index just past the expression starting at j, found by scanning
        tokens (no evaluation)."""
        toks = self.toks
        start_line = toks[j].line
        first = True
        while toks[j].kind != "eof":
            t = toks[j]
            if t.kind == "punct":
                if t.val in ("(", "[", "{") and j in self.bm:
                    j = self.bm[j] + 1
                    first = False
                    continue
                if t.val in (",", ")", "]", "}", ";"):
                    return j
            elif t.kind == "id" and not first and t.line > start_line and t.val in self.STMT_WORDS:
                return j
            first = False
            j += 1
        return j

    def _param_names(self, open_idx: int) -> list:
        """Names of simple parameters in a parameter list at '('."""
        end = self.bm.get(open_idx, open_idx)
        names = []
        j = open_idx + 1
        expect = True
        depth = 0
        while j < end:
            t = self.toks[j]
            if t.kind == "punct" and t.val in ("(", "[", "{", "<"):
                if expect:
                    names.append(None)  # destructuring: not supported
                    expect = False
                depth += 1
            elif t.kind == "punct" and t.val in (")", "]", "}", ">"):
                depth -= 1
            elif t.kind == "punct" and t.val == "," and depth == 0:
                expect = True
            elif expect and t.kind == "id" and t.val not in ("public", "private", "protected", "readonly"):
                names.append(t.val)
                expect = False
            j += 1
        return names

    def _func(self, start: int, params: list, block: int) -> Func:
        body = None
        if self.peek(block, "{") and self.is_id(block + 1, "return"):
            body = block + 2
        return Func(start, params, body, self.ctx)

    def _arrow_body(self, start: int, j: int):
        if self.peek(start, "("):
            params = self._param_names(start)
        elif self.toks[start].kind == "id":
            params = [self.toks[start].val]
        else:
            params = []
        if self.peek(j, "{") and j in self.bm:
            return self._func(start, params, j), self.bm[j] + 1
        # expression body: skip over it; it is evaluated only when called
        k = self._skip_expr(j)
        body = j + 1 if self.peek(j, "(") and j in self.bm and self.peek(j + 1, "{") else j
        return Func(start, params, body, self.ctx), k

    def _ternary(self, i: int):
        cond, j = self._binary(i, 0)
        if self.peek(j, "?"):
            a, j = self.parse_expr(j + 1)
            if self.peek(j, ":"):
                b, j = self.parse_expr(j + 1)
            else:
                b = Unknown("ternary")
            if isinstance(cond, bool):
                return (a if cond else b), j
            # unknown condition: prefer the string branch / first branch
            self.unknowns.append("ternary")
            return a, j
        return cond, j

    BIN_PREC = {
        "??": 1, "||": 1, "&&": 2, "|": 3, "^": 4, "&": 5,
        "==": 6, "!=": 6, "===": 6, "!==": 6,
        "<": 7, ">": 7, "<=": 7, ">=": 7, "instanceof": 7, "in": 7,
        "<<": 8, ">>": 8, ">>>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10, "**": 11,
    }

    def _binop(self, j: int):
        t = self.toks[j]
        if t.kind == "punct" and t.val in self.BIN_PREC:
            return t.val
        if t.kind == "id" and t.val in ("instanceof", "in") and self.ctx.lang == "js":
            return t.val
        return None

    def _binary(self, i: int, minp: int):
        left, j = self._unary(i)
        while True:
            op = self._binop(j)
            if op is None:
                break
            p = self.BIN_PREC[op]
            if p < minp:
                break
            right, j = self._binary(j + 1, p + 1)
            left = self._apply_bin(op, left, right)
        return left, j

    def _apply_bin(self, op, a, b):
        if op == "+":
            if isinstance(a, str) or isinstance(b, str):
                return _s(a) + _s(b)
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                return a + b
            return Unknown("+")
        if op in ("||", "??"):
            if isinstance(a, Unknown) or a is None or (op == "||" and not a):
                return b
            return a
        if op == "&&":
            return b if a and not isinstance(a, Unknown) else a
        if op in ("===", "=="):
            if not isinstance(a, Unknown) and not isinstance(b, Unknown):
                return a == b
        if op in ("!==", "!="):
            if not isinstance(a, Unknown) and not isinstance(b, Unknown):
                return a != b
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
            try:
                return {"-": a - b, "*": a * b, "/": a / b if b else 0, "%": a % b if b else 0}.get(op, Unknown(op))
            except Exception:
                return Unknown(op)
        return Unknown(op)

    def _unary(self, i: int):
        t = self.toks[i]
        if t.kind == "punct" and t.val in ("!", "-", "+", "~", "&", "*", "<-"):
            v, j = self._unary(i + 1)
            if t.val == "-" and isinstance(v, (int, float)):
                return -v, j
            if t.val == "!" and isinstance(v, bool):
                return (not v), j
            if t.val in ("&", "*", "+"):  # Go address-of / deref, unary plus
                return v, j
            return Unknown("unary"), j
        if t.kind == "id" and t.val in ("typeof", "void", "delete") and self.ctx.lang == "js":
            _, j = self._unary(i + 1)
            return Unknown(t.val), j
        if t.kind == "id" and t.val in ("await",) and self.ctx.lang == "js":
            return self._unary(i + 1)
        if t.kind == "id" and t.val == "new" and self.ctx.lang == "js":
            v, j = self._postfix(i + 1, allow_call=True)
            return Unknown("new"), j
        return self._postfix(i)

    def _postfix(self, i: int, allow_call: bool = True):
        v, j = self._primary(i)
        toks = self.toks
        while True:
            t = toks[j]
            if t.kind == "punct" and t.val in (".", "?.") and toks[j + 1].kind == "id":
                name = toks[j + 1].val
                v = self.member(v, name)
                j += 2
                # Go generic instantiation pkg.Func[T]
                continue
            if t.kind == "punct" and t.val == "?." and self.peek(j + 1, "["):
                j += 1
                continue
            if t.kind == "punct" and t.val == "[" and j in self.bm:
                if self.ctx.lang == "go" and isinstance(v, (Namespace, Method)):
                    j = self.bm[j] + 1  # generic type args
                    continue
                k, _ = self.parse_expr(j + 1)
                v = self.index(v, k)
                j = self.bm[j] + 1
                continue
            if t.kind == "punct" and t.val == "(" and allow_call and j in self.bm:
                args, j = self.parse_args(j)
                v = self.call(v, args)
                continue
            if t.kind == "punct" and t.val == "<" and self.ctx.lang == "js" and isinstance(v, (Namespace, Method, Func)):
                # possible generic call f<T>(...)
                k = self.ctx.skip_type(j + 1, stop={">"})
                if self.peek(k, ">") and self.peek(k + 1, "("):
                    j = k + 1
                    continue
                break
            if t.kind == "tpl":
                # tagged template: dedent`...`, String.raw`...`
                s = self.template(t.val)
                if isinstance(s, str):
                    s = _dedent(s) if _tag_name(v) in ("dedent", "outdent", "stripIndent", "stripIndents", "trimIndent") else s
                v = s
                j += 1
                continue
            if t.kind == "punct" and t.val == "!" and self.ctx.lang == "js" and not self.peek(j + 1, "="):
                j += 1
                continue
            if t.kind == "id" and t.val in ("as", "satisfies") and self.ctx.lang == "js":
                if self.is_id(j + 1, "const"):
                    j += 2
                    continue
                j = self.ctx.skip_type(j + 1, stop=set())
                continue
            if self.ctx.lang == "go" and t.kind == "punct" and t.val == "{" and j in self.bm and isinstance(v, (Namespace, Unknown)) and _looks_type(toks, i, j):
                v, j = self.parse_composite(j)
                continue
            break
        return v, j

    def _primary(self, i: int):
        t = self.toks[i]
        if t.kind == "str":
            return t.val, i + 1
        if t.kind == "num":
            return t.val, i + 1
        if t.kind == "tpl":
            return self.template(t.val), i + 1
        if t.kind == "regex":
            return t.val, i + 1
        if t.kind == "punct":
            if t.val == "(" and i in self.bm:
                end = self.bm[i]
                v, j = self.parse_expr(i + 1)
                # comma expression: last value
                while j < end and self.peek(j, ","):
                    v, j = self.parse_expr(j + 1)
                return v, end + 1
            if t.val == "[" and i in self.bm:
                if self.ctx.lang == "go":
                    # []T{...} / [N]T{...}
                    j = self.bm[i] + 1
                    while self.toks[j].kind != "eof" and not self.peek(j, "{") and not self.peek(j, "(") and not self.peek(j, ","):
                        if self.peek(j, "[") and j in self.bm:
                            j = self.bm[j]
                        j += 1
                    if self.peek(j, "{"):
                        return self.parse_composite(j, as_list=True)
                    return Unknown("gotype"), j
                return self.parse_array(i)
            if t.val == "{" and i in self.bm:
                if self.ctx.lang == "go":
                    return self.parse_composite(i)
                return self.parse_object(i)
            if t.val == "..." :
                return self._unary(i + 1)
            return Unknown(f"punct:{t.val}"), i + 1
        if t.kind == "id":
            name = t.val
            if self.ctx.lang == "go" and name == "map" and self.peek(i + 1, "["):
                j = self.bm.get(i + 1, i + 1) + 1
                # value type
                while self.toks[j].kind != "eof" and not self.peek(j, "{"):
                    if self.peek(j, "[") and j in self.bm:
                        j = self.bm[j]
                    j += 1
                return self.parse_composite(j)
            if self.ctx.lang == "go" and name == "struct" and self.peek(i + 1, "{"):
                return Unknown("struct"), self.bm.get(i + 1, i + 1) + 1
            if name == "class" and self.ctx.lang == "js":
                j = i + 1
                while self.toks[j].kind != "eof" and not self.peek(j, "{"):
                    j += 1
                return Unknown("class"), self.bm.get(j, j) + 1
            return self.resolve(name, i), i + 1
        return Unknown("eof"), i + 1

    def template(self, parts: list):
        out = []
        for p in parts:
            if isinstance(p, str):
                out.append(p)
            else:
                v = self.eval_snippet(p[1])
                if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                    out.append(str(v))
                elif isinstance(v, list) and all(isinstance(x, str) for x in v):
                    out.append(",".join(v))
                else:
                    self.unknowns.append("tpl")
                    out.append("${" + p[1].strip() + "}")
        return "".join(out)

    def eval_snippet(self, src: str):
        ctx = FileCtx(self.ctx.path + "#tpl", src, self.ctx.lang)
        # share the parent file's declarations for lookup
        ctx.decls = {}
        ev = Evaluator(self.project, ctx)
        ev.unknowns = self.unknowns
        ev.resolving = self.resolving
        ev.depth = self.depth
        ev._parent = self
        orig = ev.resolve

        def resolve(name, at, _orig=orig, _self=self):
            return _self.resolve(name, 10**9)

        ev.scope = {}

        ev.resolve = resolve
        v, _ = ev.parse_expr(0)
        return v

    def parse_array(self, i: int):
        end = self.bm[i]
        out = []
        j = i + 1
        while j < end:
            if self.peek(j, ","):
                j += 1
                continue
            if self.peek(j, "..."):
                v, j = self.parse_expr(j + 1)
                if isinstance(v, list):
                    out.extend(v)
                elif isinstance(v, dict):
                    out.extend(v.values())
                else:
                    out.append(Unknown("spread"))
            else:
                v, j = self.parse_expr(j)
                out.append(v)
            if not self.peek(j, ",") and j < end:
                j = self._skip_to(j, end, {","})
        return out, end + 1

    def parse_object(self, i: int):
        end = self.bm[i]
        out: dict = {}
        j = i + 1
        toks = self.toks
        while j < end:
            t = toks[j]
            if t.kind == "punct" and t.val == ",":
                j += 1
                continue
            if t.kind == "punct" and t.val == "...":
                v, j = self.parse_expr(j + 1)
                if isinstance(v, dict):
                    out.update(v)
                elif isinstance(v, Zod) and v.shape is not None:
                    out.update(v.shape)
                else:
                    self.unknowns.append("spread")
                continue
            # modifiers for methods
            while t.kind == "id" and t.val in ("async", "get", "set", "static") and toks[j + 1].kind in ("id", "str") and not self.peek(j + 1, ":") and toks[j + 1].val not in (",",):
                if self.peek(j + 1, "(") or self.peek(j + 1, ":") or self.peek(j + 1, ","):
                    break
                j += 1
                t = toks[j]
            if t.kind == "punct" and t.val == "*":
                j += 1
                t = toks[j]
            key = None
            if t.kind in ("id", "str"):
                key = t.val
                j += 1
            elif t.kind == "num":
                key = str(t.val)
                j += 1
            elif t.kind == "tpl":
                key = self.template(t.val)
                j += 1
            elif t.kind == "punct" and t.val == "[" and j in self.bm:
                k, _ = self.parse_expr(j + 1)
                key = k if isinstance(k, str) else None
                j = self.bm[j] + 1
            else:
                j = self._skip_to(j + 1, end, {","})
                continue
            if self.peek(j, "?") :
                j += 1
            if self.peek(j, ":"):
                v, j = self.parse_expr(j + 1)
                if key is not None:
                    out[key] = v
            elif self.peek(j, "(") or self.peek(j, "<"):
                # method shorthand
                k = j
                while toks[k].kind != "eof" and not self.peek(k, "{"):
                    if toks[k].kind == "punct" and toks[k].val in ("(", "[") and k in self.bm:
                        k = self.bm[k]
                    k += 1
                if key is not None:
                    out[key] = Func(j)
                j = self.bm.get(k, k) + 1
            elif self.peek(j, ",") or j >= end or self.peek(j, "="):
                if self.peek(j, "="):  # destructuring default, skip
                    j = self._skip_to(j, end, {","})
                if isinstance(key, str) and t.kind == "id":
                    out[key] = self.resolve(key, j)
            else:
                j = self._skip_to(j, end, {","})
            if not self.peek(j, ",") and j < end:
                j = self._skip_to(j, end, {","})
        return out, end + 1

    def parse_composite(self, i: int, as_list: bool = False):
        """Go composite literal body at '{'. Keyed -> dict, else list."""
        end = self.bm[i]
        j = i + 1
        keyed: dict = {}
        items: list = []
        while j < end:
            if self.peek(j, ","):
                j += 1
                continue
            if self.toks[j].kind == "id" and self.peek(j + 1, ":"):
                v, k = self.toks[j].val, j + 1
            else:
                v, k = self.parse_expr(j)
            if self.peek(k, ":"):
                key = v if isinstance(v, str) else None
                val, k = self.parse_expr(k + 1)
                if key is not None:
                    keyed[key] = val
            else:
                items.append(v)
            j = k
            if not self.peek(j, ",") and j < end:
                j = self._skip_to(j, end, {","})
        if keyed and not as_list:
            return keyed, end + 1
        if keyed:
            return keyed, end + 1
        return items, end + 1

    # -- member / call semantics
    def member(self, v, name: str):
        if isinstance(v, Namespace):
            return Namespace(v.name, v.path + (name,))
        if isinstance(v, dict):
            if name in v:
                return v[name]
            if name in ("shape",):
                return v
            return Method(v, name)
        if isinstance(v, Zod):
            if name == "shape" and v.shape is not None:
                return dict(v.shape)
            if name == "description":
                return v.schema.get("description", Unknown("desc"))
            return Method(v, name)
        if isinstance(v, (str, list)):
            if name == "length":
                return len(v)
            return Method(v, name)
        if isinstance(v, Unknown) and v.why.startswith("id:"):
            return Unknown(f"{v.why}.{name}")
        return Unknown(f".{name}")

    def index(self, v, k):
        if isinstance(v, dict) and isinstance(k, str):
            return v.get(k, Unknown(f"[{k}]"))
        if isinstance(v, list) and isinstance(k, int) and 0 <= k < len(v):
            return v[k]
        return Unknown("index")

    def call(self, f, args: list):
        if isinstance(f, Namespace):
            return self.call_namespace(f, args)
        if isinstance(f, Method):
            o, n = f.obj, f.name
            if isinstance(o, Zod):
                return zod_method(o, n, args, self.unknowns)
            if isinstance(o, str):
                a0 = args[0] if args else None
                if n in ("trim", "trimEnd", "trimStart"):
                    return o.strip() if n == "trim" else (o.rstrip() if n == "trimEnd" else o.lstrip())
                if n == "concat":
                    return o + "".join(_s(a) for a in args)
                if n in ("replace", "replaceAll") and len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], str):
                    return o.replace(args[0], args[1]) if n == "replaceAll" else o.replace(args[0], args[1], 1)
                if n in ("toLowerCase", "toUpperCase"):
                    return o.lower() if n == "toLowerCase" else o.upper()
                if n == "split" and isinstance(a0, str):
                    return o.split(a0)
                if n == "padEnd" or n == "padStart":
                    return o
                return Unknown(f"str.{n}")
            if isinstance(o, list):
                if n == "join":
                    sep = args[0] if args and isinstance(args[0], str) else ","
                    if all(isinstance(x, (str, int, float)) for x in o):
                        return sep.join(str(x) for x in o)
                    self.unknowns.append("join")
                    return sep.join(x if isinstance(x, str) else "" for x in o)
                if n == "concat":
                    out = list(o)
                    for a in args:
                        out.extend(a if isinstance(a, list) else [a])
                    return out
                if n == "filter" or n == "map" or n == "flatMap":
                    return Unknown(f"list.{n}")
                return Unknown(f"list.{n}")
            if isinstance(o, dict):
                return Unknown(f"obj.{n}")
            return Unknown(f"m.{n}")
        if isinstance(f, Func) and f.body is not None and f.ctx is not None and self.depth < MAX_DEPTH - 5:
            ev = self.sub(f.ctx)
            ev.scope = {p: (args[i] if i < len(args) else None) for i, p in enumerate(f.params) if p}
            saved = len(self.unknowns)
            try:
                v, _ = ev.parse_expr(f.body)
            except RecursionError:
                v = Unknown("inline")
            if isinstance(v, (Func, Unknown)):
                del self.unknowns[saved:]
                return Unknown("call")
            return v
        if isinstance(f, Unknown) and f.why.startswith("id:"):
            parts = f.why[3:].split(".")
            return self.call_hook(Namespace(parts[0], tuple(parts[1:])), args)
        return Unknown("call")

    def call_namespace(self, f: Namespace, args: list):
        path = f.path
        a0 = args[0] if args else None
        if f.name == "z":
            if not path:
                return Unknown("z()")
            if path[0] == "coerce" and len(path) > 1:
                path = path[1:]
            if path[0] in ("string", "number") and len(path) == 1:
                return zod_factory(path[0], args, self.unknowns)
            if len(path) == 1:
                return zod_factory(path[0], args, self.unknowns)
            if path[-1] == "toJSONSchema" and isinstance(a0, Zod):
                return a0.schema
            return zod_factory(path[-1], args, self.unknowns)
        if f.name == "Object" and path:
            if path[0] == "values" and isinstance(a0, dict):
                return list(a0.values())
            if path[0] == "keys" and isinstance(a0, dict):
                return list(a0.keys())
            if path[0] in ("assign",):
                out = {}
                for a in args:
                    if isinstance(a, dict):
                        out.update(a)
                return out
            if path[0] == "freeze":
                return a0
            if path[0] == "fromEntries" and isinstance(a0, list):
                try:
                    return {k: v for k, v in a0}
                except (TypeError, ValueError):
                    return Unknown("fromEntries")
        if f.name == "JSON" and path == ("parse",) and isinstance(a0, str):
            import json

            try:
                return json.loads(a0)
            except ValueError:
                return Unknown("JSON.parse")
        if f.name == "String" and path == ("raw",):
            return a0
        if f.name == "String" and not path:
            return _s(a0) if not isinstance(a0, Unknown) else a0
        return self.call_hook(f, args)

    def call_hook(self, f: Namespace, args: list):
        """Calls to helpers we recognise by name."""
        last = f.path[-1] if f.path else f.name
        a0 = args[0] if args else None
        low = last.lower()
        if self.ctx.lang == "js":
            if isinstance(a0, Zod) and ("json" in low or "schema" in low):
                return a0.schema
            if low in ("dedent", "outdent", "stripindent", "trimindent") and isinstance(a0, str):
                return _dedent(a0)
            if is_zod_shape(a0) and ("json" in low or "schema" in low):
                return zobject(a0, self.unknowns).schema
            if low in ("definetool", "createtool", "tool", "maketool", "buildtool") and isinstance(a0, dict):
                return a0
        else:
            # Go: translation helpers t("KEY", "default") return the default
            if len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], str) and (low in ("t", "tr", "translate") or "translat" in low):
                return args[1]
            if last == "Sprintf" and isinstance(a0, str):
                rest = [x for x in args[1:]]
                out = a0
                for r in rest:
                    out = re.sub(r"%[-+# 0-9.]*[a-zA-Z]", (str(r) if isinstance(r, (str, int, float)) else "{?}").replace("\\", "\\\\"), out, count=1)
                if any(not isinstance(r, (str, int, float)) for r in rest):
                    self.unknowns.append("sprintf")
                return out
            if last in ("Join",) and f.name == "strings" and isinstance(a0, list) and len(args) > 1 and isinstance(args[1], str):
                return args[1].join(x if isinstance(x, str) else "" for x in a0)
            if last in ("TrimSpace",) and isinstance(a0, str):
                return a0.strip()
            if last in ("ToBoolPtr", "BoolPtr", "Ptr", "ptr", "Bool", "String", "Int") and len(args) == 1:
                return a0
            if last == "RawMessage" and isinstance(a0, str):
                import json

                try:
                    return json.loads(a0)
                except ValueError:
                    return Unknown("raw")
            return GoCall(f.name, f.path, args)
        return Unknown(f"call:{last}")


@dataclass
class GoCall:
    pkg: str
    path: tuple
    args: list

    @property
    def fn(self):
        return self.path[-1] if self.path else self.pkg

    def __bool__(self):
        return True


def _looks_type(toks, start, brace) -> bool:
    """In Go, is toks[start:brace] a type name before a composite literal?"""
    # Reject when previous construct is a control statement: `if x {`, `for ... {`
    k = start - 1
    while k >= 0 and toks[k].kind != "eof":
        t = toks[k]
        if t.kind == "id" and t.val in ("if", "for", "switch", "range", "select", "func", "return", "case", "go", "defer", "else"):
            return t.val == "return"
        if t.kind == "punct" and t.val in ("(", ",", "=", ":=", ":", "{", "[", "&", "}", ";"):
            return True
        if t.line != toks[start].line:
            return True
        k -= 1
    return True


def _s(v) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if v is None:
        return "null"
    return ""


def _tag_name(v) -> str:
    if isinstance(v, Namespace):
        return v.path[-1] if v.path else v.name
    if isinstance(v, Unknown) and v.why.startswith("id:"):
        return v.why[3:]
    return ""


def _dedent(s: str) -> str:
    import textwrap

    s = s.lstrip("\n")
    return textwrap.dedent(s).strip("\n") if s else s
