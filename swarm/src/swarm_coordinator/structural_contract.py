"""Definite argument-shape mismatches for already resolved repository-local calls."""

import ast
import re
from functools import lru_cache

from swarm_coordinator.import_graph import (
    GitImportGraph, _MovedTreeFiles, _TreeFiles, _WorktreeFiles, _js_file_structural_calls,
    _js_module_exports, _js_named_calls, _js_resolved_binding, _js_shadow_ranges,
    _python_import_target, _python_module_bindings, _python_named_calls, _python_resolved_call_nodes,
    _python_scope_writes, _python_tree, _ts_type_end, is_structural_js, is_typescript, js_targets, python_bindings,
)
from swarm_coordinator.js_contract import (
    JS_IDENTIFIER, _pairs, _segments, extract_js_contract_surfaces, format_js_contract_claim, js_local_symbol_count,
    js_structural_tokens, js_tokens,
)
from swarm_coordinator.py_contract import extract_py_contract_surfaces, format_py_contract_claim

_NAME = re.compile(JS_IDENTIFIER)
_LITERAL = r'''\d+(?:\.\d+)?|'[^'\\]*'|"[^"\\]*"'''
_PRIMITIVE = re.compile(rf"{_LITERAL}|true|false|null")
_ATOM = re.compile(rf"{JS_IDENTIFIER}|{_LITERAL}")
_JS_DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_JS_UNSIGNED_EXPONENT = re.compile(r"[eE][0-9]+")
_JS_EXPONENT_DIGITS = re.compile(r"[0-9]+")
_JS_COMPOUND_ASSIGN = frozenset(("+=", "-=", "*=", "/=", "%=", "**=", "&=", "|=", "^=",
                                 "<<=", ">>=", ">>>=", "&&=", "||=", "??="))
_JS_UPDATE = {"++", "--"}
_JS_CONTROL_HEAD = {"if", "for", "while", "with"}
_JS_PREFIX_HEAD = {"await", "case", "do", "else", "in", "instanceof", "of", "return", "throw",
                   "typeof", "void", "yield"}
_PROTOTYPE_KEYS = {
    "__proto__", "__defineGetter__", "__defineSetter__", "__lookupGetter__", "__lookupSetter__",
    "constructor", "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable", "toLocaleString", "toString", "valueOf",
}
_JS_FUNCTION_PROTO_KEYS = frozenset({
    "apply", "bind", "call", "constructor", "hasOwnProperty", "isPrototypeOf",
    "length", "name", "propertyIsEnumerable", "prototype", "toLocaleString", "toString", "valueOf",
})
_JS_CLASS_MODIFIERS = frozenset({"public", "private", "protected", "readonly", "override", "declare"})
_TS_PARAM_MODIFIERS = frozenset({"public", "private", "protected", "readonly"})


def _js_key(token):
    if token[:1] in ("'", '"') and token[-1:] == token[:1]:
        token = token[1:-1]
    if _NAME.fullmatch(token) and token not in _PROTOTYPE_KEYS:
        return token
    return None


def _js_literal_default(tokens):
    if len(tokens) == 1:
        token = tokens[0]
        if (_JS_DECIMAL.fullmatch(token) or token in {"true", "false", "null"} or
                token.startswith(("'", '"')) and _PRIMITIVE.fullmatch(token)
                and not re.search(r"[\r\n\u2028\u2029]", token)):
            return token
    if len(tokens) == 2 and tokens[0] == "-" and _JS_DECIMAL.fullmatch(tokens[1]):
        return "".join(tokens)
    return None


def _js_arithmetic_value(tokens):
    pairs = _pairs(tokens)

    def expression(start, end):
        i = start
        while i < end:
            while i < end and tokens[i] in {"+", "-"}:
                i += 1
            if i == end:
                return False
            if tokens[i] == "(" and i in pairs and pairs[i] < end:
                if not expression(i + 1, pairs[i]):
                    return False
                i = pairs[i] + 1
            elif _ATOM.fullmatch(tokens[i]):
                if _JS_DECIMAL.fullmatch(tokens[i]) and i + 1 < end:
                    if _JS_UNSIGNED_EXPONENT.fullmatch(tokens[i + 1]):
                        i += 1
                    elif (i + 3 < end and tokens[i + 1] in {"e", "E"} and tokens[i + 2] in {"+", "-"}
                          and _JS_EXPONENT_DIGITS.fullmatch(tokens[i + 3])):
                        i += 3
                i += 1
            else:
                return False
            if i == end:
                return True
            if tokens[i] not in {"+", "-", "*", "/", "%"}:
                return False
            if tokens[i:i + 2] == ["*", "*"]:
                i += 1
            i += 1
        return False

    return expression(0, len(tokens))


def _js_fields(tokens, *, pattern, landed_call=False, typescript=False, required=None, defaulted=None):
    pairs = _pairs(tokens)
    if not tokens or tokens[0] != "{" or pairs.get(0) != len(tokens) - 1:
        return None
    fields = set()
    for part in _segments(tokens, pairs, 1, len(tokens) - 1):
        if not part or (key := _js_key(part[0])) is None or key in fields:
            return None
        tail = part[1:]
        if tail[:1] == [":"]:
            if landed_call and len(tail) > 1 and (not typescript or _js_arithmetic_value(tail[1:])):
                fields.add(key)
                continue
            if required is not None and tail[1:2] in (["{"], ["["]):
                nested = tail[1:]
                if _pairs(nested).get(0) == len(nested) - 1:
                    # Unlike a plain binding, nested destructuring throws on undefined.
                    fields.add(key)
                    required.add(key)
                    continue
            atom = _NAME if pattern else _ATOM
            if not pattern and _js_literal_default(tail[1:]) is not None:
                fields.add(key)
                continue
            if len(tail) < 2 or not atom.fullmatch(tail[1]):
                return None
            tail = tail[2:]
        elif part[0] != key:
            return None
        if tail and not (pattern and tail[0] == "=" and (
            _js_literal_default(tail[1:]) is not None or len(tail) == 2 and _ATOM.fullmatch(tail[1])
        )):
            return None
        if tail and defaulted is not None:
            defaulted.add(key)
        fields.add(key)
    return fields


def _js_positional_check(tokens, pairs, declaration, *, typescript=False):
    kind = tokens[declaration]
    if kind == "function":
        params = declaration + 2
    else:
        value = declaration + 3
        params = value + (tokens[value:value + 1] == ["async"])
    if tokens[params:params + 1] != ["("] or params not in pairs:
        return False
    end = pairs[params]
    body = end + 1
    if typescript and tokens[body:body + 1] == [":"]:
        body = _ts_type_end(tokens, pairs, body + 1)
    if kind == "const":
        if tokens[body:body + 1] != ["=>"]:
            return False
        if typescript:
            return True
        body += 1
    return (tokens[body:body + 1] == ["{"] and body in pairs
            and "arguments" not in tokens[params + 1:pairs[body]]
            and "\\" not in tokens[params + 1:pairs[body]])


def _js_update_is_postfix(tokens, opens, line_breaks, operator):
    if not operator or operator in line_breaks:
        return False
    previous = tokens[operator - 1]
    if previous == ")":
        opening = opens.get(operator - 1, 0)
        return not opening or tokens[opening - 1] not in _JS_CONTROL_HEAD
    return previous == "]" or (previous not in _JS_PREFIX_HEAD and _ATOM.fullmatch(previous) is not None)


def _js_has_binding_write(tokens, pairs, line_breaks, symbol, declaration):
    shadows = _js_shadow_ranges(
        tokens, pairs, {symbol}, visible_declaration=declaration, line_breaks=line_breaks,
    ).get(symbol, ())
    opens = {close: opening for opening, close in pairs.items()}
    for index, token in enumerate(tokens):
        previous = tokens[index - 1] if index else ""
        if token != symbol or previous in (".", "#"):
            continue
        if any(start <= index < end for start, end in shadows):
            continue
        tail = tokens[index + 1:index + 5]
        if previous in _JS_UPDATE and not _js_update_is_postfix(tokens, opens, line_breaks, index - 1):
            return True
        if tail and tail[0] in _JS_UPDATE and index + 1 not in line_breaks:
            return True
        if tail[:1] == ["="] and tail[1:2] != ["="]:
            return True
        if any("".join(tail[:length]) in _JS_COMPOUND_ASSIGN for length in range(2, 5)):
            return True
    return False


def _ts_type_fields(tokens):
    pairs = _pairs(tokens)
    if not tokens or tokens[0] != "{" or pairs.get(0) != len(tokens) - 1:
        return None
    fields, required = set(), set()
    i, end = 1, len(tokens) - 1
    while i < end:
        if tokens[i] == "readonly" and tokens[i + 1] not in {":", "?"}:
            i += 1
        key = _js_key(tokens[i])
        optional = tokens[i + 1:i + 2] == ["?"]
        colon = i + 1 + optional
        if key is None or key in fields or tokens[colon:colon + 1] != [":"]:
            return None
        start = colon + 1
        i = start
        while i < end and tokens[i] not in {";", ","}:
            if tokens[i] in {":", "?"}:
                return None
            i = pairs.get(i, i) + 1
        if i == start:
            return None
        fields.add(key)
        if not optional:
            required.add(key)
        i += 1
    return fields, required


def _ts_local_type_fields(name, tokens, pairs, line_breaks):
    matches = []
    i = 0
    while i < len(tokens):
        if tokens[i] in {"type", "interface"} and tokens[i + 1:i + 2] == [name]:
            body = i + (3 if tokens[i] == "type" else 2)
            end = pairs.get(body)
            plain_alias = tokens[i:i + 3] == ["type", name, "="] and end is not None and (
                end + 1 == len(tokens) or tokens[end + 1] == ";" or
                end + 1 in line_breaks and tokens[end + 1] in {"export", "type", "interface", "const", "function"}
            )
            local_interface = tokens[i] == "interface" and tokens[i - 1:i] != ["export"]
            matches.append(_ts_type_fields(tokens[body:end + 1]) if end is not None
                           and (plain_alias or local_interface) else None)
        i = pairs.get(i, i) + 1
    return matches[0] if len(matches) == 1 else None


def _ts_options(params, source_tokens, pairs, line_breaks):
    end = _pairs(params).get(0)
    if end is None or params[end + 1:end + 2] != [":"]:
        return None
    defaulted = set()
    bindings = _js_fields(params[:end + 1], pattern=True, defaulted=defaulted)
    if not bindings:
        return None
    annotation = params[end + 2:]
    if len(annotation) == 1 and _NAME.fullmatch(annotation[0]):
        shape = _ts_local_type_fields(annotation[0], source_tokens, pairs, line_breaks)
    else:
        shape = _ts_type_fields(annotation)
        if shape is None:
            return None
    if shape is None:
        return bindings, set(), False
    fields, required = shape
    return fields | bindings, (required & bindings) - defaulted, True


@lru_cache(maxsize=32)
def _js_provider_signature(source, path, symbol, claim):
    if not source:
        return None
    line_breaks = set()
    writes = set()
    generic_functions = set()
    source_tokens, _ = js_structural_tokens(
        source, path, line_breaks=line_breaks, written_names=writes, generic_functions=generic_functions,
    )
    typescript = is_typescript(path)
    if source_tokens is None or symbol in writes:
        return None
    surfaces = extract_js_contract_surfaces(source, focus_symbol=symbol, tokens=source_tokens)
    matches = [surface for surface in surfaces if surface["kind"] == "function" and surface["symbol"] == symbol]
    if len(matches) != 1:
        return None
    surface, = matches
    if claim is not None and "js_contract: " + format_js_contract_claim(path, surface) != claim:
        return None
    signature = surface["signature"]
    tokens = js_tokens(signature)
    if tokens[0] != symbol or tokens[1] != "(" or _pairs(tokens).get(1) != len(tokens) - 1:
        return None
    pairs = _pairs(source_tokens)
    declarations = []
    i = 0
    while i < len(source_tokens):
        if source_tokens[i] == "export":
            start = i + 1
            if source_tokens[start:start + 1] == ["async"]:
                start += 1
            if source_tokens[start:start + 2] in (["function", symbol], ["const", symbol]):
                declarations.append(start)
        if (source_tokens[i] == symbol and source_tokens[i + 1:i + 2] in
                (["="], ["+"], ["-"], ["*"], ["/"], ["|"], ["&"], ["?"])
                and source_tokens[i - 2:i] != ["export", "const"]):
            return None
        i = pairs.get(i, i) + 1
    if len(declarations) != 1:
        return None
    start, = declarations
    if typescript and source_tokens[start] == "const" and source_tokens[start + 2:start + 3] != ["="]:
        return None
    if source_tokens[start] == "function":
        if typescript:
            if js_local_symbol_count(source_tokens, symbol) != 1:
                return None
        elif _js_has_binding_write(source_tokens, pairs, line_breaks, symbol, start):
            return None
    params_start = start + 2 if source_tokens[start] == "function" else start + 3
    if source_tokens[params_start:params_start + 1] == ["async"]:
        params_start += 1
    if source_tokens[params_start:params_start + 1] != ["("] or params_start not in pairs:
        return None
    if symbol in generic_functions and source_tokens[params_start + 1:params_start + 2] == ["{"]:
        return None
    return signature, source_tokens[params_start + 1:pairs[params_start]], source_tokens, pairs, line_breaks, start


@lru_cache(maxsize=32)
def _js_signature(source, path, symbol, claim):
    provider = _js_provider_signature(source, path, symbol, claim)
    if provider is None:
        return None
    signature, params, source_tokens, pairs, line_breaks, start = provider
    typescript = is_typescript(path)
    if typescript:
        options = _ts_options(params, source_tokens, pairs, line_breaks)
        if options is None:
            return None
        fields, required, check_keys = options
        positional = _js_positional_check(source_tokens, pairs, start, typescript=True)
        return signature, fields, required, positional, check_keys
    required = set()
    fields = _js_fields(params, pattern=True, required=required if claim is None else None)
    return (signature, fields, required, _js_positional_check(source_tokens, pairs, start), True) if fields else None


def _js_option_bindings(params, *, typescript):
    pairs = _pairs(params)
    end = pairs.get(0)
    if (params[:1] != ["{"] or end is None
            or (params[end + 1:end + 2] != [":"] if typescript else end != len(params) - 1)
            or len(list(_segments(params, pairs, 0, len(params)))) != 1):
        return None
    bindings = {}
    for part in _segments(params, pairs, 1, end):
        if not part or (key := _js_key(part[0])) is None or key in bindings:
            return None
        tail = part[1:]
        if tail[:1] == [":"] and len(tail) > 1 and _NAME.fullmatch(tail[1]):
            tail = tail[2:]
        elif part[0] != key:
            return None
        if tail and tail[:1] != ["="]:
            return None
        bindings[key] = tail
    return bindings


def _js_class_skip_field(tokens, pairs, line_breaks, j, end):
    while j < end:
        if tokens[j] == ";":
            return j + 1
        nxt = pairs.get(j, j) + 1
        if nxt < end and nxt in line_breaks and tokens[nxt] not in (".", "[", "?", ":", "||", "&&", "??", "+", "-", "*", "/"):
            return nxt
        j = nxt
    return end


def _js_scan_this_writes(tokens, body_open, body_close):
    written = set()
    dynamic = False
    for k in range(body_open + 1, body_close - 2):
        if tokens[k] != "this":
            continue
        if tokens[k + 1] == "[" and k + 1 < body_close:
            dynamic = True
        elif (tokens[k + 1] == "." and _NAME.fullmatch(tokens[k + 2])
              and k + 3 < body_close and tokens[k + 3] == "=" and tokens[k + 4:k + 5] != ["="]):
            written.add(tokens[k + 2])
    return written, dynamic


@lru_cache(maxsize=64)
def _js_class_info(source, path, class_name):
    if not source:
        return None
    line_breaks = set()
    writes = set()
    tokens, _ = js_structural_tokens(source, path, line_breaks=line_breaks, written_names=writes)
    typescript = is_typescript(path)
    if tokens is None or class_name in writes:
        return None
    pairs = _pairs(tokens)
    declarations = []
    i = 0
    while i < len(tokens):
        if tokens[i:i + 3] == ["export", "class", class_name]:
            if i > 0 and tokens[i - 1] == "@":
                return None
            declarations.append(i + 1)
        elif tokens[i] == class_name and (i == 0 or tokens[i - 1] not in (".", "#")):
            # Abstain on top-level reassignment or monkey-patching (Foo = ..., Foo.x = ..., Foo.prototype.x = ...).
            if tokens[i + 1:i + 2] == ["="] and tokens[i + 2:i + 3] != ["="]:
                return None
            if tokens[i + 1:i + 2] == ["."]:
                k = i + 2
                while k < len(tokens) and _NAME.fullmatch(tokens[k]):
                    if tokens[k + 1:k + 2] == ["="] and tokens[k + 2:k + 3] != ["="]:
                        return None
                    if tokens[k + 1:k + 2] == ["."]:
                        k += 2
                    else:
                        break
        i = pairs.get(i, i) + 1
    if len(declarations) != 1:
        return None
    cls_kw = declarations[0]
    if _js_has_binding_write(tokens, pairs, line_breaks, class_name, cls_kw):
        return None
    head = cls_kw + 2
    if tokens[head:head + 1] == ["extends"]:
        return None
    if typescript and tokens[head:head + 1] == ["implements"]:
        head += 1
        while head < len(tokens) and tokens[head] != "{":
            if _NAME.fullmatch(tokens[head]) or tokens[head] in (",", "."):
                head += 1
            else:
                return None
    if tokens[head:head + 1] != ["{"] or head not in pairs:
        return None
    body_open, body_close = head, pairs[head]
    constructors = []
    static_methods = {}
    instance_methods = {}
    static_fields = set()
    instance_fields = set()
    has_dynamic = False

    j = body_open + 1
    while j < body_close:
        if tokens[j] == ";":
            j += 1
            continue
        if tokens[j] == "@":
            return None
        if tokens[j] == "static" and tokens[j + 1:j + 2] == ["{"] and j + 1 in pairs:
            has_dynamic = True
            j = pairs[j + 1] + 1
            continue
        is_static = False
        is_accessor = False
        while j < body_close:
            tok = tokens[j]
            nxt = tokens[j + 1] if j + 1 < body_close else ""
            if tok in _JS_CLASS_MODIFIERS and nxt not in ("(", "=", ";", ":", "?", "!"):
                j += 1
            elif tok == "static" and nxt not in ("(", "=", ";", ":", "?", "!"):
                is_static = True
                j += 1
            elif tok == "async" and nxt not in ("(", "=", ";", ":", "?", "!"):
                j += 1
            elif tok in ("get", "set") and nxt not in ("(", "=", ";", ":", "?", "!"):
                is_accessor = True
                j += 1
            elif tok == "*":
                j += 1
            else:
                break
        if j >= body_close:
            break
        if tokens[j] == "[" and j in pairs:
            has_dynamic = True
            j = pairs[j] + 1
            if j < body_close and tokens[j] == "(" and j in pairs:
                j = pairs[j] + 1
                if typescript and j < body_close and tokens[j] == ":":
                    j = _ts_type_end(tokens, pairs, j + 1, allow_union=True)
                if j < body_close and tokens[j] == "{" and j in pairs:
                    j = pairs[j] + 1
                    continue
            j = _js_class_skip_field(tokens, pairs, line_breaks, j, body_close)
            continue
        if tokens[j] == "#":
            j += 1
            if j < body_close:
                j += 1
            if j < body_close and tokens[j] == "(" and j in pairs:
                j = pairs[j] + 1
                if typescript and j < body_close and tokens[j] == ":":
                    j = _ts_type_end(tokens, pairs, j + 1, allow_union=True)
                if j < body_close and tokens[j] == "{" and j in pairs:
                    j = pairs[j] + 1
                    continue
            j = _js_class_skip_field(tokens, pairs, line_breaks, j, body_close)
            continue
        mname = tokens[j]
        if not _NAME.fullmatch(mname):
            return None
        j += 1
        opt_member = False
        if j < body_close and tokens[j] in ("?", "!"):
            opt_member = True
            j += 1
        if j < body_close and tokens[j] == "(" and j in pairs:
            p_open, p_close = j, pairs[j]
            mbody = p_close + 1
            if typescript and mbody < body_close and tokens[mbody] == ":":
                mbody = _ts_type_end(tokens, pairs, mbody + 1, allow_union=True)
            if mbody < body_close and tokens[mbody] == "{" and mbody in pairs:
                mbody_end = pairs[mbody]
                entry = None if (is_accessor or opt_member) else (tokens[p_open + 1:p_close], mbody, mbody_end)
                if mname == "constructor" and not is_static:
                    constructors.append(entry)
                    if typescript:
                        for seg in _segments(tokens, pairs, p_open + 1, p_close):
                            k = 0
                            while (k < len(seg) - 1 and seg[k] in _TS_PARAM_MODIFIERS
                                   and seg[k + 1] not in ("=", ":", "?")):
                                k += 1
                            if k > 0 and k < len(seg) and _NAME.fullmatch(seg[k]):
                                instance_fields.add(seg[k])
                else:
                    (static_methods if is_static else instance_methods).setdefault(mname, []).append(entry)
                written, dyn = _js_scan_this_writes(tokens, mbody, mbody_end)
                if dyn:
                    has_dynamic = True
                (static_fields if is_static else instance_fields).update(written)
                j = mbody_end + 1
            else:
                # TypeScript overload signature without body: mark member opaque.
                if mname == "constructor" and not is_static:
                    constructors.append(None)
                else:
                    (static_methods if is_static else instance_methods).setdefault(mname, []).append(None)
                j = _js_class_skip_field(tokens, pairs, line_breaks, mbody, body_close)
        else:
            (static_fields if is_static else instance_fields).add(mname)
            j = _js_class_skip_field(tokens, pairs, line_breaks, j, body_close)

    return {
        "constructors": constructors,
        "static_methods": static_methods,
        "instance_methods": instance_methods,
        "static_fields": static_fields,
        "instance_fields": instance_fields,
        "has_dynamic": has_dynamic,
        "tokens": tokens,
        "pairs": pairs,
        "line_breaks": line_breaks,
    }


def _js_parse_class_symbol(symbol):
    if "." not in symbol:
        return symbol, None, "new"
    cls, _, rest = symbol.partition(".")
    if rest.startswith("prototype."):
        method = rest[len("prototype."):]
        return (cls, method, "instance") if method and "." not in method else (None, None, None)
    return (cls, rest, "static") if rest and "." not in rest else (None, None, None)


def _js_positional_params(params, *, typescript=False):
    if not params:
        return 0, 0
    pairs = _pairs(params)
    segs = list(_segments(params, pairs, 0, len(params)))
    min_args = 0
    for idx, seg in enumerate(segs):
        if not seg or seg[0] == "...":
            return None
        start = 0
        if typescript:
            while start < len(seg) - 1 and seg[start] in _TS_PARAM_MODIFIERS and seg[start + 1] not in ("=", ":", "?"):
                start += 1
        seg = seg[start:]
        if not seg:
            return None
        spairs = _pairs(seg)
        eq_idx = None
        colon_idx = None
        k = 0
        while k < len(seg):
            if seg[k] == "=" and eq_idx is None:
                eq_idx = k
                break
            if seg[k] == ":" and colon_idx is None:
                colon_idx = k
            k = spairs.get(k, k) + 1
        has_default = eq_idx is not None
        if _NAME.fullmatch(seg[0]):
            has_qmark = typescript and len(seg) > 1 and seg[1] == "?"
            ann_end = eq_idx if eq_idx is not None else len(seg)
            has_undef = False
            if typescript and colon_idx is not None:
                m = colon_idx + 1
                while m < ann_end:
                    if seg[m] == "undefined":
                        has_undef = True
                        break
                    m = spairs.get(m, m) + 1
            optional = has_default or has_qmark or has_undef
        elif seg[0] in ("{", "[") and spairs.get(0) is not None:
            close = spairs[0]
            has_qmark = typescript and close + 1 < len(seg) and seg[close + 1] == "?"
            optional = has_default or has_qmark
        else:
            return None
        if not optional:
            min_args = idx + 1
    return min_args, len(segs)


def _js_format_params(params):
    pairs = _pairs(params)
    parts = _segments(params, pairs, 0, len(params))
    return ", ".join("".join(
        (" " if i and re.search(r"[\w$]$", part[i - 1]) and re.match(r"[\w$]", tok) else "") + tok
        for i, tok in enumerate(part)
    ) for part in parts)


def _js_class_member_spec(source, path, symbol, claim):
    class_name, method_name, kind = _js_parse_class_symbol(symbol)
    if class_name is None:
        return None
    info = _js_class_info(source, path, class_name)
    if info is None:
        return None
    if claim is not None and claim != f"js_contract: JS_CONTRACT class {class_name} ({path})":
        return None
    if kind == "new":
        ctors = info["constructors"]
        if not ctors:
            return "member", f"new {class_name}()", [], False, info
        if len(ctors) != 1 or ctors[0] is None:
            return None
        params, mbody, mbody_end = ctors[0]
        tokens = info["tokens"]
        unsafe_body = "arguments" in tokens[mbody:mbody_end] or "\\" in tokens[mbody:mbody_end]
        return "member", f"new {class_name}({_js_format_params(params)})", params, unsafe_body, info
    table = info["static_methods"] if kind == "static" else info["instance_methods"]
    fields = info["static_fields"] if kind == "static" else info["instance_fields"]
    proto = _JS_FUNCTION_PROTO_KEYS if kind == "static" else _PROTOTYPE_KEYS
    if method_name in fields:
        return None
    if method_name in table:
        entries = table[method_name]
        if len(entries) != 1 or entries[0] is None:
            return None
        params, mbody, mbody_end = entries[0]
        tokens = info["tokens"]
        unsafe_body = "arguments" in tokens[mbody:mbody_end] or "\\" in tokens[mbody:mbody_end]
        sig_name = f"{class_name}.{method_name}" if kind == "static" else f"{class_name}.prototype.{method_name}"
        return "member", f"{sig_name}({_js_format_params(params)})", params, unsafe_body, info
    if method_name in fields or method_name in proto or info["has_dynamic"]:
        return None
    return "missing", class_name, method_name, kind, sorted(table)


@lru_cache(maxsize=64)
def _js_top_level_exports(source, path):
    """Return (exported_names, exported_functions) for a static ESM/TS module, or None to fail open."""
    if not source or len(source) > 512_000:
        return None
    tokens, _ = js_structural_tokens(source, path)
    if tokens is None:
        return None
    pairs = _pairs(tokens)
    exported = set()
    functions = set()
    count = len(tokens)
    i = 0
    while i < count:
        if i in pairs:
            i = pairs[i] + 1
            continue
        if tokens[i] != "export":
            i += 1
            continue
        j = i + 1
        if j >= count or tokens[j] == "*":
            return None
        if tokens[j] == "type" and j + 1 < count and tokens[j + 1] in ("{", "*"):
            if tokens[j + 1] == "*":
                return None
            close = pairs.get(j + 1)
            if close is None:
                return None
            i = close + 1
            continue
        if tokens[j] == "{":
            close = pairs.get(j)
            if close is None:
                return None
            for part in _segments(tokens, pairs, j + 1, close):
                if not part:
                    continue
                if part[0] == "type" and len(part) in (2, 4):
                    part = part[1:]
                if len(part) == 1 and _NAME.fullmatch(part[0]):
                    exported.add(part[0])
                elif len(part) == 3 and part[1] == "as" and _NAME.fullmatch(part[0]) and _NAME.fullmatch(part[2]):
                    exported.add(part[2])
                else:
                    return None
            i = close + 1
            continue
        if tokens[j] == "default":
            exported.add("default")
            i = j + 1
            continue
        while j < count and tokens[j] in ("declare", "abstract", "async"):
            j += 1
        if j >= count:
            return None
        kind = tokens[j]
        if kind == "function":
            name_i = j + 1 + (1 if j + 1 < count and tokens[j + 1] == "*" else 0)
            if name_i >= count or not _NAME.fullmatch(tokens[name_i]):
                return None
            exported.add(tokens[name_i])
            functions.add(tokens[name_i])
            i = name_i + 1
            continue
        if kind in ("class", "enum", "namespace", "interface", "type"):
            if j + 1 >= count or not _NAME.fullmatch(tokens[j + 1]):
                return None
            if kind in ("class", "enum", "namespace"):
                exported.add(tokens[j + 1])
            i = j + 2
            continue
        if kind in ("const", "let", "var"):
            k = j + 1
            if k >= count or tokens[k] in ("{", "["):
                return None
            while k < count:
                if not _NAME.fullmatch(tokens[k]):
                    return None
                exported.add(tokens[k])
                k += 1
                while k < count and tokens[k] not in (",", ";"):
                    if tokens[k] in ("function", "class"):
                        return None
                    if tokens[k] in ("export", "import"):
                        break
                    k = pairs.get(k, k) + 1
                if k < count and tokens[k] == ",":
                    k += 1
                    continue
                break
            i = k + (1 if k < count and tokens[k] == ";" else 0)
            continue
        return None
    return frozenset(exported), frozenset(functions)


def _js_missing_top_level_detail(source, path, symbol):
    if "." in symbol or not _NAME.fullmatch(symbol):
        return None
    info = _js_top_level_exports(source, path)
    if info is None:
        return None
    exported, functions = info
    if symbol in exported:
        return None
    return (f"function '{symbol}' ({path}) does not exist "
            f"(defined functions: {', '.join(sorted(functions)) or 'none'}).")


def _js_function_exports(source, path):
    tokens, _ = js_structural_tokens(source, path)
    if tokens is None:
        return set()
    return {s["symbol"] for s in extract_js_contract_surfaces(source, tokens=tokens) if s["kind"] == "function"}


def _js_top_level_function_rename(old, landed, path, symbol):
    if "." in symbol or not _NAME.fullmatch(symbol):
        return None
    before_info = _js_top_level_exports(old, path)
    after_info = _js_top_level_exports(landed, path)
    if before_info is None or after_info is None:
        return None
    before_fns = _js_function_exports(old, path)
    after_fns = _js_function_exports(landed, path)
    if before_fns - after_fns != {symbol}:
        return None
    added = after_fns - before_fns
    if len(added) != 1:
        return None
    replacement, = added
    if (_js_provider_signature(old, path, symbol, None) is not None
            and _js_missing_top_level_detail(landed, path, symbol) is not None
            and _js_provider_signature(landed, path, replacement, None) is not None):
        return replacement
    return None


def _js_top_level_function_repair_matches(source, path, symbol, args):
    provider = _js_provider_signature(source, path, symbol, None)
    if provider is None:
        return False
    _, params, source_tokens, pairs, line_breaks, start = provider
    typescript = is_typescript(path)
    if not _js_positional_check(source_tokens, pairs, start, typescript=typescript):
        return False
    if any(part[0] in ("{", "[") for part in _segments(params, _pairs(params), 0, len(params)) if part):
        options = (_ts_options(params, source_tokens, pairs, line_breaks)
                   if typescript else _js_fields(params, pattern=True))
        if not options or js_landed_options_are_opaque(args, typescript=typescript):
            return False
        return not js_mismatch(source, path, symbol, None, args, landed_call=True)
    arity = _js_positional_params(params, typescript=typescript)
    if arity is None:
        return False
    empty = isinstance(args, (tuple, list)) and not args
    if (not empty and not _bounded_js_args(args)) or any(part and part[0] == "..." for part in args):
        return False
    return arity[0] <= len(args) <= arity[1] and not js_mismatch(source, path, symbol, None, args, landed_call=True)


def js_class_method_rename(old, landed, path, symbol):
    """Return the unambiguous replacement symbol for a removed class method or top-level function."""
    if "." not in symbol:
        return _js_top_level_function_rename(old, landed, path, symbol)
    class_name, method, kind = _js_parse_class_symbol(symbol)
    if not method:
        return None
    before = _js_class_info(old, path, class_name)
    after = _js_class_info(landed, path, class_name)
    if before is None or after is None or before["has_dynamic"] or after["has_dynamic"]:
        return None
    table = "static_methods" if kind == "static" else "instance_methods"
    if before[table].keys() - after[table].keys() != {method}:
        return None
    added = after[table].keys() - before[table].keys()
    if len(added) != 1:
        return None
    replacement, = added
    renamed = symbol.rsplit(".", 1)[0] + "." + replacement
    old_spec = _js_class_member_spec(old, path, symbol, None)
    removed_spec = _js_class_member_spec(landed, path, symbol, None)
    new_spec = _js_class_member_spec(landed, path, renamed, None)
    if (old_spec and old_spec[0] == "member" and removed_spec and removed_spec[0] == "missing"
            and new_spec and new_spec[0] == "member"):
        return renamed
    return None


def js_class_method_repair_matches(source, path, symbol, args):
    if "." not in symbol:
        return _js_top_level_function_repair_matches(source, path, symbol, args)
    spec = _js_class_member_spec(source, path, symbol, None)
    if not spec or spec[0] != "member":
        return False
    _, _, params, unsafe_body, info = spec
    typescript = is_typescript(path)
    if any(part[0] in ("{", "[") for part in _segments(params, _pairs(params), 0, len(params)) if part):
        options = (_ts_options(params, info["tokens"], info["pairs"], info["line_breaks"])
                   if typescript else _js_fields(params, pattern=True))
        if not options:
            return False
    return (not unsafe_body and _js_positional_params(params, typescript=typescript) is not None
            and not js_landed_call_is_opaque(source, path, symbol, args)
            and not js_mismatch(source, path, symbol, None, args, landed_call=True))


def _js_class_mismatch(source, path, symbol, claim, args, *, landed_call=False, removed_defaults=()):
    typescript = is_typescript(path)
    empty = isinstance(args, (tuple, list)) and not args
    if not empty and not _bounded_js_args(args):
        return None
    spec = _js_class_member_spec(source, path, symbol, claim)
    if spec is None:
        return None
    if spec[0] == "missing":
        _, class_name, method_name, kind, defined = spec
        label = "static method" if kind == "static" else "method"
        defined_label = "defined static methods" if kind == "static" else "defined methods"
        return (f"class {class_name} ({path}): {label} '{method_name}' does not exist "
                f"({defined_label}: {', '.join(defined) or 'none'}).")
    _, signature, params, unsafe_body, info = spec
    # 1. Options-object contract (destructured single parameter).
    options_contract = None
    if typescript:
        opts = _ts_options(params, info["tokens"], info["pairs"], info["line_breaks"])
        if opts is not None:
            fields, required, check_keys = opts
            options_contract = (fields, required, not unsafe_body, check_keys)
    else:
        required = set()
        fields = _js_fields(params, pattern=True, required=required if claim is None else None)
        if fields:
            options_contract = (fields, required, not unsafe_body, True)
    if options_contract is not None:
        fields, required, check_positional, check_keys = options_contract
        if empty and check_positional:
            details = "pass one options object instead of no arguments"
        elif (check_positional and len(args) > 1 and len(args[0]) == 1 and _PRIMITIVE.fullmatch(args[0][0])
                and all(part[0] != "..." if landed_call and not typescript else
                        len(part) == 1 and (_PRIMITIVE if typescript else _ATOM).fullmatch(part[0])
                        for part in args[1:])):
            details = f"pass one options object instead of {len(args)} positional arguments"
        elif check_keys and len(args) == 1 and (provided := _js_fields(
            list(args[0]), pattern=False, landed_call=landed_call, typescript=typescript,
        )) is not None:
            unknown = sorted(provided - fields)
            missing = sorted((required | set(removed_defaults)) - provided) if landed_call or typescript else []
            if not unknown and not missing:
                return None
            details = "; ".join(
                f"{label}: {', '.join(keys)}"
                for label, keys in (("unrecognized keys", unknown), ("missing required keys", missing)) if keys
            )
        else:
            return None
        return f"{signature} ({path}) declares options keys: {', '.join(sorted(fields))}; {details}."

    # 2. Positional arity contract (fail open on rest params, `arguments`, or spread call args).
    if unsafe_body or any(part and part[0] == "..." for part in args):
        return None
    arity = _js_positional_params(params, typescript=typescript)
    if arity is None:
        return None
    min_args, max_args = arity
    if len(args) > max_args:
        return f"{signature} ({path}): expected at most {max_args} positional arguments, got {len(args)}."
    if len(args) < min_args:
        return f"{signature} ({path}): expected at least {min_args} positional arguments, got {len(args)}."
    return None


@lru_cache(maxsize=32)
def js_signature_delta(old_source, landed_source, path, symbol):
    """Diff simple ESM provider bindings without evaluating default expressions."""
    old = _js_provider_signature(old_source, path, symbol, None)
    landed = _js_provider_signature(landed_source, path, symbol, None)
    typescript = is_typescript(path)
    if old is None or landed is None:
        old_cls = _js_class_member_spec(old_source, path, symbol, None)
        landed_cls = _js_class_member_spec(landed_source, path, symbol, None)
        if (old_cls is None or landed_cls is None
                or old_cls[0] != "member" or landed_cls[0] != "member"
                or old_cls[1] == landed_cls[1]):
            return None
        old_sig, old_params = old_cls[1], old_cls[2]
        landed_sig, landed_params = landed_cls[1], landed_cls[2]
        old_options = _js_option_bindings(old_params, typescript=typescript)
        landed_options = _js_option_bindings(landed_params, typescript=typescript)
        removed_defaults = {}
        if old_options is not None and landed_options is not None:
            required = {key for key, tail in landed_options.items() if not tail}
            if typescript:
                opts = _ts_options(landed_params, landed_cls[4]["tokens"], landed_cls[4]["pairs"], landed_cls[4]["line_breaks"])
                required &= opts[1] if opts is not None else set()
            for key in sorted(required & old_options.keys()):
                if (literal := _js_literal_default(old_options[key][1:])) is not None:
                    removed_defaults[key] = literal
        return {
            "old_signature": old_sig,
            "landed_signature": landed_sig,
            "signature_delta": f"{old_sig} -> {landed_sig}",
            "removed_defaults": removed_defaults,
        }
    if old[0] == landed[0]:
        return None
    old_options = _js_option_bindings(old[1], typescript=typescript)
    landed_options = _js_option_bindings(landed[1], typescript=typescript)
    removed_defaults = {}
    if old_options is not None and landed_options is not None:
        required = {key for key, tail in landed_options.items() if not tail}
        if typescript:
            shape = _js_signature(landed_source, path, symbol, None)
            required &= shape[2] if shape is not None else set()
        for key in sorted(required & old_options.keys()):
            if (literal := _js_literal_default(old_options[key][1:])) is not None:
                removed_defaults[key] = literal
    return {
        "old_signature": old[0],
        "landed_signature": landed[0],
        "signature_delta": f"{old[0]} -> {landed[0]}",
        "removed_defaults": removed_defaults,
    }


def _js_body_has_value_return(tokens, pairs, declaration):
    kind = tokens[declaration]
    if kind == "function":
        params = declaration + 2
    else:
        value = declaration + 3
        params = value + (tokens[value:value + 1] == ["async"])
    if tokens[params:params + 1] != ["("] or params not in pairs:
        return False
    body = pairs[params] + 1
    if kind == "const":
        if tokens[body:body + 1] != ["=>"]:
            return False
        body += 1
        if body < len(tokens) and tokens[body] != "{":
            return True
    if tokens[body:body + 1] != ["{"] or body not in pairs:
        return False
    end = pairs[body]
    i = body + 1
    while i < end:
        if tokens[i] == "return":
            nxt = tokens[i + 1] if i + 1 < end else ""
            if nxt not in ("", ";", "}"):
                return True
        elif tokens[i] in ("function", "=>"):
            sub = i + 1
            if tokens[i] == "function":
                while sub < end and tokens[sub] not in ("(", "{", ";"):
                    sub += 1
                sub = pairs.get(sub, sub) + 1
            if tokens[sub:sub + 1] == ["{"]:
                i = pairs.get(sub, sub)
        i += 1
    return False


@lru_cache(maxsize=64)
def _js_return_shape(source, path, symbol):
    if not source:
        return None
    writes = set()
    source_tokens, _ = js_structural_tokens(source, path, written_names=writes)
    if source_tokens is None or symbol in writes:
        return None
    surfaces = extract_js_contract_surfaces(source, focus_symbol=symbol, tokens=source_tokens)
    matches = [s for s in surfaces if s["kind"] == "function" and s["symbol"] == symbol]
    if len(matches) != 1:
        return None
    surface, = matches
    pairs = _pairs(source_tokens)
    declarations = []
    i = 0
    while i < len(source_tokens):
        if source_tokens[i] == "export":
            start = i + 1
            if source_tokens[start:start + 1] == ["async"]:
                start += 1
            if source_tokens[start:start + 2] in (["function", symbol], ["const", symbol]):
                declarations.append(start)
        i = pairs.get(i, i) + 1
    if len(declarations) != 1:
        return None
    non_void = _js_body_has_value_return(source_tokens, pairs, declarations[0])
    return surface["signature"], tuple(surface.get("return_keys") or ()), non_void


def _bounded_js_args(args):
    return bool(args) and isinstance(args, (tuple, list)) and all(
        isinstance(part, (tuple, list)) and 0 < len(part) <= 96
        and all(isinstance(token, str) and len(token) <= 128 for token in part)
        for part in args
    ) and sum(map(len, args)) <= 96


def js_landed_options_are_opaque(args, *, typescript=False):
    return not _bounded_js_args(args) or len(args) != 1 or _js_fields(
        list(args[0]), pattern=False, landed_call=True, typescript=typescript,
    ) is None


def js_landed_call_is_opaque(source, path, symbol, args):
    typescript = is_typescript(path)
    if "." in symbol or (_js_signature(source, path, symbol, None) is None and _js_class_member_spec(source, path, symbol, None) is not None):
        spec = _js_class_member_spec(source, path, symbol, None)
        if spec is not None and spec[0] == "member":
            _, _, params, _, info = spec
            is_opts = (
                _ts_options(params, info["tokens"], info["pairs"], info["line_breaks"]) is not None
                if typescript else bool(_js_fields(params, pattern=True))
            )
            if not is_opts:
                empty = isinstance(args, (tuple, list)) and not args
                return (not empty and not _bounded_js_args(args)) or any(part and part[0] == "..." for part in args)
    return js_landed_options_are_opaque(args, typescript=typescript)


def js_mismatch(source, path, symbol, claim, args, *, landed_call=False, removed_defaults=()):
    typescript = is_typescript(path)
    if "." in symbol:
        return _js_class_mismatch(
            source, path, symbol, claim, args, landed_call=landed_call, removed_defaults=removed_defaults,
        )
    empty = typescript and isinstance(args, (tuple, list)) and not args
    if not empty and not _bounded_js_args(args):
        detail = _js_class_mismatch(
            source, path, symbol, claim, args, landed_call=landed_call, removed_defaults=removed_defaults,
        )
        if detail is None and claim is None and isinstance(args, (tuple, list)):
            return _js_missing_top_level_detail(source, path, symbol)
        return detail
    if (contract := _js_signature(source, path, symbol, claim)) is None:
        detail = _js_class_mismatch(
            source, path, symbol, claim, args, landed_call=landed_call, removed_defaults=removed_defaults,
        )
        if detail is None and claim is None:
            return _js_missing_top_level_detail(source, path, symbol)
        return detail
    signature, fields, required, check_positional, check_keys = contract
    if empty and check_positional:
        details = "pass one options object instead of no arguments"
    elif (check_positional and len(args) > 1 and len(args[0]) == 1 and _PRIMITIVE.fullmatch(args[0][0])
            and all(part[0] != "..." if landed_call and not typescript else
                    len(part) == 1 and (_PRIMITIVE if typescript else _ATOM).fullmatch(part[0])
                    for part in args[1:])):
        details = f"pass one options object instead of {len(args)} positional arguments"
    elif check_keys and len(args) == 1 and (provided := _js_fields(
        list(args[0]), pattern=False, landed_call=landed_call, typescript=typescript,
    )) is not None:
        unknown = sorted(provided - fields)
        missing = sorted((required | set(removed_defaults)) - provided) if landed_call or typescript else []
        if not unknown and not missing:
            return None
        details = "; ".join(
            f"{label}: {', '.join(keys)}"
            for label, keys in (("unrecognized keys", unknown), ("missing required keys", missing)) if keys
        )
    else:
        return None
    return (f"{signature} ({path}) declares options keys: {', '.join(sorted(fields))}; "
            f"{details}.")


def _python_strip_first_positional(args):
    total_pos = len(args.posonlyargs) + len(args.args)
    if total_pos < 1 or len(args.defaults) >= total_pos:
        return None
    if args.posonlyargs:
        posonly, regular = args.posonlyargs[1:], args.args
    else:
        posonly, regular = [], args.args[1:]
    return ast.arguments(
        posonlyargs=posonly,
        args=regular,
        vararg=args.vararg,
        kwonlyargs=args.kwonlyargs,
        kw_defaults=args.kw_defaults,
        kwarg=args.kwarg,
        defaults=args.defaults,
    )


def _python_method_kind(fn):
    if not fn.decorator_list:
        return "instance"
    if len(fn.decorator_list) == 1 and isinstance(fn.decorator_list[0], ast.Name):
        if fn.decorator_list[0].id in ("staticmethod", "classmethod"):
            return fn.decorator_list[0].id
    return "opaque"


def _python_stdlib_decorator(tree, definition, decorator, counts):
    if isinstance(decorator, ast.Name):
        local, member = decorator.id, None
    elif isinstance(decorator, ast.Attribute) and isinstance(decorator.value, ast.Name):
        local, member = decorator.value.id, decorator.attr
    else:
        return None
    if counts[local] != 1 or counts["*"]:
        return None
    for stmt in tree.body:
        if stmt is definition:
            break
        if member is None and isinstance(stmt, ast.ImportFrom) and not stmt.level:
            for alias in stmt.names:
                if (alias.asname or alias.name) == local:
                    return stmt.module, alias.name
        if member is not None and isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if (alias.asname or alias.name) == local and "." not in alias.name:
                    for node in ast.walk(tree):
                        if (isinstance(node, ast.Attribute) and node.attr == member
                                and isinstance(node.ctx, (ast.Store, ast.Del))
                                and isinstance(node.value, ast.Name) and node.value.id == local):
                            return None
                        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                                and node.func.id in {"setattr", "delattr"} and node.args
                                and isinstance(node.args[0], ast.Name) and node.args[0].id == local):
                            return None
                    return alias.name, member
    return None


def _python_function_decorator(tree, fn, counts):
    if not fn.decorator_list:
        return "plain"
    if len(fn.decorator_list) != 1:
        return None
    decorator, = fn.decorator_list
    factory = isinstance(decorator, ast.Call)
    resolved = _python_stdlib_decorator(tree, fn, decorator.func if factory else decorator, counts)
    if not factory and resolved == ("contextlib", "contextmanager") and isinstance(fn, ast.FunctionDef):
        return "contextmanager"
    if not factory and resolved == ("contextlib", "asynccontextmanager") and isinstance(fn, ast.AsyncFunctionDef):
        return "asynccontextmanager"
    if resolved == ("functools", "cache") and not factory:
        return "cache"
    if resolved == ("functools", "lru_cache"):
        if not factory:
            return "lru_cache"
        if len(decorator.args) > 2:
            return None
        names = ["maxsize", "typed"][:len(decorator.args)] + [kw.arg for kw in decorator.keywords]
        values = [*decorator.args, *(kw.value for kw in decorator.keywords)]
        types = {"maxsize": (int, type(None)), "typed": (bool,)}
        if len(set(names)) == len(names) and all(
            name in types and isinstance(value, ast.Constant) and type(value.value) in types[name]
            for name, value in zip(names, values)
        ):
            return "lru_cache"
    return None


def _python_dataclass_options(tree, cls, counts):
    if len(cls.decorator_list) != 1:
        return None
    decorator, = cls.decorator_list
    factory = isinstance(decorator, ast.Call)
    if _python_stdlib_decorator(tree, cls, decorator.func if factory else decorator, counts) != ("dataclasses", "dataclass"):
        return None
    if not factory:
        return {}
    allowed = {"init", "kw_only", "repr", "eq", "order", "unsafe_hash", "frozen", "match_args", "slots", "weakref_slot"}
    if decorator.args or not all(
        kw.arg in allowed and isinstance(kw.value, ast.Constant) and type(kw.value.value) is bool
        for kw in decorator.keywords
    ):
        return None
    options = {kw.arg: kw.value.value for kw in decorator.keywords}
    return options if len(options) == len(decorator.keywords) else None


def _python_dataclass_arguments(cls, options, counts):
    fields, defaults, seen = [], [], set()
    methods = {stmt.name for stmt in cls.body if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))}
    kw_only = options.get("kw_only", False)
    for stmt in cls.body:
        if (isinstance(stmt, ast.Pass) or isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)):
            continue
        if (isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not stmt.name.startswith("__") and not stmt.decorator_list):
            continue
        if (not isinstance(stmt, ast.AnnAssign) or not stmt.simple or not isinstance(stmt.target, ast.Name)
                or not isinstance(stmt.annotation, ast.Name)
                or stmt.annotation.id not in {"bool", "bytes", "complex", "float", "int", "str"}
                or counts[stmt.annotation.id]):
            return None
        name = stmt.target.id
        if name in seen or name in methods or name.startswith("__"):
            return None
        if stmt.value is not None and _literal_default_source(stmt.value) is None:
            return None
        if not kw_only and defaults and stmt.value is None:
            return None
        seen.add(name)
        fields.append(ast.arg(arg=name, annotation=stmt.annotation))
        if kw_only or stmt.value is not None:
            defaults.append(stmt.value)
    return ast.arguments(posonlyargs=[], args=[] if kw_only else fields, vararg=None,
                         kwonlyargs=fields if kw_only else [], kw_defaults=defaults if kw_only else [],
                         kwarg=None, defaults=[] if kw_only else defaults)


@lru_cache(maxsize=64)
def _python_class_info(source, class_name):
    tree = _python_tree(source) if source else None
    if tree is None:
        return None
    counts = python_bindings(tree)
    if counts[class_name] != 1 or counts["*"]:
        return None
    cls = next((node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name), None)
    if cls is None or cls.keywords:
        return None
    dataclass = _python_dataclass_options(tree, cls, counts) if cls.decorator_list else None
    if cls.decorator_list and (dataclass is None or cls.bases):
        return None
    # Fail open on inheritance (only allow no bases or explicit `object`).
    if any(not (isinstance(base, ast.Name) and base.id == "object") for base in cls.bases):
        return None
    # Fail open on monkey-patching `Foo.x = ...` or `setattr(Foo, ...)` in module.
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del))
                and isinstance(node.value, ast.Name) and node.value.id == class_name):
            return None
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "setattr"
                and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id == class_name):
            return None
    methods = {}
    class_attrs = set()
    self_attrs = set()
    for stmt in cls.body:
        if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.Match)) or type(stmt).__name__ == "TryStar":
            return None
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if stmt.name in ("__new__", "__getattr__", "__getattribute__", "__init_subclass__"):
                return None
            kind = _python_method_kind(stmt)
            methods.setdefault(stmt.name, []).append((stmt, kind))
            receiver = None
            if kind in ("instance", "classmethod"):
                pos = (*stmt.args.posonlyargs, *stmt.args.args)
                if pos:
                    receiver = pos[0].arg
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "setattr":
                    return None
                if (receiver and isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Store)
                        and isinstance(sub.value, ast.Name) and sub.value.id == receiver):
                    self_attrs.add(sub.attr)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    class_attrs.add(tgt.id)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            class_attrs.add(stmt.target.id)
    return {
        "cls": cls,
        "methods": methods,
        "class_attrs": class_attrs,
        "self_attrs": self_attrs,
        "dataclass": dataclass,
    }


@lru_cache(maxsize=32)
def _python_signature(source, path, symbol, claim):
    tree = _python_tree(source) if source else None
    if tree is None:
        return None
    if "." in symbol:
        class_name, _, method_name = symbol.partition(".")
        if "." in method_name or (method_name.startswith("__") and method_name.endswith("__")):
            return None
        info = _python_class_info(source, class_name)
        if (info is None or method_name not in info["methods"]
                or method_name in info["self_attrs"] or method_name in info["class_attrs"]):
            return None
        entries = info["methods"][method_name]
        if len(entries) != 1:
            return None
        fn, kind = entries[0]
        if kind not in ("instance", "classmethod", "staticmethod"):
            return None
        eff_args = fn.args if kind == "staticmethod" else _python_strip_first_positional(fn.args)
        if eff_args is None:
            return None
        try:
            surfaces = extract_py_contract_surfaces(source, focus_symbol=symbol)
            if claim is not None and not any(
                surface["symbol"] == symbol and "py_contract: " + format_py_contract_claim(path, surface) == claim
                for surface in surfaces
            ):
                return None
            match = next((s for s in surfaces if s["kind"] == "function" and s["symbol"] == symbol), None)
            return_keys = tuple(match.get("return_keys") or ()) if match else ()
            non_void = _python_fn_has_value_return(fn)
            return f"{symbol}({ast.unparse(eff_args)})", eff_args, return_keys, non_void
        except RecursionError:
            return None

    counts = python_bindings(tree)
    if counts[symbol] != 1 or counts["*"]:
        return None
    fn = next((node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name == symbol), None)
    if fn is not None:
        decorator = _python_function_decorator(tree, fn, counts)
        if decorator is None:
            return None
        try:
            surfaces = extract_py_contract_surfaces(source, focus_symbol=symbol)
            if claim is not None and not any(
                surface["symbol"] == symbol and "py_contract: " + format_py_contract_claim(path, surface) == claim
                for surface in surfaces
            ):
                return None
            match = next((s for s in surfaces if s["kind"] == "function" and s["symbol"] == symbol), None)
            return_keys = tuple(match.get("return_keys") or ()) if match else ()
            non_void = _python_fn_has_value_return(fn)
            if decorator in {"contextmanager", "asynccontextmanager"}:
                return_keys, non_void = (), False
            return f"{symbol}({ast.unparse(fn.args)})", fn.args, return_keys, non_void
        except RecursionError:
            return None

    info = _python_class_info(source, symbol)
    if info is None:
        return None
    if "__init__" in info["methods"]:
        entries = info["methods"]["__init__"]
        if len(entries) != 1:
            return None
        init_fn, kind = entries[0]
        if kind != "instance" or not isinstance(init_fn, ast.FunctionDef):
            return None
        eff_args = _python_strip_first_positional(init_fn.args)
        if eff_args is None:
            return None
    elif "__init__" in info["class_attrs"]:
        return None
    elif info["dataclass"] is not None and info["dataclass"].get("init", True):
        eff_args = _python_dataclass_arguments(info["cls"], info["dataclass"], counts)
        if eff_args is None:
            return None
    else:
        eff_args = ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[])
    try:
        if claim is not None:
            surfaces = extract_py_contract_surfaces(source, focus_symbol=f"{symbol}.__init__")
            surfaces += extract_py_contract_surfaces(source, focus_symbol=symbol)
            if not any(
                surface["symbol"] in (symbol, f"{symbol}.__init__")
                and "py_contract: " + format_py_contract_claim(path, surface) == claim
                for surface in surfaces
            ):
                return None
        return f"{symbol}({ast.unparse(eff_args)})", eff_args, (), False
    except RecursionError:
        return None


def _python_fn_has_value_return(fn):
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Return) and node.value is not None:
            return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def _literal_default_source(node):
    """Return canonical source for scalar literals and the empty tuple."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float, bool, str, bytes, type(None)):
        return ast.unparse(node)
    if isinstance(node, ast.Tuple) and not node.elts:
        return "()"
    if (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and type(node.operand.value) in (int, float)):
        return ast.unparse(node)
    return None


def python_signature_delta(old_source, landed_source, path, symbol):
    """Diff old -> landed Python function arguments for mechanical splicing and repair prompts."""
    old_contract = _python_signature(old_source, path, symbol, None)
    landed_contract = _python_signature(landed_source, path, symbol, None)
    if old_contract is None or landed_contract is None:
        return None
    old_sig, old_args, _, _ = old_contract
    landed_sig, landed_args, _, _ = landed_contract
    if old_sig == landed_sig:
        return None

    old_pos = [a.arg for a in (*old_args.posonlyargs, *old_args.args)]
    old_defaults = {}
    for name, default in zip(old_pos[len(old_pos) - len(old_args.defaults):], old_args.defaults):
        old_defaults[name] = default
    for arg, default in zip(old_args.kwonlyargs, old_args.kw_defaults):
        if default is not None:
            old_defaults[arg.arg] = default

    landed_pos = [a.arg for a in (*landed_args.posonlyargs, *landed_args.args)]
    landed_kwonly = [a.arg for a in landed_args.kwonlyargs]
    landed_kwonly_set = set(landed_kwonly)
    landed_required_pos = landed_pos[:len(landed_pos) - len(landed_args.defaults)]
    landed_required_kw = [a.arg for a, d in zip(landed_args.kwonlyargs, landed_args.kw_defaults) if d is None]
    landed_required = set(landed_required_pos) | set(landed_required_kw)

    removed_defaults = {}
    for name in sorted(landed_required):
        if name in old_defaults:
            lit = _literal_default_source(old_defaults[name])
            if lit is not None:
                removed_defaults[name] = lit

    promoted_kwonly = {}
    for idx, name in enumerate(old_pos):
        if (idx >= len(landed_pos) and name in landed_kwonly_set
                and all(old_pos[j] == landed_pos[j] for j in range(len(landed_pos)))):
            promoted_kwonly[idx] = name

    return {
        "old_signature": old_sig,
        "landed_signature": landed_sig,
        "signature_delta": f"{old_sig} -> {landed_sig}",
        "removed_defaults": removed_defaults,
        "promoted_kwonly": promoted_kwonly,
        "landed_positional": landed_pos,
        "landed_posonly_count": len(landed_args.posonlyargs),
        "landed_required_pos": landed_required_pos,
        "landed_required_kw": landed_required_kw,
        "landed_named": sorted({a.arg for a in (*landed_args.args, *landed_args.kwonlyargs)}),
        "landed_has_vararg": landed_args.vararg is not None,
        "landed_has_kwarg": landed_args.kwarg is not None,
    }


def resolved_python_call_nodes(path, source, repo_or_files, *, tree=None, filter_landed=True):
    """Yield (target_path, symbol, ast.Call) for unambiguous repo-local Python calls."""
    if tree is None:
        tree = _python_tree(source) if source is not None and len(source) <= 512_000 else None
    if tree is None:
        return []
    files = repo_or_files if hasattr(repo_or_files, "read_source") else _WorktreeFiles(repo_or_files)
    return list(_python_resolved_call_nodes(path, tree, files, landed=True, filter_landed=filter_landed))


def _python_missing_method_detail(source, path, symbol):
    if "." not in symbol:
        return None
    class_name, _, method_name = symbol.partition(".")
    if "." in method_name or (method_name.startswith("__") and method_name.endswith("__")):
        return None
    info = _python_class_info(source, class_name)
    if (info is None or method_name in info["methods"]
            or method_name in info["class_attrs"] or method_name in info["self_attrs"]):
        return None
    defined = sorted(m for m in info["methods"] if not (m.startswith("__") and m.endswith("__")))
    return (f"class {class_name} ({path}): method '{method_name}' does not exist "
            f"(defined methods: {', '.join(defined) or 'none'}).")


def _python_missing_top_level_detail(source, path, symbol):
    if "." in symbol or not symbol.isidentifier() or (symbol.startswith("__") and symbol.endswith("__")):
        return None
    tree = _python_tree(source) if source else None
    if tree is None:
        return None
    counts = python_bindings(tree)
    if counts[symbol] > 0 or counts["*"] or counts["__getattr__"]:
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("globals", "setattr"):
            return None
    defined = sorted(
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not (node.name.startswith("__") and node.name.endswith("__"))
    )
    return (f"function '{symbol}' ({path}) does not exist "
            f"(defined functions: {', '.join(defined) or 'none'}).")


def python_mismatch(source, path, symbol, claim, shape):
    if (len(shape) != 2 or type(shape[0]) is not int or not 0 <= shape[0] <= 32
            or not isinstance(shape[1], (tuple, list)) or len(shape[1]) > 32
            or not all(isinstance(kw, str) and len(kw) <= 128 and kw.isidentifier() for kw in shape[1])):
        return None
    if (contract := _python_signature(source, path, symbol, claim)) is None:
        if claim is not None:
            return None
        return (_python_missing_method_detail(source, path, symbol) if "." in symbol
                else _python_missing_top_level_detail(source, path, symbol))
    signature, args, _, _ = contract
    count, keywords = shape
    positional = [arg.arg for arg in (*args.posonlyargs, *args.args)]
    named = {arg.arg for arg in (*args.args, *args.kwonlyargs)}
    required_pos = positional[:len(positional) - len(args.defaults)]
    required_kw = {arg.arg for arg, default in zip(args.kwonlyargs, args.kw_defaults) if default is None}
    supplied = set(keywords)
    missing = required_kw - supplied
    missing.update(name for i, name in enumerate(required_pos) if i >= count
                   and (i < len(args.posonlyargs) or name not in supplied))
    duplicate = supplied.intersection(positional[len(args.posonlyargs):count])
    unknown = supplied - named if args.kwarg is None else set()
    details = []
    if count > len(positional) and args.vararg is None:
        details.append(f"expected at most {len(positional)} positional arguments, got {count}")
    for label, names in (("missing required arguments", missing), ("unrecognized keywords", unknown),
                         ("multiple values for arguments", duplicate)):
        if names:
            details.append(f"{label}: {', '.join(sorted(names))}")
    return f"{signature} ({path}): {'; '.join(details)}." if details else None


_JS_SCALAR_OPS_1 = frozenset({"+", "-", "*", "/", "%", "<", ">"})
_JS_SCALAR_OPS_2 = frozenset({"+=", "-=", "*=", "/=", "%=", "<=", ">=", "==", "!=", "**"})
_JS_SCALAR_OPS_3 = frozenset({"===", "!==", "**="})


def _js_token_is_scalar_use(tokens, idx, end_idx):
    prev = tokens[idx - 1] if idx > 0 else ""
    prev2 = "".join(tokens[idx - 2:idx]) if idx >= 2 else ""
    prev3 = "".join(tokens[idx - 3:idx]) if idx >= 3 else ""
    nxt = tokens[end_idx + 1] if end_idx + 1 < len(tokens) else ""
    nxt2 = "".join(tokens[end_idx + 1:end_idx + 3]) if end_idx + 2 < len(tokens) else ""
    if nxt in (".", "[") or nxt2 == "?.":
        return False
    if prev3 in _JS_SCALAR_OPS_3 or prev2 in _JS_SCALAR_OPS_2 or prev in _JS_SCALAR_OPS_1:
        return True
    if nxt in _JS_SCALAR_OPS_1 or nxt2 in _JS_SCALAR_OPS_2:
        return True
    return False


def _js_enclosing_block_end(tokens, pairs, idx):
    best = len(tokens)
    for open_i, close_i in pairs.items():
        if tokens[open_i] == "{" and open_i < idx < close_i and close_i < best:
            best = close_i
    return best


def _js_return_shape_mismatches(reader_path, reader_source, files, target, symbol,
                                landed_sig, old_keys, landed_keys, scalar_to_object, dropped_keys):
    if not reader_source or len(reader_source) > 512_000:
        return []
    line_breaks = set()
    tokens, verified = js_structural_tokens(reader_source, reader_path, line_breaks=line_breaks)
    typescript = is_typescript(reader_path)
    if tokens is None:
        return []
    pairs = _pairs(tokens)
    resolve = lru_cache(maxsize=128)(lambda spec, name: _js_resolved_binding(reader_path, spec, name, files))
    details = []
    for spec, name, _, idx in _js_named_calls(
        reader_source, tokens=tokens, typescript=typescript, line_breaks=line_breaks, with_index=True,
        verified=verified,
    ):
        if resolve(spec, name) != (target, symbol):
            continue
        close_paren = pairs[idx + 1]
        prev = tokens[idx - 1] if idx > 0 else ""
        nxt = tokens[close_paren + 1] if close_paren + 1 < len(tokens) else ""
        nxt2 = "".join(tokens[close_paren + 1:close_paren + 3]) if close_paren + 2 < len(tokens) else ""
        # Pass-through `return fn(...)` fails open to guarantee 0 clean-caller FPs.
        if prev == "return" and nxt in ("", ";", "}"):
            continue
        # Immediate property / bracket access: fn(...).prop or fn(...)['prop']
        if nxt == "." and close_paren + 2 < len(tokens):
            prop = tokens[close_paren + 2]
            if prop in dropped_keys:
                details.append(
                    f"{landed_sig} ({target}) return shape dropped key '{prop}' "
                    f"(now returns keys: {', '.join(landed_keys) or 'scalar'})."
                )
            continue
        if nxt2 == "?." and close_paren + 3 < len(tokens):
            prop = tokens[close_paren + 3]
            if prop in dropped_keys:
                details.append(
                    f"{landed_sig} ({target}) return shape dropped key '{prop}' "
                    f"(now returns keys: {', '.join(landed_keys) or 'scalar'})."
                )
            continue
        if nxt == "[" and (close_paren + 1) in pairs:
            key_tok = tokens[close_paren + 2] if close_paren + 2 < pairs[close_paren + 1] else ""
            if (key := _js_key(key_tok)) is not None and key in dropped_keys:
                details.append(
                    f"{landed_sig} ({target}) return shape dropped key '{key}' "
                    f"(now returns keys: {', '.join(landed_keys) or 'scalar'})."
                )
            continue
        # Direct scalar operator use on call result: e.g., hp -= playerHit(...)
        if scalar_to_object and _js_token_is_scalar_use(tokens, idx, close_paren):
            details.append(
                f"{landed_sig} ({target}) now returns object with keys [{', '.join(landed_keys)}] "
                f"instead of a scalar; read a return property (e.g. .{landed_keys[0]})."
            )
            continue
        # Single-scope binding: const { a } = fn(...) or const r = fn(...)
        if prev == "=" and idx >= 3:
            # Destructuring: const { a, b } = fn(...)
            if tokens[idx - 2] == "}":
                open_brace = next((o for o, c in pairs.items() if c == idx - 2 and tokens[o] == "{"), None)
                if open_brace is not None and open_brace >= 1 and tokens[open_brace - 1] in ("const", "let", "var"):
                    destructured = _js_fields(tokens[open_brace:idx - 1], pattern=True)
                    if destructured:
                        missing = sorted(destructured & dropped_keys)
                        if missing:
                            details.append(
                                f"{landed_sig} ({target}) return shape dropped destructured keys: "
                                f"{', '.join(missing)} (now returns keys: {', '.join(landed_keys) or 'scalar'})."
                            )
                continue
            # Simple variable: const r = fn(...)
            var_name = tokens[idx - 2]
            if tokens[idx - 3] in ("const", "let", "var") and _NAME.fullmatch(var_name):
                block_end = _js_enclosing_block_end(tokens, pairs, idx)
                j = close_paren + 1
                while j < block_end:
                    if tokens[j] in ("function", "=>"):
                        sub = j + 1
                        if tokens[j] == "function":
                            while sub < block_end and tokens[sub] not in ("(", "{", ";"):
                                sub += 1
                            sub = pairs.get(sub, sub) + 1
                        if tokens[sub:sub + 1] == ["{"]:
                            j = pairs.get(sub, sub) + 1
                            continue
                    if tokens[j] == var_name and (j == 0 or tokens[j - 1] not in (".", "#")):
                        if j > 0 and tokens[j - 1] in ("const", "let", "var"):
                            break
                        jnxt = tokens[j + 1] if j + 1 < block_end else ""
                        if jnxt == "=" and tokens[j + 2:j + 3] != ["="]:
                            break
                        if jnxt == "." and j + 2 < block_end:
                            if tokens[j + 2] in dropped_keys:
                                details.append(
                                    f"{landed_sig} ({target}) return shape dropped key '{tokens[j + 2]}' "
                                    f"(now returns keys: {', '.join(landed_keys) or 'scalar'})."
                                )
                                break
                        elif scalar_to_object and _js_token_is_scalar_use(tokens, j, j):
                            details.append(
                                f"{landed_sig} ({target}) now returns object with keys [{', '.join(landed_keys)}] "
                                f"instead of a scalar; read a return property on '{var_name}' (e.g. .{landed_keys[0]})."
                            )
                            break
                    j += 1
    return details


def _python_is_scalar_only_use(parent):
    if isinstance(parent, (ast.BinOp, ast.AugAssign)):
        return not isinstance(parent.op, ast.BitOr)
    if isinstance(parent, ast.Compare):
        return any(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in parent.ops)
    if isinstance(parent, ast.UnaryOp):
        return isinstance(parent.op, (ast.UAdd, ast.USub, ast.Invert))
    return False


def _python_return_shape_mismatches(reader_path, reader_source, files, target, symbol,
                                    landed_sig, old_keys, landed_keys, scalar_to_object, dropped_keys):
    tree = _python_tree(reader_source) if reader_source and len(reader_source) <= 512_000 else None
    if tree is None:
        return []
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    details = []
    for call_target, call_symbol, call in resolved_python_call_nodes(reader_path, reader_source, files, tree=tree):
        if call_target != target or call_symbol != symbol:
            continue
        parent = parents.get(call)
        # Fail-open on pass-through `return fn(...)`.
        if isinstance(parent, ast.Return) and parent.value is call:
            continue
        if (isinstance(parent, ast.Subscript) and parent.value is call
                and isinstance(parent.ctx, ast.Load)
                and isinstance(parent.slice, ast.Constant) and isinstance(parent.slice.value, str)):
            if parent.slice.value in dropped_keys:
                details.append(
                    f"{landed_sig} ({target}) return shape dropped key {parent.slice.value!r} "
                    f"(now returns keys: {', '.join(landed_keys) or 'scalar'})."
                )
            continue
        if (isinstance(parent, ast.Attribute) and parent.value is call and parent.attr == "get"):
            gp = parents.get(parent)
            if (isinstance(gp, ast.Call) and gp.func is parent and gp.args
                    and isinstance(gp.args[0], ast.Constant) and isinstance(gp.args[0].value, str)):
                if gp.args[0].value in dropped_keys:
                    details.append(
                        f"{landed_sig} ({target}) return shape dropped key {gp.args[0].value!r} "
                        f"(now returns keys: {', '.join(landed_keys) or 'scalar'})."
                    )
                continue
        if scalar_to_object and _python_is_scalar_only_use(parent):
            details.append(
                f"{landed_sig} ({target}) now returns dict with keys [{', '.join(landed_keys)}] "
                f"instead of a scalar; read a return key (e.g. [{landed_keys[0]!r}])."
            )
            continue
        if (isinstance(parent, ast.Assign) and parent.value is call
                and len(parent.targets) == 1 and isinstance(parent.targets[0], ast.Name)):
            var = parent.targets[0].id
            container = parents.get(parent)
            body = getattr(container, "body", None)
            if isinstance(body, list) and parent in body:
                idx = body.index(parent)
                for stmt in body[idx + 1:]:
                    if var in _python_scope_writes(stmt)[0]:
                        break
                    for node in ast.walk(stmt):
                        if not isinstance(node, ast.Name) or node.id != var or not isinstance(node.ctx, ast.Load):
                            continue
                        np = parents.get(node)
                        if (isinstance(np, ast.Subscript) and np.value is node
                                and isinstance(np.ctx, ast.Load)
                                and isinstance(np.slice, ast.Constant) and isinstance(np.slice.value, str)):
                            if np.slice.value in dropped_keys:
                                details.append(
                                    f"{landed_sig} ({target}) return shape dropped key {np.slice.value!r} "
                                    f"(now returns keys: {', '.join(landed_keys) or 'scalar'})."
                                )
                                break
                        elif scalar_to_object and _python_is_scalar_only_use(np):
                            details.append(
                                f"{landed_sig} ({target}) now returns dict with keys [{', '.join(landed_keys)}] "
                                f"instead of a scalar; read a return key on '{var}' (e.g. [{landed_keys[0]!r}])."
                            )
                            break
    return details


def _shim_provider_origins(sources, head_files, origins=()):
    """Map newly added or moved providers back to a unique modified pure re-export shim at head."""
    origin_map = dict(origins)
    candidates = {}
    for shim_path, (old_shim, landed_shim) in sources.items():
        if not old_shim or not landed_shim or old_shim == landed_shim:
            continue
        targets = set()
        if shim_path.endswith(".py"):
            tree, counts = _python_module_bindings(landed_shim)
            if tree is None or counts["*"] or counts["__getattr__"]:
                continue
            pure = True
            for stmt in tree.body:
                if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    continue
                if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str)):
                    continue
                if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                        and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == "__all__"
                        and isinstance(stmt.value, (ast.List, ast.Tuple))
                        and all(isinstance(el, ast.Constant) and isinstance(el.value, str) for el in stmt.value.elts)):
                    continue
                pure = False
                break
            if not pure:
                continue
            targets = {
                t for stmt in tree.body if isinstance(stmt, ast.ImportFrom)
                if (t := _python_import_target(shim_path, stmt, head_files, landed=True))
            }
        elif is_structural_js(shim_path):
            exports = _js_module_exports(landed_shim, shim_path)
            if exports is None:
                continue
            _, _, _, named, stars, own, pure, _ = exports
            if not pure or own:
                continue
            specs = [spec for _, _, spec in named] + list(stars)
            targets = {
                t for spec in specs for t in js_targets((spec,), head_files, shim_path, structural=True)
                if is_structural_js(t)
            }
        for target in targets:
            if (target != shim_path and target in sources and sources[target][1]
                    and (not sources[target][0] or origin_map.get(target) == shim_path)):
                candidates.setdefault(target, set()).add(shim_path)
    return {target: next(iter(shims)) for target, shims in candidates.items() if len(shims) == 1}


def reconcile_landed_contracts(repo, base, head, *, repaired_callers=()):
    """Report new call-shape and return-shape mismatches against providers landed in the wave."""
    if not base or not head or base == head:
        return []
    graph = GitImportGraph(repo)
    origins = {
        path: previous for path, previous in graph.changed_path_origins(base, head).items()
        if is_structural_js(path) or path.endswith(".py")
    }
    for caller in repaired_callers:
        origins.setdefault(caller, caller)
    sources = {
        path: (graph.source(base, previous), graph.source(head, path))
        for path, previous in origins.items()
    }
    landed_paths = {previous: path for path, previous in origins.items()}
    head_files = _TreeFiles(graph._tree, head, read_source=lambda target: graph.source(head, target))
    shim_origins = _shim_provider_origins(sources, head_files, origins)
    for target, shim_path in shim_origins.items():
        sources[target] = (sources[shim_path][0], sources[target][1])
        landed_paths[shim_path] = target
    moved_old_to_new = {
        previous: path for path, previous in origins.items()
        if previous != path and sources[path][1] and previous not in head_files
    }
    provider_origins = {**shim_origins, **{path: old for old, path in moved_old_to_new.items()}}
    providers = {path for path, (old, landed) in sources.items() if old != landed and landed}
    pristine_readers = graph.structural_readers(head, providers) - origins.keys()
    moved_files = _MovedTreeFiles(head_files, moved_old_to_new) if moved_old_to_new else None
    if moved_old_to_new:
        pristine_readers |= {
            reader for reader in graph.structural_readers(base, set(moved_old_to_new))
            if reader not in origins and reader in head_files
        }
    catches = set()
    deltas = {}
    for reader in origins.keys() | pristine_readers:
        pristine = reader in pristine_readers
        previous = origins.get(reader, reader)
        if pristine:
            before = after = graph.source(head, reader)
        else:
            before, after = sources[reader]
        if not after or (not pristine and previous == reader and before == after and reader not in repaired_callers):
            continue
        js = is_structural_js(reader)
        if not js and not reader.endswith(".py"):
            continue
        check = js_mismatch if js else python_mismatch
        options = {"landed_call": True} if js else {}
        baseline = set()
        old_calls = set()
        if is_structural_js(previous) if js else previous.endswith(".py"):
            for old_target, symbol, *shape in graph.structural_calls(base, previous):
                target = landed_paths.get(old_target)
                if not target or target == reader:
                    continue
                args = shape[0] if js else shape
                if pristine:
                    old_calls.add((target, symbol, tuple(shape)))
                if detail := check(sources[target][0], target, symbol, None, args, **options):
                    baseline.add((target, symbol, detail))
        seen_return_pairs = set()
        for target, symbol, *shape in graph.structural_calls(head, reader):
            if target == reader or target not in providers:
                continue
            if pristine and (target, symbol, tuple(shape)) not in old_calls:
                continue
            old, landed = sources[target]
            if not (is_structural_js(target) if js else target.endswith(".py")):
                continue
            args = shape[0] if js else shape
            pair = (target, symbol)
            if js and pair not in deltas:
                deltas[pair] = js_signature_delta(old, landed, target, symbol)
            delta = deltas.get(pair)
            removed = {"removed_defaults": delta["removed_defaults"]} if js and delta and not is_typescript(target) else {}
            detail = check(landed, target, symbol, None, args, **options, **removed)
            if detail and (target, symbol, check(old, target, symbol, None, args, **options)) not in baseline:
                catches.add((reader, target, symbol, detail, False, ""))
                if not js and (target, symbol) not in deltas:
                    if delta := python_signature_delta(old, landed, target, symbol):
                        deltas[(target, symbol)] = delta
            if (target, symbol) not in seen_return_pairs:
                seen_return_pairs.add((target, symbol))
                if js:
                    old_ret = _js_return_shape(old, target, symbol)
                    landed_ret = _js_return_shape(landed, target, symbol)
                else:
                    old_c = _python_signature(old, target, symbol, None)
                    landed_c = _python_signature(landed, target, symbol, None)
                    old_ret = (old_c[0], old_c[2], old_c[3]) if old_c else None
                    landed_ret = (landed_c[0], landed_c[2], landed_c[3]) if landed_c else None
                if old_ret is not None and landed_ret is not None:
                    _, old_keys, old_non_void = old_ret
                    landed_sig, landed_keys, landed_non_void = landed_ret
                    scalar_to_object = bool(old_non_void and not old_keys and landed_keys)
                    dropped_keys = set(old_keys) - set(landed_keys) if (old_keys and landed_keys) else set()
                    if scalar_to_object or dropped_keys:
                        ret_check = _js_return_shape_mismatches if js else _python_return_shape_mismatches
                        for ret_detail in ret_check(
                            reader, after, head_files, target, symbol,
                            landed_sig, old_keys, landed_keys, scalar_to_object, dropped_keys,
                        ):
                            catches.add((reader, target, symbol, ret_detail, True, ""))
        if moved_files is not None:
            moved_calls = (
                _js_file_structural_calls(reader, after, moved_files)
                if js else _python_named_calls(reader, after, moved_files, landed=True)
            )
            for old_target, symbol, *shape in dict.fromkeys(moved_calls):
                if old_target not in moved_old_to_new:
                    continue
                target = moved_old_to_new[old_target]
                if target == reader or not (is_structural_js(target) if js else target.endswith(".py")):
                    continue
                old, landed = sources[target]
                args = shape[0] if js else shape
                pair = (target, symbol)
                if old != landed and pair not in deltas:
                    delta = (js_signature_delta if js else python_signature_delta)(old, landed, target, symbol)
                    if delta:
                        deltas[pair] = delta
                delta = deltas.get(pair)
                removed = (
                    {"removed_defaults": delta["removed_defaults"]}
                    if js and delta and not is_typescript(target) else {}
                )
                sig_detail = check(landed, target, symbol, None, args, **options, **removed)
                move_detail = (
                    f"module moved from {old_target} to {target}; {sig_detail}"
                    if sig_detail else f"module moved from {old_target} to {target}; update import for {symbol}."
                )
                catches.add((reader, target, symbol, move_detail, False, old_target))
    out = []
    for reader, target, symbol, detail, is_return_shape, moved_from in sorted(catches):
        entry = {
            "caller": reader,
            "provider": target,
            "symbol": symbol,
            "detail": "PY_CONTRACT " + detail if reader.endswith(".py") else detail,
        }
        if moved_from:
            entry["moved_from"] = moved_from
        if target in provider_origins:
            entry["provider_origin"] = provider_origins[target]
        if not is_return_shape and (delta := deltas.get((target, symbol))):
            entry["signature_delta"] = delta["signature_delta"]
            entry["delta"] = delta
        out.append(entry)
    return out
