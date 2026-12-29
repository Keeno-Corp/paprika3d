"""Resolve repository-local source imports without importing the source."""

from __future__ import annotations

import ast
from collections import Counter, OrderedDict, deque
from functools import lru_cache
from itertools import islice
import os
from pathlib import PurePosixPath
import posixpath
import re
import subprocess
from textwrap import dedent
import threading
import weakref

from swarm_coordinator.js_contract import (
    JS_IDENTIFIER, JS_SUFFIXES, _pairs, _segments, js_structural_tokens, js_tokens,
)
from swarm_coordinator.ts_extractor import (
    find_tsconfig_for_importer,
    resolve_ts_import_specifier,
)

_SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".mjs", ".cjs", ".go", ".h", ".c", ".cc", ".cpp"}
_CYCLE_MAX_DEPTH = 8
_STRUCTURAL_IMPORT_HOPS = 9  # Eight re-export barrels plus the terminal provider.
_JS_NAME = re.compile(JS_IDENTIFIER)
_JS_BINDING_ASSIGNMENTS = {"=", "+=", "-=", "*=", "/=", "%=", "**=", "&=", "|=", "^=",
                           "<<=", ">>=", ">>>=", "&&=", "||=", "??="}


def is_typescript(path):
    return path.endswith((".ts", ".tsx", ".mts", ".cts")) and not path.endswith((".d.ts", ".d.mts", ".d.cts"))


def is_structural_js(path):
    return path.endswith((".js", ".mjs")) or is_typescript(path)


def _safe_path(path):
    return bool(path and not path.startswith("/") and "\\" not in path
                and not any(part in {"", ".", ".."} for part in path.split("/")))


@lru_cache(maxsize=512)
def _python_tree(source):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None


def _from_module(node, path):
    parent = PurePosixPath(path).parent
    for _ in range(max(node.level - 1, 0)):
        parent = parent.parent
    prefix = str(parent) if node.level else ""
    return posixpath.join(prefix, (node.module or "").replace(".", "/"))


def _python_modules(nodes, path):
    for node in nodes:
        if isinstance(node, ast.Import):
            yield from (alias.name.replace(".", "/") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _from_module(node, path)
            if node.module:
                yield module
            yield from (posixpath.join(module, alias.name) for alias in node.names)


def _python_runtime_nodes(tree):
    pending = [tree]
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(node, ast.If):
            test = node.test
            if ((isinstance(test, ast.Name) and test.id == "TYPE_CHECKING")
                    or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
                        and isinstance(test.value, ast.Name) and test.value.id == "typing")):
                pending.extend(node.orelse)
                continue
        pending.extend(ast.iter_child_nodes(node))


def _qualified_attribute(node):
    parts, length = [], 0
    while isinstance(node, ast.Attribute):
        length += len(node.attr) + 1
        if length > 128:
            return None
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join((node.id, *reversed(parts)))
    return None


def python_evidence(path, *sources, full_write=False):
    modules, references, parsed = {}, {}, False
    for source in sources:
        if source is None or len(source) > 512_000:
            continue
        tree = _python_tree(source)
        if tree is None and not full_write:
            tree = _python_tree(dedent(source))
        if tree is None:
            continue
        parsed = True
        modules.update(dict.fromkeys(_python_modules(ast.walk(tree), path)))
        bound = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                bound.update(alias.asname or alias.name.partition(".")[0] for alias in node.names)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bound.add(node.id)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in bound:
                references[node.id] = None
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                if reference := _qualified_attribute(node):
                    references[reference] = None
                elif isinstance(node.value, ast.Call):
                    fn = node.value.func
                    base = _qualified_attribute(fn) if isinstance(fn, ast.Attribute) else (
                        fn.id if isinstance(fn, ast.Name) else None
                    )
                    if base:
                        references[f"{base}.{node.attr}"] = None
            elif isinstance(node, ast.ImportFrom) and node.module:
                module = posixpath.normpath(_from_module(node, path)).replace("/", ".")
                references.update(dict.fromkeys(module + "." + alias.name for alias in node.names))
    evidence = {"modules": _bounded_identifiers(modules), "references": _bounded_identifiers(references)}
    if full_write and parsed:
        evidence["replaces_file"] = True
    return evidence


def _bounded_identifiers(values):
    return list(islice((value for value in values if len(value) <= 128), 512))


def _js_imports(tokens, *, runtime_only=False, structural=False, include_aliases=False):
    for i, token in enumerate(tokens):
        if token not in ("import", "export", "require") or (i and tokens[i - 1] == "."):
            continue
        j = i + 1
        if j >= len(tokens):
            continue
        clause = ()
        if tokens[j] == "(" and token in ("import", "require"):
            j += 1
        elif not (token == "import" and tokens[j].startswith(("'", '"'))):
            if token == "require" or (token == "export" and tokens[j] not in ("*", "{", "type")):
                continue
            if runtime_only and tokens[j] == "type" and tokens[j + 1:j + 2] != ["from"]:
                continue
            start = j
            while j < len(tokens) and (_JS_NAME.fullmatch(tokens[j]) or tokens[j] in ("*", ",", "{", "}")):
                if tokens[j] == "from" and tokens[j + 1:j + 2] and tokens[j + 1].startswith(("'", '"')):
                    break
                if tokens[j] in ("import", "export", "const", "function"):
                    break
                j += 1
            if tokens[j:j + 1] != ["from"]:
                continue
            clause = tokens[start:j]
            j += 1
        specifier = tokens[j] if j < len(tokens) else ""
        if specifier[:1] in ("'", '"') and specifier[-1:] == specifier[:1]:
            path = specifier[1:-1]
            if (
                path.startswith(("./", "../"))
                or (structural and path in (".", ".."))
                or (include_aliases and path and not path.startswith(("http:", "https:", "node:", "data:")))
            ):
                yield path, clause if token == "import" else ()


def js_evidence(path, *sources, full_write=False):
    modules, references, parsed = {}, {}, False
    for source in sources:
        if source is None or len(source) > 512_000:
            continue
        parsed = True
        tokens = js_tokens(source)
        namespaces = {}
        for specifier, clause in _js_imports(tokens):
            modules[specifier] = None
            if clause and _JS_NAME.fullmatch(clause[0]) and clause[0] != "type":
                references[f"{specifier}::default"] = None
            if "{" in clause and "}" in clause:
                named = clause[clause.index("{") + 1:clause.index("}")]
                for i, token in enumerate(named):
                    if _JS_NAME.fullmatch(token) and (i == 0 or named[i - 1] == ","):
                        references[token] = None
                        references[f"{specifier}::{token}"] = None
            if "*" in clause and len(clause) > clause.index("*") + 2:
                alias = clause[clause.index("*") + 2]
                namespaces[alias] = specifier
        for i, token in enumerate(tokens[:-1]):
            if not _JS_NAME.fullmatch(token):
                continue
            if tokens[i + 1] == "(" and (i == 0 or tokens[i - 1] not in ("function", "class")):
                references[token] = None
            if tokens[i + 1] == "." and i + 2 < len(tokens) and _JS_NAME.fullmatch(tokens[i + 2]):
                name = tokens[i + 2]
                references[token + "." + name] = None
                if token in namespaces:
                    references[f"{namespaces[token]}::{name}"] = None
    evidence = {"modules": _bounded_identifiers(modules), "references": _bounded_identifiers(references)}
    if full_write and parsed:
        evidence["replaces_file"] = True
    return evidence


def _js_shadow_ranges(tokens, pairs, bindings, *, visible_declaration=None, line_breaks=None, ternary_colons=None):
    shadows = {}
    scopes = []
    var_bodies = set()
    opaque_bodies = set()
    statement_bodies = set()
    class_bodies = set()
    object_bodies = set()
    opens = {end: start for start, end in pairs.items()}
    checking_writes = visible_declaration is not None
    pending_ternaries = Counter()
    annotation_colons = set()

    def record(start, end, name):
        if name in bindings:
            shadows.setdefault(name, []).append((start, end))

    def record_patterns(first, last, start, end):
        pending = [(first, last, False)]
        while pending:
            i, stop, properties = pending.pop()
            while i < stop:
                tok = tokens[i]
                if tok in (",", "..."):
                    i += 1
                    continue
                head = pairs.get(i, i) + 1
                if properties and head < stop and tokens[head] == ":":
                    i = head + 1
                    if i >= stop:
                        break
                    head = pairs.get(i, i) + 1
                    tok = tokens[i]
                if tok in ("{", "[") and i in pairs:
                    pending.append((i + 1, pairs[i], tok == "{"))
                else:
                    record(start, end, tok)
                i = head
                while i < stop and tokens[i] != ",":
                    i = pairs.get(i, i) + 1

    def expression_end(start, stop):
        while start < stop and tokens[start] not in (",", ";", "const", "let", "var", "export"):
            start = pairs.get(start, start) + 1
        return start

    def function_parameters(opening):
        head = opening - 1
        if head >= 0 and _JS_NAME.fullmatch(tokens[head]) and tokens[head] != "function":
            head -= 1
        if head >= 0 and tokens[head] == "*":
            head -= 1
        return (head >= 0 and tokens[head] == "function"
                and (head == 0 or tokens[head - 1] not in (".", "#")))

    def class_body(keyword):
        head = keyword + 1
        if head < len(tokens) and _JS_NAME.fullmatch(tokens[head]) and tokens[head] != "extends":
            head += 1
        if tokens[head:head + 1] == ["extends"]:
            head += 1
            if tokens[head:head + 1] == ["("] and head in pairs:
                head = pairs[head] + 1
            elif head < len(tokens) and _JS_NAME.fullmatch(tokens[head]) and tokens[head] not in ("class", "function"):
                head += 1
            else:
                return None
            while head < len(tokens):
                if tokens[head] in ("(", "[") and head in pairs:
                    head = pairs[head] + 1
                elif tokens[head] == "." and head + 1 < len(tokens) and _JS_NAME.fullmatch(tokens[head + 1]):
                    head += 2
                else:
                    break
        return head if tokens[head:head + 1] == ["{"] and head in pairs else None

    def method_parameters(opening, owner):
        is_class = owner in class_bodies
        if not is_class and owner not in object_bodies:
            return False
        head = opening - 1
        if tokens[head] == "]":
            head = opens.get(head, head)
        elif not (_JS_NAME.fullmatch(tokens[head]) or tokens[head][:1] in ("'", '"') or tokens[head][0].isdigit()):
            return False
        if head > owner and tokens[head - 1] == "#":
            head -= 1
        while head > owner and tokens[head - 1] in ("async", "get", "set", "static", "*"):
            head -= 1
        previous = tokens[head - 1] if head > owner else ""
        return head - 1 == owner or previous in ((";", "}") if is_class else (",",))

    for i, token in enumerate(tokens):
        while scopes and i >= pairs[scopes[-1]]:
            pending_ternaries.pop(scopes.pop(), None)
        owner = scopes[-1] if scopes else None
        previous = tokens[i - 1] if i else ""
        if ternary_colons is not None:
            if (token == "?" and previous != "?"
                    and tokens[i + 1:i + 2] not in (["?"], ["."], [":"], [")"], [","])):
                pending_ternaries[owner] += 1
            elif token == ":" and pending_ternaries[owner] and i not in annotation_colons:
                pending_ternaries[owner] -= 1
                ternary_colons.add(i)
        declared_class = class_body(i) if token == "class" and previous not in (".", "#") else None
        if declared_class is not None:
            class_bodies.add(declared_class)
        if token == "{" and i in pairs and i not in class_bodies and i not in var_bodies:
            if previous == "static" and owner in class_bodies:
                var_bodies.add(i)
            elif previous == "static" and checking_writes:
                opaque_bodies.add(i)
            elif (previous in ("=", "(", "[", "?")
                  or previous in (",", ":") and owner in object_bodies
                  or previous == "," and owner is not None and tokens[owner] in ("(", "[")
                  or previous == "return" and line_breaks is not None and i not in line_breaks):
                object_bodies.add(i)
        if token in ("{", "(", "[") and i in pairs:
            scopes.append(i)
        if token == "(" and i in pairs:
            end = pairs[i]
            tail = tokens[end + 1:end + 2]
            body = end + 1 + (tail == ["=>"])
            if ternary_colons is not None and tail == [":"]:
                type_end = _ts_type_end(tokens, pairs, body + 1, allow_union=True)
                after_type = tokens[type_end:type_end + 1]
                if (not pending_ternaries[owner] or function_parameters(i)
                        or method_parameters(i, owner) or after_type == ["=>"]):
                    annotation_colons.add(body)
                    tail = after_type
                    body = type_end + (tail == ["=>"])
                    if tail not in (["{"], ["=>"]):
                        record_patterns(i + 1, end, 0, len(tokens))
            limit = pairs.get(body) if tokens[body:body + 1] == ["{"] else None
            if tail == ["=>"]:
                if limit is not None:
                    var_bodies.add(body)
                elif not checking_writes:
                    limit = expression_end(body, pairs[owner] if owner is not None else len(tokens))
            elif limit is not None and body not in class_bodies:
                if method_parameters(i, owner) or function_parameters(i):
                    var_bodies.add(body)
                elif previous == "catch" and (try_body := opens.get(i - 2, 0)) and tokens[try_body - 1] == "try":
                    statement_bodies.add(body)
                elif (previous in ("if", "while", "for", "switch", "with")
                      or tokens[max(0, i - 2):i] == ["for", "await"]) and (
                          not checking_writes or owner is None or owner in var_bodies or owner in statement_bodies
                      ):
                    statement_bodies.add(body)
                    limit = None
                elif checking_writes:
                    opaque_bodies.add(body)
                    limit = None
                else:
                    var_bodies.add(body)
            else:
                limit = None
            if limit is not None:
                record_patterns(i + 1, end, i, limit)
        elif tokens[i + 1:i + 2] == ["=>"] and _JS_NAME.fullmatch(token):
            body = i + 2
            limit = pairs.get(body) if tokens[body:body + 1] == ["{"] else None
            if limit is not None:
                var_bodies.add(body)
            elif token in bindings and not checking_writes:
                limit = expression_end(body, pairs[scopes[-1]] if scopes else len(tokens))
            if limit is not None:
                record(i, limit, token)
        elif token in ("const", "let", "var") and tokens[i - 1] not in (".", "import", "as"):
            first = tokens[i + 1] if i + 1 < len(tokens) else ""
            if first not in ("[", "{") and not _JS_NAME.fullmatch(first):
                continue
            head = scopes[-1] if scopes else None
            if token != "var" and head is not None and tokens[head] == "(" and (
                tokens[max(0, head - 1):head] == ["for"] or tokens[max(0, head - 2):head] == ["for", "await"]
            ):
                body = pairs[head] + 1
                scope = head
                end = pairs[body] if tokens[body:body + 1] == ["{"] and body in pairs else pairs[head]
            else:
                if token == "var":
                    scope = next((j for j in reversed(scopes) if j in var_bodies or j in opaque_bodies), None)
                    if scope in opaque_bodies:
                        continue
                else:
                    scope = next((j for j in reversed(scopes) if tokens[j] == "{"), None)
                if checking_writes and scope is None:
                    continue
                end = pairs[scope] if scope is not None else len(tokens)
            j = i + 1
            while j < end and tokens[j] not in (
                ";", ")", "}", "of", "in", "const", "let", "var", "export", "return",
            ):
                j = pairs.get(j, j) + 1
            record_patterns(i + 1, j, scope or 0, end)
        elif (i != visible_declaration and token in ("function", "class")
              and tokens[i + 1:i + 2] and tokens[i + 1] in bindings):
            start = i - (i > 0 and token == "function" and tokens[i - 1] == "async")
            previous = tokens[start - 1] if start else ""
            in_block = not scopes or tokens[scopes[-1]] == "{"
            declaration = in_block and previous in ("", "{", ";", "export", "default")
            if not checking_writes:
                declaration = previous not in ("=", "(", "[", ",", ":", "return", "=>")
            if not declaration:
                body = declared_class if token == "class" else pairs.get(i + 2, i + 2) + 1
                if ternary_colons is not None and tokens[body:body + 1] == [":"]:
                    body = _ts_type_end(tokens, pairs, body + 1)
                    if tokens[body:body + 1] != ["{"]:
                        record(0, len(tokens), tokens[i + 1])
                if body in pairs and tokens[body] == "{":
                    record(i, pairs[body], tokens[i + 1])
            else:
                scope = next((j for j in reversed(scopes) if tokens[j] == "{"), None)
                if scope is not None or not checking_writes:
                    record(scope or 0, pairs[scope] if scope is not None else len(tokens), tokens[i + 1])
    return shadows


def _ts_type_end(tokens, pairs, start, *, allow_union=False):
    """Skip a simple annotation, or return its first unrecognized token."""
    i = start
    while True:
        if tokens[i:i + 1] == ["{"] and i in pairs:
            i = pairs[i] + 1
        elif i < len(tokens) and _JS_NAME.fullmatch(tokens[i]):
            i += 1
            while tokens[i:i + 2] == ["[", "]"]:
                i += 2
        else:
            return i
        if not allow_union or tokens[i:i + 1] != ["|"]:
            return i
        i += 1


def _js_named_bindings(tokens):
    bindings = {}
    ambiguous = set()
    for specifier, clause in _js_imports(tokens, runtime_only=True, structural=True, include_aliases=True):
        if "{" not in clause or "}" not in clause:
            continue
        start, end = clause.index("{"), clause.index("}")
        for part in _segments(clause, {}, start + 1, end):
            names = _js_alias(part)
            if names is None:
                continue
            original, local = names
            if local in bindings:
                ambiguous.add(local)
            bindings[local] = (specifier, original)
    return {name: binding for name, binding in bindings.items() if name not in ambiguous}


def _js_alias(part):
    if len(part) == 1 and _JS_NAME.fullmatch(part[0]):
        return part[0], part[0]
    if len(part) == 3 and part[1] == "as" and all(
        _JS_NAME.fullmatch(name) for name in (part[0], part[2])
    ):
        return part[0], part[2]
    return None


def _js_named_calls(source, *, tokens=None, typescript=False, line_breaks=None, with_index=False,
                    verified=None):
    if not source or len(source) > 512_000:
        return
    if tokens is None:
        tokens = js_tokens(source)
    pairs = _pairs(tokens)
    bindings = _js_named_bindings(tokens)
    ternary_colons = set() if typescript else None
    shadows = _js_shadow_ranges(tokens, pairs, bindings, line_breaks=line_breaks,
                                ternary_colons=ternary_colons) if bindings else {}
    for i, name in enumerate(tokens[:-1]):
        if name not in bindings or tokens[i + 1] != "(" or i + 1 not in pairs:
            continue
        if verified is not None and i not in verified:
            continue
        if i and tokens[i - 1] in {".", "#", "function", "new"}:
            continue
        if any(start <= i < end for start, end in shadows.get(name, ())):
            continue
        end = pairs[i + 1]
        if tokens[end + 1:end + 2] == ["{"] or end - i > 96:
            continue
        if typescript and tokens[end + 1:end + 2] == [":"] and end + 1 not in ternary_colons:
            continue
        specifier, exported = bindings[name]
        if len(specifier) + len(exported) > 160:
            continue
        args = tuple(tuple(part) for part in _segments(tokens, pairs, i + 2, end))
        yield (specifier, exported, args, i) if with_index else (specifier, exported, args)


def _js_enclosing_block(tokens, pairs, idx):
    best_open, best_close = 0, len(tokens)
    for open_i, close_i in pairs.items():
        if tokens[open_i] == "{" and open_i < idx < close_i and close_i < best_close:
            best_open, best_close = open_i, close_i
    return best_open, best_close


def _js_is_group_open(tokens, i):
    if tokens[i] != "(":
        return False
    if not i:
        return True
    prev = tokens[i - 1]
    return prev not in (")", "]", ".", "}") and (
        not _JS_NAME.fullmatch(prev) or prev in (
            "return", "throw", "yield", "await", "typeof", "void", "delete", "in", "instanceof", "case",
        )
    )


def _js_parenthesized_span(tokens, pairs, start, end):
    while start and pairs.get(start - 1) == end and _js_is_group_open(tokens, start - 1):
        start, end = start - 1, end + 1
    return start, end


def _js_member_end(tokens, pairs, end):
    while end < len(tokens):
        if tokens[end] == "." and end + 1 < len(tokens) and _JS_NAME.fullmatch(tokens[end + 1]):
            end += 2
        elif tokens[end] == "[" and end in pairs:
            end = pairs[end] + 1
        else:
            break
    return end


def _js_access_is_written(tokens, start, end, line_breaks):
    if start:
        prev = tokens[start - 1]
        if prev == "delete" and tokens[end:end + 1] != ["("] and tokens[end:end + 3] != ["?", ".", "("]:
            return True
        if prev in ("++", "--") and start not in (line_breaks or ()):
            return True
    tail = tokens[end:end + 4]
    if tail[:1] in (["++"], ["--"]) and end not in (line_breaks or ()):
        return True
    return tail[:2] != ["=", "="] and any(
        "".join(tail[:length]) in _JS_BINDING_ASSIGNMENTS for length in range(1, len(tail) + 1)
    )


def _js_is_identity_comparison(tokens, start, end):
    return ((start >= 2 and tokens[start - 2:start] == ["=", "="])
            or tokens[end:end + 2] == ["=", "="]
            or tokens[end:end + 2] == ["!", "="]
            or (start and tokens[start - 1] == "instanceof")
            or tokens[end:end + 1] == ["instanceof"])


def _js_is_alias_rhs(tokens, pairs, opens, start, end):
    logical_ops = (["|", "|"], ["&", "&"], ["?", "?"])
    if tokens[end:end + 1] in (["("], ["."], ["["]):
        return False
    logical = tokens[end:end + 2] in logical_ops
    while start:
        prev = tokens[start - 1]
        if prev == "=":
            if start < 2 or tokens[start - 2] not in ("=", "!", "<", ">"):
                return tokens[start:start + 1] != ["="]
            if not logical:
                break
        elif start >= 2 and tokens[start - 2:start] in logical_ops:
            logical = True
            start -= 2
            continue
        elif not logical or prev in (";", ",", "{", "}", "[", "=>"):
            break
        elif prev == "(" and (start - 1 not in pairs or not _js_is_group_open(tokens, start - 1)):
            break
        start = opens.get(start - 1, start - 1)
    return False


def _js_class_calls(source, *, tokens=None, typescript=False, line_breaks=None, with_index=False,
                    verified=None):
    if not source or len(source) > 512_000:
        return
    if tokens is None:
        line_breaks = set() if line_breaks is None else line_breaks
        tokens = js_tokens(source, line_breaks=line_breaks)
    pairs = _pairs(tokens)
    bindings = _js_named_bindings(tokens)
    if not bindings:
        return
    opens = {close: start for start, close in pairs.items()}
    ternary_colons = set() if typescript else None
    shadows = _js_shadow_ranges(tokens, pairs, bindings, line_breaks=line_breaks,
                                ternary_colons=ternary_colons)
    ts_type_tokens = set()
    if typescript:
        for k, tok in enumerate(tokens[:-2]):
            if tok in ("const", "let", "var") and not (k and tokens[k - 1] in (".", "#")):
                if _JS_NAME.fullmatch(tokens[k + 1]) and tokens[k + 2:k + 3] == [":"]:
                    end_type = _ts_type_end(tokens, pairs, k + 3, allow_union=True)
                    ts_type_tokens.update(range(k + 3, end_type))
            elif (tok == "type"
                  and (k == 0 or tokens[k - 1] in (";", "{", "}", "export") or (line_breaks and k in line_breaks))
                  and not (line_breaks and (k + 1) in line_breaks)
                  and _JS_NAME.fullmatch(tokens[k + 1]) and tokens[k + 2:k + 3] == ["="]):
                end_type = _ts_type_end(tokens, pairs, k + 3, allow_union=True)
                ts_type_tokens.update(range(k + 3, end_type))
    escaped_classes = set()
    for i, name in enumerate(tokens):
        if (name not in bindings or i in ts_type_tokens or (i and tokens[i - 1] in (".", "#"))
                or any(start <= i < end for start, end in shadows.get(name, ()))):
            continue
        start, end = _js_parenthesized_span(tokens, pairs, i, i + 1)
        access_end = _js_member_end(tokens, pairs, end)
        prototype = (tokens[end:end + 2] == [".", "prototype"]
                     or tokens[end:end + 3] in (["[", "'prototype'", "]"], ["[", '"prototype"', "]"]))
        access_start, access_end = _js_parenthesized_span(tokens, pairs, start, access_end)
        if _js_access_is_written(tokens, access_start, access_end, line_breaks):
            escaped_classes.add(bindings[name])
        elif not _js_is_identity_comparison(tokens, access_start, access_end) and (
            prototype or _js_is_alias_rhs(tokens, pairs, opens, start, end)
        ):
            escaped_classes.add(bindings[name])
    ctor_assigns = {}
    for k, tok in enumerate(tokens[:-3]):
        if tok not in ("const", "let", "var") or (k and tokens[k - 1] in (".", "#")):
            continue
        var_name = tokens[k + 1]
        if not _JS_NAME.fullmatch(var_name) or var_name in bindings:
            continue
        eq = k + 2
        if typescript and tokens[eq:eq + 1] == [":"]:
            eq = _ts_type_end(tokens, pairs, eq + 1, allow_union=True)
        if tokens[eq:eq + 2] == ["=", "new"] and eq + 2 < len(tokens):
            ctor_assigns[eq + 2] = (var_name, tok, k + 1)

    instance_vars = []
    for i, name in enumerate(tokens[:-1]):
        if name not in bindings:
            continue
        if any(start <= i < end for start, end in shadows.get(name, ())):
            continue
        specifier, exported = bindings[name]
        if len(specifier) + len(exported) > 160:
            continue
        prev = tokens[i - 1] if i else ""
        # Constructor call: new Foo(...)
        if prev == "new" and (i < 2 or tokens[i - 2] not in (".", "#")):
            if verified is not None and i not in verified:
                continue
            if tokens[i + 1] == "(" and i + 1 in pairs:
                end = pairs[i + 1]
                if (end - i <= 96 and tokens[end + 1:end + 2] != ["{"]
                        and not (typescript and tokens[end + 1:end + 2] == [":"] and end + 1 not in ternary_colons)):
                    args = tuple(tuple(part) for part in _segments(tokens, pairs, i + 2, end))
                    yield (specifier, exported, None, "new", args, i) if with_index else (specifier, exported, None, "new", args)
                    if (specifier, exported) in escaped_classes:
                        continue
                    # Chained instance method call: new Foo(...).bar(...)
                    if (tokens[end + 1:end + 2] == ["."] and end + 3 < len(tokens)
                            and _JS_NAME.fullmatch(tokens[end + 2])
                            and tokens[end + 3] == "(" and end + 3 in pairs):
                        mend = pairs[end + 3]
                        method = tokens[end + 2]
                        if (mend - (end + 2) <= 96 and tokens[mend + 1:mend + 2] != ["{"]
                                and (verified is None or end + 2 in verified)
                                and len(specifier) + len(exported) + len(method) + 11 <= 160):
                            margs = tuple(tuple(part) for part in _segments(tokens, pairs, end + 4, mend))
                            yield ((specifier, exported, method, "instance", margs, end + 2)
                                   if with_index else (specifier, exported, method, "instance", margs))
                    elif i in ctor_assigns:
                        nxt = tokens[end + 1] if end + 1 < len(tokens) else ""
                        at_stmt_end = (
                            not nxt or nxt in (";", ",", "}")
                            or (line_breaks is not None and (end + 1) in line_breaks
                                and nxt not in (".", "[", "?", ":", "||", "&&", "??", "|", "&", "+", "-", "*", "/"))
                        )
                        if at_stmt_end:
                            var_name, decl_kw, decl_idx = ctor_assigns[i]
                            _, block_end = _js_enclosing_block(tokens, pairs, decl_idx)
                            instance_vars.append((var_name, decl_kw, decl_idx, end + 1, block_end, specifier, exported))
            continue
        # Static method call: Foo.bar(...)
        if prev in (".", "#", "function", "class", "new") or (specifier, exported) in escaped_classes:
            continue
        if (tokens[i + 1:i + 2] == ["."] and i + 3 < len(tokens)
                and (verified is None or i + 2 in verified)
                and _JS_NAME.fullmatch(tokens[i + 2])
                and tokens[i + 3] == "(" and i + 3 in pairs):
            mend = pairs[i + 3]
            method = tokens[i + 2]
            if (mend - (i + 2) <= 96 and tokens[mend + 1:mend + 2] != ["{"]
                    and not (typescript and tokens[mend + 1:mend + 2] == [":"] and mend + 1 not in ternary_colons)
                    and len(specifier) + len(exported) + len(method) + 1 <= 160):
                margs = tuple(tuple(part) for part in _segments(tokens, pairs, i + 4, mend))
                yield ((specifier, exported, method, "static", margs, i + 2)
                       if with_index else (specifier, exported, method, "static", margs))

    # Bound instance method calls on single-assignment constructor variables.
    if instance_vars:
        var_counts = Counter(item[0] for item in instance_vars)
        for var_name, decl_kw, decl_idx, start_scan, block_end, specifier, exported in instance_vars:
            if var_counts[var_name] != 1:
                continue
            vshadows = [
                (s, e) for s, e in _js_shadow_ranges(
                    tokens, pairs, {var_name}, line_breaks=line_breaks,
                ).get(var_name, ())
                if s > decl_idx
            ]
            tainted = False
            for j in range(start_scan, block_end):
                if tokens[j] != var_name or (j and tokens[j - 1] in (".", "#")):
                    continue
                if any(s <= j < e for s, e in vshadows):
                    continue
                if j and tokens[j - 1] in ("{", ",") and tokens[j + 1:j + 2] == [":"]:
                    continue
                start, end = _js_parenthesized_span(tokens, pairs, j, j + 1)
                access_end = _js_member_end(tokens, pairs, end)
                if _js_access_is_written(tokens, start, access_end, line_breaks) or (
                    access_end == end and not _js_is_identity_comparison(tokens, start, end)
                ):
                    tainted = True
                    break
            if tainted:
                continue
            for j in range(start_scan, block_end):
                if tokens[j] != var_name or (j and tokens[j - 1] in (".", "#")):
                    continue
                if any(s <= j < e for s, e in vshadows):
                    continue
                if (tokens[j + 1:j + 2] == ["."] and j + 3 < block_end
                        and (verified is None or j + 2 in verified)
                        and _JS_NAME.fullmatch(tokens[j + 2])
                        and tokens[j + 3] == "(" and j + 3 in pairs):
                    mend = pairs[j + 3]
                    method = tokens[j + 2]
                    if (mend - (j + 2) <= 96 and tokens[mend + 1:mend + 2] != ["{"]
                            and len(specifier) + len(exported) + len(method) + 11 <= 160):
                        margs = tuple(tuple(part) for part in _segments(tokens, pairs, j + 4, mend))
                        yield ((specifier, exported, method, "instance", margs, j + 2)
                               if with_index else (specifier, exported, method, "instance", margs))


class _WorktreeFiles:
    def __init__(self, root):
        self.root = root

    def __contains__(self, path):
        try:
            return (self.root / path).is_file()
        except (OSError, ValueError):
            return False

    def read_source(self, path):
        try:
            with (self.root / path).open("rb") as source:
                data = source.read(512_001)
            return data.decode("utf-8") if len(data) <= 512_000 else None
        except (OSError, ValueError):
            return None


def _resolve_structural_binding(reader, target, symbol, inspect):
    seen = {reader}
    for hop in range(1, _STRUCTURAL_IMPORT_HOPS + 1):
        if target in seen or not _safe_path(target):
            return None
        seen.add(target)
        terminal, forwarded = inspect(target, symbol, hop > 1)
        if terminal:
            return target, symbol
        if forwarded is None:
            return None
        target, symbol = forwarded
    return None


@lru_cache(maxsize=512)
def _js_module_exports(source, path):
    line_breaks = set()
    writes = set()
    tokens, _ = js_structural_tokens(source, path, line_breaks=line_breaks, written_names=writes)
    if tokens is None:
        return None
    pairs = _pairs(tokens)
    named, stars, own = [], [], {}
    pure = True
    i = 0
    while i < len(tokens):
        if tokens[i] == ";":
            i += 1
            continue
        if tokens[i] == "export":
            start = i + 1
            is_async = tokens[start:start + 1] == ["async"]
            if is_async:
                start += 1
            if (tokens[start:start + 1] in (["function"], ["const"])
                    or (not is_async and tokens[start:start + 1] == ["class"])) and start + 1 < len(tokens):
                own.setdefault(tokens[start + 1], []).append(start)
            clause = i + 1
            # Type-only clauses cannot contribute a runtime binding.
            type_only = tokens[clause:clause + 1] == ["type"]
            clause += type_only
            group = tokens[clause:clause + 1]
            end = pairs.get(clause) if group == ["{"] else clause if group == ["*"] else None
            if end is not None and tokens[end + 1:end + 2] == ["from"] and end + 2 < len(tokens):
                literal = tokens[end + 2]
                if literal[:1] in ("'", '"') and literal[-1:] == literal[:1] and "\\" not in literal:
                    spec = literal[1:-1]
                    if not type_only:
                        if group == ["*"]:
                            stars.append(spec)
                        else:
                            for part in _segments(tokens, pairs, clause + 1, end):
                                if len(part) > 1 and part[0] == "type" and part[1] != "as":
                                    continue
                                names = _js_alias(part)
                                if names is None:
                                    pure = False
                                else:
                                    named.append((*names, spec))
                    i = end + 3
                    continue
        pure = False
        i = pairs.get(i, i) + 1
    return tokens, pairs, line_breaks, named, stars, own, pure, writes


@lru_cache(maxsize=128)
def _js_export_is_reassigned(source, path, name, declaration):
    tokens, pairs, line_breaks, *_ = _js_module_exports(source, path)
    shadows = _js_shadow_ranges(
        tokens, pairs, {name}, visible_declaration=declaration, line_breaks=line_breaks,
    ).get(name, ())
    for i, token in enumerate(tokens):
        if token != name or i == declaration + 1 or (i and tokens[i - 1] in (".", "#")):
            continue
        if any(start <= i < end for start, end in shadows):
            continue
        tail = tokens[i + 1:i + 5]
        if (i and tokens[i - 1] in ("++", "--") and i not in line_breaks
                or tail[:1] in (["++"], ["--"]) and i + 1 not in line_breaks):
            return True
        if tail[:2] != ["=", "="] and any(
            "".join(tail[:length]) in _JS_BINDING_ASSIGNMENTS for length in range(1, min(len(tail), 4) + 1)
        ):
            return True
    return False


def _js_resolved_binding(reader, specifier, symbol, files):
    def target_for(path, spec):
        targets = tuple(dict.fromkeys(js_targets((spec,), files, path, structural=True)))
        return targets[0] if len(targets) == 1 and is_structural_js(targets[0]) else None

    def inspect(path, name, forwarded):
        source = files.read_source(path)
        if source is None:
            return False, None
        exports = _js_module_exports(source, path)
        if exports is None:
            return False, None
        _, _, _, named, stars, own, pure, writes = exports
        matches = [(spec, original) for original, exported, spec in named if exported == name]
        if declarations := own.get(name):
            return (len(declarations) == 1 and not matches and name not in writes
                    and not (forwarded and _js_export_is_reassigned(source, path, name, declarations[0]))), None
        if not matches and not stars:
            return not forwarded, None
        if not pure:
            return False, None
        # A named re-export takes precedence in ESM, but abstain on competing sources.
        matches.extend((spec, name) for spec in stars if name != "default")
        if len(matches) == 1:
            spec, original = matches[0]
            if target := target_for(path, spec):
                return False, (target, original)
        return False, None

    target = target_for(reader, specifier)
    return _resolve_structural_binding(reader, target, symbol, inspect) if target else None


def js_named_call_context(path, before, after, *, repo_root=None):
    """Bounded evidence from new or changed calls to repository-relative named imports."""
    return _js_call_evidence(path, before, after, repo_root)[0]


def js_edit_call_evidence(path, before, after, *, repo_root):
    return _js_call_evidence(path, before, after, repo_root, structural=True)


def js_file_structural_calls(path, source, *, repo_root, limit=8):
    """Extract up to `limit` resolved repository-local JS calls from a file."""
    return _js_file_structural_calls(path, source, _WorktreeFiles(repo_root), limit)


@lru_cache(maxsize=128)
def _js_has_exported_class(source, path, symbol):
    exports = _js_module_exports(source, path)
    if exports is None:
        return False
    tokens, _, _, _, _, own, _, writes = exports
    declarations = own.get(symbol, ())
    return len(declarations) == 1 and tokens[declarations[0]] == "class" and symbol not in writes


def _js_class_symbol(orig_class, method, kind):
    if kind == "new":
        return orig_class
    if kind == "static":
        return f"{orig_class}.{method}"
    return f"{orig_class}.prototype.{method}"


def _js_file_structural_calls(path, source, files, limit=None, *, unique=True):
    if not source or len(source) > 512_000:
        return []
    line_breaks = set()
    tokens, verified = js_structural_tokens(source, path, line_breaks=line_breaks)
    typescript = is_typescript(path)
    if tokens is None:
        return []
    calls = []
    seen = set()
    resolve = lru_cache(maxsize=128)(lambda spec, symbol: _js_resolved_binding(path, spec, symbol, files))

    def add(entry):
        if unique:
            if entry in seen:
                return False
            seen.add(entry)
        calls.append(entry)
        return len(calls) == limit

    for specifier, symbol, args in _js_named_calls(
        source, tokens=tokens, typescript=typescript, line_breaks=line_breaks, verified=verified,
    ):
        if any(len(token) > 128 for part in args for token in part):
            continue
        resolved = resolve(specifier, symbol)
        if resolved is None:
            continue
        if add((*resolved, args)):
            return calls

    for specifier, symbol, method, kind, args in _js_class_calls(
        source, tokens=tokens, typescript=typescript, line_breaks=line_breaks, verified=verified,
    ):
        if any(len(token) > 128 for part in args for token in part):
            continue
        resolved = resolve(specifier, symbol)
        if resolved is None:
            continue
        target, orig_class = resolved
        if not _js_has_exported_class(files.read_source(target), target, orig_class):
            continue
        if add((target, _js_class_symbol(orig_class, method, kind), args)):
            return calls
    return calls


def _js_call_evidence(path, before, after, repo_root, *, structural=False):
    if before is not None and len(before) > 512_000:
        return "", []
    if not after or len(after) > 512_000:
        return "", []
    line_breaks = set()
    typescript = is_typescript(path)
    tokens, verified, previous_tokens, previous_verified = None, None, None, None
    previous_breaks = set()
    if structural and is_structural_js(path):
        tokens, verified = js_structural_tokens(after, path, line_breaks=line_breaks)
        if before:
            previous_tokens, previous_verified = js_structural_tokens(before, path, line_breaks=previous_breaks)
    structural = tokens is not None and (not before or previous_tokens is not None)
    if tokens is None:
        tokens = js_tokens(after, line_breaks=line_breaks)
    previous = Counter(_js_named_calls(before, tokens=previous_tokens, typescript=typescript,
                                       line_breaks=previous_breaks, verified=previous_verified))
    files = _WorktreeFiles(repo_root) if repo_root is not None else ()
    lines, calls, remaining = [], [], 480
    resolutions = {}
    for specifier, symbol, args in _js_named_calls(
        after, tokens=tokens, typescript=typescript, line_breaks=line_breaks, verified=verified,
    ):
        key = specifier, symbol, args
        if previous[key]:
            previous[key] -= 1
            continue
        if any(len(token) > 128 for part in args for token in part):
            continue
        call = symbol + "(" + ", ".join(" ".join(part) for part in args) + ")"
        if specifier not in resolutions:
            resolutions[specifier] = tuple(dict.fromkeys(
                js_targets((specifier,), files, path, structural=structural and specifier in (".", ".."))
            ))
        targets = resolutions[specifier]
        if len(targets) > 1:
            continue
        module_path = targets[0] if targets else posixpath.normpath(
            posixpath.join(posixpath.dirname(path), specifier)
        )
        if not _safe_path(module_path) or not module_path.endswith(JS_SUFFIXES):
            continue
        line = f"Proposed call to export {symbol} from {module_path}: {call}"
        remaining -= len(line) + 1
        if remaining < 0:
            break
        lines.append(line)
        if structural and (resolved := _js_resolved_binding(path, specifier, symbol, files)):
            calls.append((*resolved, args))

    if structural and remaining >= 0:
        prev_class = Counter(_js_class_calls(before, tokens=previous_tokens, typescript=typescript,
                                             line_breaks=previous_breaks, verified=previous_verified))
        for specifier, symbol, method, kind, args in _js_class_calls(
            after, tokens=tokens, typescript=typescript, line_breaks=line_breaks, verified=verified,
        ):
            key = specifier, symbol, method, kind, args
            if prev_class[key]:
                prev_class[key] -= 1
                continue
            if any(len(token) > 128 for part in args for token in part):
                continue
            resolved = _js_resolved_binding(path, specifier, symbol, files)
            if resolved is None:
                continue
            target, orig_class = resolved
            if not _js_has_exported_class(files.read_source(target), target, orig_class):
                continue
            full_sym = _js_class_symbol(orig_class, method, kind)
            arg_str = ", ".join(" ".join(part) for part in args)
            call_str = f"new {symbol}({arg_str})" if kind == "new" else f"{full_sym}({arg_str})"
            line = f"Proposed call to export {full_sym} from {target}: {call_str}"
            remaining -= len(line) + 1
            if remaining < 0:
                break
            lines.append(line)
            calls.append((target, full_sym, args))
    return "\n".join(lines), calls


def python_bindings(tree):
    """Overapproximate names that may be rebound anywhere in the module."""
    bindings = Counter()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
            if node.name:
                bindings[node.name] += 1
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bindings[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bindings[node.rest] += 1
        elif isinstance(node, ast.alias):
            bindings[node.asname or node.name.partition(".")[0]] += 1
        elif isinstance(node, ast.arg):
            bindings[node.arg] += 1
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bindings[node.id] += 1
        elif type(node).__name__ in {"TypeVar", "ParamSpec", "TypeVarTuple"}:
            bindings[node.name] += 1
    return bindings


def _python_import_target(path, node, files, *, landed=False, cross_package=False):
    if node.level:
        if node.level > len(PurePosixPath(path).parent.parts):
            return None
        base = posixpath.normpath(_from_module(node, path))
        if not _safe_path(base):
            return None
        candidates = (base + ".py", base + "/__init__.py") if node.module else (base + "/__init__.py",)
        targets = [target for target in candidates if target in files]
    elif landed and node.module:
        return _python_absolute_import_target(path, node.module, files, cross_package=cross_package)
    else:
        return None
    return targets[0] if len(targets) == 1 else None


def _python_absolute_import_target(path, module, files, *, cross_package=False):
    targets = tuple(dict.fromkeys(python_targets([module.replace(".", "/")], files, path)))
    if len(targets) != 1:
        return None
    if cross_package:
        return targets[0]
    # Only resolve absolute imports inside the caller's own regular package.
    package = module.partition(".")[0]
    packages = [
        prefix for root in _python_roots(path)
        if path.startswith((prefix := posixpath.join(root, package)) + "/")
        and prefix + "/__init__.py" in files
    ]
    if any(targets[0].startswith(prefix + "/") for prefix in packages):
        return targets[0]


def _python_star_excludes(package, tree, name, files):
    stars = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
             and any(alias.name == "*" for alias in node.names)]
    for node in stars:
        target = _python_import_target(package, node, files, landed=True, cross_package=True)
        if target is None or node not in tree.body:
            return False
        exported, bindings = _python_module_bindings(files.read_source(target))
        if exported is None or bindings["__all__"] != 1 or bindings["*"] or bindings["__getattr__"]:
            return False
        names = [ref for ref in ast.walk(exported) if isinstance(ref, ast.Name) and ref.id == "__all__"]
        if len(names) != 1:
            return False
        assignment = next((stmt for stmt in exported.body if isinstance(stmt, ast.Assign)
                           and len(stmt.targets) == 1 and stmt.targets[0] is names[0]), None)
        if (assignment is None or not isinstance(assignment.value, (ast.List, ast.Tuple))
                or not all(isinstance(item, ast.Constant) and isinstance(item.value, str)
                           and item.value not in {name, "__getattr__"} for item in assignment.value.elts)):
            return False
    return bool(stars)


def _python_imported_submodule(package, name, files, *, resolve_static_stars=False):
    if not package.endswith("/__init__.py"):
        return None
    tree, counts = _python_module_bindings(files.read_source(package))
    if tree is None or counts[name] or counts["__getattr__"]:
        return None
    if counts["*"] and not (resolve_static_stars and _python_star_excludes(package, tree, name, files)):
        return None
    base = posixpath.join(posixpath.dirname(package), name)
    targets = [target for target in (base + ".py", base + "/__init__.py") if target in files]
    return targets[0] if len(targets) == 1 else None


@lru_cache(maxsize=128)
def _python_module_bindings(source):
    tree = _python_tree(source) if source is not None else None
    return (tree, python_bindings(tree)) if tree is not None else (None, None)


def _python_resolved_binding(reader, target, symbol, files):
    def inspect(path, name, forwarded):
        source = files.read_source(path)
        if source is None:
            return False, None
        tree, counts = _python_module_bindings(source)
        if tree is None or counts["*"]:
            return False, None
        if counts[name] == 1 and any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name
            for node in tree.body
        ):
            return True, None
        if counts["__getattr__"]:
            return False, None
        imports = [
            (node, alias.name) for node in tree.body if isinstance(node, ast.ImportFrom)
            for alias in node.names if (alias.asname or alias.name) == name
        ]
        if not imports:
            return not forwarded, None
        if counts[name] != 1 or len(imports) != 1:
            return False, None
        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                continue
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == "__all__"
                    and isinstance(stmt.value, (ast.List, ast.Tuple))
                    and all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in stmt.value.elts)):
                continue
            return False, None
        node, original = imports[0]
        if node.level and (next_target := _python_import_target(path, node, files)):
            return False, (next_target, original)
        return False, None

    return _resolve_structural_binding(reader, target, symbol, inspect)


@lru_cache(maxsize=128)
def _python_class_member_kind(source, class_name, method_name=None):
    """Return ('class', member_kind) if class_name is a unique top-level class, else None.

    member_kind is None (when method_name is None), 'plain_instance' (plain def without
    staticmethod/classmethod), or 'other' (staticmethod/classmethod/missing/etc.).
    """
    if not source:
        return None
    tree, counts = _python_module_bindings(source)
    if tree is None or counts["*"] or counts[class_name] != 1:
        return None
    cls = next((node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name), None)
    if cls is None:
        return None
    if method_name is None:
        return "class", None
    methods = [
        item for item in cls.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == method_name
    ]
    if len(methods) == 1 and not methods[0].decorator_list:
        return "class", "plain_instance"
    return "class", "other"


def _python_scope_writes(scope):
    writes = Counter()
    params = set()
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for arg in (*scope.args.posonlyargs, *scope.args.args, *scope.args.kwonlyargs):
            params.add(arg.arg)
        if scope.args.vararg:
            params.add(scope.args.vararg.arg)
        if scope.args.kwarg:
            params.add(scope.args.kwarg.arg)
    bare_annotations = {
        node.target for node in ast.walk(scope)
        if isinstance(node, ast.AnnAssign) and node.value is None
    }
    for node in ast.walk(scope):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node not in bare_annotations:
            writes[node.id] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node is not scope:
            writes[node.name] += 1
        elif isinstance(node, ast.ExceptHandler) and node.name:
            writes[node.name] += 1
        elif isinstance(node, ast.alias):
            writes[node.asname or node.name.partition(".")[0]] += 1
    return writes, params


def _python_iter_scope_calls(stmts, *, nested=False):
    pending = list(stmts)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.ClassDef):
            continue
        if not nested and isinstance(node, (
            ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda,
            ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
        )):
            continue
        if isinstance(node, ast.Call):
            yield node
        pending.extend(ast.iter_child_nodes(node))


def _python_landed_ignored(tree):
    ignored = set()
    checking = {"TYPE_CHECKING"}
    typing = {"typing", "typing_extensions"}
    fallback_errors = {"ImportError", "ModuleNotFoundError", "AttributeError", "TypeError",
                       "Exception", "BaseException"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            typing.update(alias.asname for alias in node.names if alias.name in typing and alias.asname)
        elif isinstance(node, ast.ImportFrom):
            if not node.level and node.module in {"typing", "typing_extensions"}:
                checking.update(alias.asname or alias.name for alias in node.names if alias.name == "TYPE_CHECKING")
            if not node.level and node.module == "builtins":
                fallback_errors.update(alias.asname for alias in node.names
                                       if alias.name in fallback_errors and alias.asname)

    def ignore(nodes):
        for node in nodes:
            ignored.update(ast.walk(node))

    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.If):
            ignore((node.test,))
            if any((isinstance(expr, ast.Name) and expr.id in checking)
                   or (isinstance(expr, ast.Attribute) and expr.attr == "TYPE_CHECKING"
                       and isinstance(expr.value, ast.Name) and expr.value.id in typing)
                   for expr in ast.walk(node.test)):
                ignore((*node.body, *node.orelse))
            elif isinstance(node.test, ast.Constant):
                live, dead = (node.body, node.orelse) if node.test.value else (node.orelse, node.body)
                ignore(dead)
                pending.extend(live)
            else:
                pending.extend((*node.body, *node.orelse))
        elif isinstance(node, ast.Try):
            if any(isinstance(child, (ast.Import, ast.ImportFrom))
                   for stmt in node.body for child in ast.walk(stmt)) or any(handler.type is None or any(
                (isinstance(expr, ast.Name) and expr.id in fallback_errors)
                or (isinstance(expr, ast.Attribute) and expr.attr in fallback_errors)
                for expr in ast.walk(handler.type)
            ) for handler in node.handlers):
                ignore((node,))
            else:
                ignore(node.handlers)
                pending.extend((*node.body, *node.orelse, *node.finalbody))
        elif isinstance(node, (ast.IfExp, ast.BoolOp, ast.Match)) or type(node).__name__ == "TryStar":
            ignore((node,))
        else:
            annotation = (node.annotation if isinstance(node, (ast.arg, ast.AnnAssign))
                          else node.returns if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None)
            if annotation is not None:
                ignore((annotation,))
            pending.extend(child for child in ast.iter_child_nodes(node) if child is not annotation)
    return ignored


def _python_resolved_call_nodes(path, tree, files, *, landed, filter_landed=None, cross_package=False):
    counts = python_bindings(tree)
    if counts["*"]:
        return
    resolve = lru_cache(maxsize=128)(lambda target, name: _python_resolved_binding(path, target, name, files))
    class_kind = lru_cache(maxsize=128)(
        lambda target, name, method=None: _python_class_member_kind(files.read_source(target), name, method)
    )
    ignored = _python_landed_ignored(tree) if (landed if filter_landed is None else filter_landed) else set()

    def scope_bindings(body, scope_counts, excluded=()):
        bindings = {}
        for node in body:
            if node in ignored or not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(node, ast.ImportFrom):
                target = _python_import_target(path, node, files, landed=landed, cross_package=cross_package)
                if target is None:
                    continue
            for alias in node.names:
                local = alias.asname or alias.name
                bound = local.partition(".")[0]
                if scope_counts[bound] != 1 or bound in excluded:
                    continue
                if isinstance(node, ast.Import):
                    module = _python_absolute_import_target(path, alias.name, files, cross_package=cross_package)
                    resolved = (module, None) if module else None
                elif module := _python_imported_submodule(target, alias.name, files, resolve_static_stars=cross_package):
                    resolved = (module, None)
                else:
                    resolved = resolve(target, alias.name)
                if resolved:
                    bindings[local] = (*resolved, (node.end_lineno, node.end_col_offset))
        return bindings

    bindings = scope_bindings(tree.body, counts)
    scopes = [tree] + [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    local_bindings = {}
    for scope in scopes[1:]:
        if not any(isinstance(stmt, (ast.Import, ast.ImportFrom)) for stmt in scope.body):
            continue
        excluded = {name for node in ast.walk(scope) if isinstance(node, (ast.Global, ast.Nonlocal))
                    for name in node.names}
        if local := scope_bindings(scope.body, python_bindings(scope), excluded):
            for call in _python_iter_scope_calls(scope.body, nested=True):
                local_bindings.setdefault(call, {}).update(local)

    def binding_for(call, name):
        return local_bindings.get(call, {}).get(name) or bindings.get(name)

    for call in ast.walk(tree):
        if call in ignored:
            continue
        if not isinstance(call, ast.Call):
            continue
        if isinstance(call.func, ast.Name):
            if binding := binding_for(call, call.func.id):
                target, symbol, imported_at = binding
                if symbol is not None and (call.lineno, call.col_offset) >= imported_at:
                    yield target, symbol, call
        elif isinstance(call.func, ast.Attribute):
            method = call.func.attr
            if method.startswith("__") and method.endswith("__"):
                continue
            receiver = _qualified_attribute(call.func.value)
            if receiver and (binding := binding_for(call, receiver)):
                target, symbol, imported_at = binding
                if (call.lineno, call.col_offset) >= imported_at:
                    if symbol is None:
                        if resolved := resolve(target, method):
                            yield (*resolved, call)
                    else:
                        info = class_kind(target, symbol, method)
                        if info is not None and info[1] != "plain_instance":
                            yield target, f"{symbol}.{method}", call
            # Chained constructor call: Foo(...).method(...)
            elif (isinstance(call.func.value, ast.Call)
                  and isinstance(call.func.value.func, ast.Name)
                  and (binding := binding_for(call, call.func.value.func.id))):
                target, symbol, imported_at = binding
                if (symbol is not None and (call.lineno, call.col_offset) >= imported_at
                        and class_kind(target, symbol) is not None):
                    yield target, f"{symbol}.{method}", call

    # Bound instance method calls on single-assignment constructor variables per scope.
    for scope in scopes:
        writes, params = _python_scope_writes(scope)
        body = scope.body
        for idx, stmt in enumerate(body):
            if stmt in ignored:
                continue
            var_name, rhs = None, None
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)):
                var_name, rhs = stmt.targets[0].id, stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
                var_name, rhs = stmt.target.id, stmt.value
            if (not var_name or var_name in bindings or var_name in params or writes[var_name] != 1
                    or not isinstance(rhs, ast.Call) or not isinstance(rhs.func, ast.Name)):
                continue
            binding = binding_for(rhs, rhs.func.id)
            if not binding:
                continue
            target, symbol, imported_at = binding
            if (symbol is None or (rhs.lineno, rhs.col_offset) < imported_at
                    or class_kind(target, symbol) is None):
                continue
            for call in _python_iter_scope_calls(body[idx + 1:]):
                if call in ignored:
                    continue
                if (isinstance(call.func, ast.Attribute)
                        and isinstance(call.func.value, ast.Name)
                        and call.func.value.id == var_name):
                    method = call.func.attr
                    if not (method.startswith("__") and method.endswith("__")):
                        yield target, f"{symbol}.{method}", call


def _python_named_calls(path, source, files, *, landed=False, include_opaque=False):
    tree = _python_tree(source) if source is not None and len(source) <= 512_000 else None
    if tree is None:
        return
    for target, symbol, call in _python_resolved_call_nodes(path, tree, files, landed=landed):
        if (len(call.args) + len(call.keywords) <= 32
                and not any(isinstance(arg, ast.Starred) for arg in call.args)
                and all(kw.arg is not None and len(kw.arg) <= 128 for kw in call.keywords)):
            yield (target, symbol, len(call.args), tuple(kw.arg for kw in call.keywords))
        elif include_opaque:
            yield (target, symbol, None, ())


def python_edit_call_evidence(path, before, after, *, repo_root):
    if before is not None and (len(before) > 512_000 or _python_tree(before) is None):
        return []
    files = _WorktreeFiles(repo_root)
    previous = Counter(_python_named_calls(path, before, files))
    calls = []
    for call in _python_named_calls(path, after, files):
        if previous[call]:
            previous[call] -= 1
        else:
            calls.append(call)
            if len(calls) == 8:
                break
    return calls


def python_repair_call_evidence(path, source, *, repo_root):
    return dict.fromkeys(_python_named_calls(path, source, _WorktreeFiles(repo_root), landed=True))


def python_calls_in_ranges(path, source, ranges, *, repo_root):
    if not ranges or source is None or len(source) > 512_000 or (tree := _python_tree(source)) is None:
        return
    files = _WorktreeFiles(repo_root)
    for target, symbol, call in _python_resolved_call_nodes(
        path, tree, files, landed=True, filter_landed=False, cross_package=True,
    ):
        if target != path and any(start <= call.lineno <= end for start, end in ranges):
            if "." not in symbol and _python_class_member_kind(files.read_source(target), symbol) is not None:
                symbol += ".__init__"
            yield target, symbol, ast.get_source_segment(source, call) or symbol, call.lineno


def js_targets(specifiers, files, reader, *, structural=False, tsconfig=None, read_source=None):
    eff_tsconfig = tsconfig
    tsconfig_checked = tsconfig is not None
    eff_read = read_source if read_source is not None else getattr(files, "read_source", None)
    for spec in specifiers:
        if not spec:
            continue
        is_rel = spec.startswith(("./", "../")) or spec in (".", "..")
        if not is_rel:
            if not tsconfig_checked:
                tsconfig_checked = True
                if callable(eff_read):
                    eff_tsconfig = find_tsconfig_for_importer(files, eff_read, reader)
            if not eff_tsconfig:
                continue
        for candidate in resolve_ts_import_specifier(
            spec,
            reader,
            files,
            tsconfig=eff_tsconfig,
            structural=structural,
        ):
            if _safe_path(candidate):
                yield candidate


_TASK_CODE_NAME = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
_TASK_BACKTICK_RE = re.compile(rf"`({_TASK_CODE_NAME})`")
_TASK_CALL_RE = re.compile(rf"\b({_TASK_CODE_NAME})(?=\()")
_TASK_WORD_RE = re.compile(rf"\b{_TASK_CODE_NAME}\b")


@lru_cache(maxsize=2048)
def task_references(task):
    # Count explicit code identifiers, not ordinary words or substrings.
    refs = _TASK_BACKTICK_RE.findall(task) + _TASK_CALL_RE.findall(task)
    refs += [name for name in _TASK_WORD_RE.findall(task) if "_" in name or "." in name]
    return _bounded_identifiers(dict.fromkeys(refs))


def _python_roots(reader):
    yield ""
    yield "src"
    for parent in PurePosixPath(reader).parents:
        if parent != PurePosixPath("."):
            yield str(parent / "src")


def python_module_names(path, reader):
    module = path.removesuffix(".py").removesuffix("/__init__")
    for root in _python_roots(reader):
        prefix = root + "/" if root else ""
        if module.startswith(prefix):
            yield module[len(prefix):].replace("/", ".")


def python_targets(modules, files, reader):
    roots = tuple(_python_roots(reader))
    for module in modules:
        for root in roots:
            base = posixpath.normpath(posixpath.join(root, module))
            yield from (candidate for candidate in (base + ".py", base + "/__init__.py") if candidate in files)


@lru_cache(maxsize=128)
def _source_python_modules(path, source, runtime_only):
    tree = _python_tree(source)
    if tree is None:
        return ()
    nodes = _python_runtime_nodes(tree) if runtime_only else ast.walk(tree)
    return tuple(_python_modules(nodes, path))


@lru_cache(maxsize=128)
def _python_caller_named_imports(path, source, runtime_only):
    tree = _python_tree(source)
    if tree is None:
        return ()
    nodes = _python_runtime_nodes(tree) if runtime_only else ast.walk(tree)
    imports = []
    for node in nodes:
        if not isinstance(node, ast.ImportFrom):
            continue
        names = tuple(dict.fromkeys(alias.name for alias in node.names if alias.name != "*"))
        if not names:
            continue
        imports.append((_from_module(node, path), names, not node.module))
    return tuple(imports)


def _python_module_scope_nodes(tree):
    pending = [tree]
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.If):
            test = node.test
            if ((isinstance(test, ast.Name) and test.id == "TYPE_CHECKING")
                    or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
                        and isinstance(test.value, ast.Name) and test.value.id == "typing")):
                pending.extend(node.orelse)
                continue
        pending.extend(ast.iter_child_nodes(node))


def _python_target_names(node):
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            yield from _python_target_names(elt)
    elif isinstance(node, ast.Starred):
        yield from _python_target_names(node.value)


@lru_cache(maxsize=128)
def _python_module_named_reexports(path, source):
    tree = _python_tree(source)
    if tree is None:
        return None, frozenset(), ()
    nodes = _python_module_scope_nodes(tree)
    static_all = None
    all_dynamic = False
    local_defs = set()
    entries = []

    def mark_local(name):
        nonlocal static_all, all_dynamic
        if name == "__all__":
            all_dynamic = True
            static_all = None
        else:
            local_defs.add(name)

    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            mark_local(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    if (not all_dynamic and static_all is None
                            and isinstance(node.value, (ast.List, ast.Tuple))
                            and all(isinstance(e, ast.Constant) and isinstance(e.value, str)
                                    for e in node.value.elts)):
                        static_all = frozenset(e.value for e in node.value.elts)
                    else:
                        mark_local("__all__")
                else:
                    for name in _python_target_names(target):
                        mark_local(name)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            for name in _python_target_names(node.target):
                mark_local(name)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            for name in _python_target_names(node.target):
                mark_local(name)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    for name in _python_target_names(item.optional_vars):
                        mark_local(name)
        elif isinstance(node, ast.ExceptHandler):
            if node.name:
                mark_local(node.name)
        elif isinstance(node, ast.Delete):
            for target in node.targets:
                for name in _python_target_names(target):
                    mark_local(name)
        elif isinstance(node, ast.NamedExpr):
            mark_local(node.target.id)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.partition(".")[0]
                mark_local(bound)
        elif isinstance(node, ast.ImportFrom):
            base = _from_module(node, path)
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                spec = base if node.module else posixpath.join(base, alias.name)
                entries.append((bound, spec))
    return static_all, frozenset(local_defs), tuple(entries)


def _python_reexport_imports(path, source, files, read_source, *, runtime_only=False, allowed_modules=None):
    wanted = {}
    for mod, names, is_bare in _python_caller_named_imports(path, source, runtime_only):
        targets = tuple(dict.fromkeys(python_targets([mod], files, path)))
        if len(targets) != 1:
            continue
        mid = targets[0]
        if is_bare:
            names = tuple(name for name in names if not any(python_targets([posixpath.join(mod, name)], files, path)))
        if allowed_modules is not None:
            names = tuple(name for name in names if posixpath.join(mod, name) in allowed_modules)
        if names:
            wanted.setdefault(mid, set()).update(names)
    for mid, names in wanted.items():
        if mid == path or not mid.endswith(".py"):
            continue
        mid_source = read_source(mid)
        if not mid_source:
            continue
        static_all, local_defs, entries = _python_module_named_reexports(mid, mid_source)
        reexports = {}
        for bound, spec in entries:
            if bound in local_defs or (static_all is not None and bound not in static_all):
                continue
            targets = tuple(dict.fromkeys(python_targets([spec], files, mid)))
            if len(targets) == 1 and targets[0] != mid:
                if bound in reexports and reexports[bound] != targets[0]:
                    reexports[bound] = None
                else:
                    reexports[bound] = targets[0]
            else:
                reexports[bound] = None
        for name in names:
            provider = reexports.get(name)
            if provider and provider != path:
                yield provider


_JS_EXPORT_CLAUSE_RE = re.compile(r"\bexport\s+(?:type\s+)?(?:\*|\{)")
_JS_FROM_STRING_RE = re.compile(r"""\bfrom\s*["']""")
_JS_FAST_LEX_RE = re.compile(
    r"""/\*[\s\S]*?\*/|//[^\n]*"""
    r"""|\b(?:from\s*|import\s*|(?:import|require)\s*\(\s*)(?:"([^"\\\r\n]+)"|'([^'\\\r\n]+)')"""
    r"""|"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|`(?:\\.|[^`\\])*`"""
)


def _js_has_reexport_hint(source: str) -> bool:
    """Linear-time O(N) check for whether `source` could contain a JS/TS re-export."""
    m = _JS_EXPORT_CLAUSE_RE.search(source)
    return m is not None and _JS_FROM_STRING_RE.search(source, m.end()) is not None


def fast_js_import_specifiers(source: str) -> tuple[str, ...]:
    """Fast O(N) comment- and string-aware extractor for JS/TS import/re-export specifiers."""
    if not source or len(source) > 512_000:
        return ()
    if "from" not in source and "import" not in source and "require" not in source:
        return ()
    specs: list[str] = []
    seen: set[str] = set()
    for m in _JS_FAST_LEX_RE.finditer(source):
        spec = m.group(1) or m.group(2)
        if spec and spec not in seen and not spec.startswith(("http:", "https:", "node:", "data:")):
            seen.add(spec)
            specs.append(spec)
    return tuple(specs)


def _js_reexport_imports(path, source, files, read_source, *, allowed_specifiers=None, tsconfig=None):
    wanted = {}
    for specifier, original in _js_named_bindings(js_tokens(source)).values():
        if allowed_specifiers is not None and specifier not in allowed_specifiers:
            continue
        targets = tuple(dict.fromkeys(js_targets([specifier], files, path, tsconfig=tsconfig, read_source=read_source)))
        if len(targets) == 1:
            wanted.setdefault(targets[0], set()).add(original)
    for mid, names in wanted.items():
        if mid == path or PurePosixPath(mid).suffix not in JS_SUFFIXES:
            continue
        mid_source = read_source(mid)
        if not mid_source or not _js_has_reexport_hint(mid_source):
            continue
        parsed = _js_module_exports(mid_source, mid)
        if parsed is None:
            continue
        _, _, _, named, _, own, _, _ = parsed
        reexports = {}
        for _, exported, spec in named:
            if exported in own:
                continue
            targets = tuple(dict.fromkeys(js_targets([spec], files, mid, tsconfig=tsconfig, read_source=read_source)))
            if len(targets) == 1 and targets[0] != mid:
                if exported in reexports and reexports[exported] != targets[0]:
                    reexports[exported] = None
                else:
                    reexports[exported] = targets[0]
        for name in names:
            provider = reexports.get(name)
            if provider and provider != path:
                yield provider


def reexport_imports_for(path, source, files, read_source, *, runtime_only=False, tsconfig=None):
    """Resolve one-hop caller-specific named re-export bindings without wildcard expansion."""
    suffix = PurePosixPath(path).suffix
    if suffix == ".py":
        yield from dict.fromkeys(_python_reexport_imports(path, source, files, read_source,
                                                          runtime_only=runtime_only))
    elif suffix in JS_SUFFIXES:
        yield from dict.fromkeys(_js_reexport_imports(path, source, files, read_source, tsconfig=tsconfig))


_GO_KEYWORDS = frozenset({
    "break", "case", "chan", "const", "continue", "default", "defer", "else",
    "fallthrough", "for", "func", "go", "goto", "if", "import", "interface",
    "map", "package", "range", "return", "select", "struct", "switch", "type", "var",
})
_GO_IGNORED_DECLS = frozenset({"_", "init", "main"})
_GO_SEMI_KEYWORDS = frozenset({"break", "continue", "fallthrough", "return"})
_GO_SEMI_PUNCT = frozenset({")", "]", "}", "++", "--"})
_GO_TOKEN_RE = re.compile(
    r"//[^\n]*"
    r"|/\*[\s\S]*?\*/"
    r"|`[^`]*`"
    r'|"(?:\\.|[^"\\\n])*"'
    r"|'(?:\\.|[^'\\\n])*'"
    r"|0[xX][0-9a-fA-F_]+(?:\.[0-9a-fA-F_]*)?(?:[pP][+-]?[0-9_]+)?i?"
    r"|0[bB][01_]+i?"
    r"|0[oO][0-7_]+i?"
    r"|\d[\d_]*(?:\.[\d_]*)?(?:[eE][+-]?[\d_]+)?i?"
    r"|:=|\.\.\.|\+\+|--"
    r"|\n"
    r"|[A-Za-z_]\w*"
    r"|[{}()\[\].,;=:*&<>!+\-/%|^~?]"
)


def _go_is_ident(tok):
    return bool(tok) and (tok[0].isalpha() or tok[0] == "_") and tok not in _GO_KEYWORDS


def _go_tokens(source):
    tokens = []
    pairs = {}
    stack = []
    matching = {")": "(", "]": "[", "}": "{"}

    def ends_statement(prev):
        if not prev or prev == ";":
            return False
        ch = prev[0]
        if ch.isalpha() or ch == "_":
            return prev not in _GO_KEYWORDS or prev in _GO_SEMI_KEYWORDS
        return ch in ('"', "`", "'") or ch.isdigit() or prev in _GO_SEMI_PUNCT

    for match in _GO_TOKEN_RE.finditer(source):
        tok = match.group(0)
        if tok.startswith("//"):
            continue
        if tok.startswith("/*"):
            if "\n" in tok and tokens and ends_statement(tokens[-1]):
                tokens.append(";")
            continue
        if tok == "\n":
            if tokens and ends_statement(tokens[-1]):
                tokens.append(";")
            continue
        ch = tok[0]
        if ch in ('"', "`", "'") or ch.isdigit():
            tok = tok if ch in ('"', "`") and len(tok) <= 256 and "\n" not in tok else "0"
        idx = len(tokens)
        tokens.append(tok)
        if tok in ("(", "[", "{"):
            stack.append((tok, idx))
        elif tok in matching:
            want = matching[tok]
            while stack and stack[-1][0] != want:
                stack.pop()
            if stack:
                pairs[stack.pop()[1]] = idx
    return tokens, pairs


def _go_import_binding(spec_token):
    if len(spec_token) < 2 or spec_token[0] not in ('"', "`"):
        return None
    parts = [part for part in spec_token[1:-1].split("/") if part]
    if not parts:
        return None
    name = parts[-2] if len(parts) >= 2 and re.fullmatch(r"v\d+", parts[-1]) else parts[-1]
    return name if _go_is_ident(name) and name != "_" else None


def _go_split_commas(tokens, pairs, start, end):
    segments = []
    seg_start = start
    i = start
    while i < end:
        tok = tokens[i]
        if tok == ",":
            if seg_start < i:
                segments.append((seg_start, i))
            i += 1
            seg_start = i
        elif tok in ("(", "[", "{") and i in pairs:
            i = pairs[i] + 1
        else:
            i += 1
    if seg_start < end:
        segments.append((seg_start, end))
    return segments


def _go_split_semis(tokens, pairs, start, end):
    stmts = []
    stmt_start = start
    i = start
    while i < end:
        tok = tokens[i]
        if tok == ";":
            if stmt_start < i:
                stmts.append((stmt_start, i))
            i += 1
            stmt_start = i
        elif tok in ("(", "[", "{") and i in pairs:
            i = pairs[i] + 1
        else:
            i += 1
    if stmt_start < end:
        stmts.append((stmt_start, end))
    return stmts


def _go_record_ref(tokens, i, scopes, refs):
    tok = tokens[i]
    if not _go_is_ident(tok) or tok in _GO_IGNORED_DECLS:
        return
    if i > 0 and tokens[i - 1] in (".", "goto", "break", "continue"):
        return
    if any(tok in scope for scope in scopes):
        return
    refs.add(tok)


def _go_parse_param_list(tokens, pairs, start, end, scopes, refs):
    segments = _go_split_commas(tokens, pairs, start, end)
    named = False
    for s, e in segments:
        if s < e and _go_is_ident(tokens[s]) and e - s >= 2:
            nxt = tokens[s + 1]
            if nxt != "." and (nxt != "[" or (s + 1 in pairs and pairs[s + 1] + 1 < e)):
                named = True
                break
    locals_found = set()
    if named:
        for s, e in segments:
            if s < e and _go_is_ident(tokens[s]) and tokens[s] != "_":
                locals_found.add(tokens[s])
            if s + 1 < e:
                _go_scan_expr(tokens, pairs, s + 1, e, scopes, refs)
    else:
        for s, e in segments:
            _go_scan_expr(tokens, pairs, s, e, scopes, refs)
    return locals_found


def _go_scan_struct_body(tokens, pairs, start, end, scopes, refs):
    for s, e in _go_split_semis(tokens, pairs, start, end):
        if e > s and tokens[e - 1][:1] in ('"', "`"):
            e -= 1
        if s >= e:
            continue
        # Detect embedded field: [*][pkg.]Type[TypeArgs]
        j = s + (tokens[s] == "*")
        if j < e and _go_is_ident(tokens[j]):
            j += 1
            if j + 1 < e and tokens[j] == "." and _go_is_ident(tokens[j + 1]):
                j += 2
            if j < e and tokens[j] == "[" and j in pairs:
                j = pairs[j] + 1
            if j == e:
                _go_scan_expr(tokens, pairs, s, e, scopes, refs)
                continue
        # Named field(s): f1, f2 Type
        j = s
        while j < e and _go_is_ident(tokens[j]):
            j += 1
            if j < e and tokens[j] == ",":
                j += 1
            else:
                break
        _go_scan_expr(tokens, pairs, j, e, scopes, refs)


def _go_scan_interface_body(tokens, pairs, start, end, scopes, refs):
    for s, e in _go_split_semis(tokens, pairs, start, end):
        if s + 1 < e and _go_is_ident(tokens[s]) and tokens[s + 1] == "(" and s + 1 in pairs:
            _go_scan_func_sig(tokens, pairs, s + 1, e, scopes, refs)
        else:
            _go_scan_expr(tokens, pairs, s, e, scopes, refs)


def _go_find_func_body(tokens, pairs, i, end):
    while i < end and tokens[i] not in ("{", ";"):
        if tokens[i] in ("struct", "interface") and i + 1 < end and tokens[i + 1] == "{" and i + 1 in pairs:
            i = pairs[i + 1] + 1
        elif tokens[i] in ("(", "[", "{") and i in pairs:
            i = pairs[i] + 1
        else:
            i += 1
    return i


def _go_scan_func_sig(tokens, pairs, i, end, scopes, refs):
    type_params = set()
    if i < end and tokens[i] == "[" and i in pairs:
        type_params.update(_go_parse_param_list(tokens, pairs, i + 1, pairs[i], scopes, refs))
        i = pairs[i] + 1
    sig_scopes = [*scopes, type_params]
    fn_scope = set(type_params)
    if i < end and tokens[i] == "(" and i in pairs:
        fn_scope.update(_go_parse_param_list(tokens, pairs, i + 1, pairs[i], sig_scopes, refs))
        i = pairs[i] + 1
    if i < end and tokens[i] == "(" and i in pairs:
        fn_scope.update(_go_parse_param_list(tokens, pairs, i + 1, pairs[i], sig_scopes, refs))
        i = pairs[i] + 1
    elif i < end and tokens[i] not in ("{", ";", ")", ",", "}"):
        ret_start = i
        while i < end and tokens[i] not in ("{", ";", ")", ",", "}"):
            if tokens[i] in ("struct", "interface") and i + 1 < end and tokens[i + 1] == "{" and i + 1 in pairs:
                i = pairs[i + 1] + 1
            elif tokens[i] in ("(", "[", "{") and i in pairs:
                i = pairs[i] + 1
            else:
                i += 1
        _go_scan_expr(tokens, pairs, ret_start, i, sig_scopes, refs)
    return i, fn_scope


def _go_literal_keys_are_fields(tokens, start, brace_idx):
    j = brace_idx - 1
    if j >= start and tokens[j] == "]":
        depth = 1
        j -= 1
        while j >= start and depth > 0:
            if tokens[j] == "]":
                depth += 1
            elif tokens[j] == "[":
                depth -= 1
            j -= 1
        if j < start or not _go_is_ident(tokens[j]):
            return False
    if j >= start and _go_is_ident(tokens[j]):
        j -= 1
        while j >= start + 1 and tokens[j] == "." and _go_is_ident(tokens[j - 1]):
            j -= 2
        while j >= start and tokens[j] == "*":
            j -= 1
        if j >= start and tokens[j] == "]":
            return False
        return True
    return j >= start and tokens[j] in ("}", "{", ",", ":")


def _go_scan_expr(tokens, pairs, start, end, scopes, refs):
    i = start
    while i < end:
        tok = tokens[i]
        if tok == "func":
            i += 1
            i, fn_scope = _go_scan_func_sig(tokens, pairs, i, end, scopes, refs)
            if i < end and tokens[i] == "{" and i in pairs:
                scopes.append(fn_scope)
                _go_scan_block(tokens, pairs, i + 1, pairs[i], scopes, refs)
                scopes.pop()
                i = pairs[i] + 1
            continue
        if tok == "struct" and i + 1 < end and tokens[i + 1] == "{" and i + 1 in pairs:
            _go_scan_struct_body(tokens, pairs, i + 2, pairs[i + 1], scopes, refs)
            i = pairs[i + 1] + 1
            continue
        if tok == "interface" and i + 1 < end and tokens[i + 1] == "{" and i + 1 in pairs:
            _go_scan_interface_body(tokens, pairs, i + 2, pairs[i + 1], scopes, refs)
            i = pairs[i + 1] + 1
            continue
        if tok == "{" and i in pairs:
            if _go_literal_keys_are_fields(tokens, start, i):
                for s, e in _go_split_commas(tokens, pairs, i + 1, pairs[i]):
                    if s + 1 < e and _go_is_ident(tokens[s]) and tokens[s + 1] == ":":
                        _go_scan_expr(tokens, pairs, s + 2, e, scopes, refs)
                    else:
                        _go_scan_expr(tokens, pairs, s, e, scopes, refs)
            else:
                _go_scan_expr(tokens, pairs, i + 1, pairs[i], scopes, refs)
            i = pairs[i] + 1
            continue
        _go_record_ref(tokens, i, scopes, refs)
        i += 1


def _go_var_const_spec(tokens, pairs, start, end):
    names = []
    i = start
    while i < end and _go_is_ident(tokens[i]):
        if tokens[i] != "_":
            names.append(tokens[i])
        i += 1
        if i < end and tokens[i] == ",":
            i += 1
        else:
            break
    return names, i


def _go_find_short_decl(tokens, pairs, start, end):
    i = start
    while i < end:
        tok = tokens[i]
        if tok == ":=":
            return i
        if tok in ("(", "[", "{") and i in pairs:
            i = pairs[i] + 1
        else:
            i += 1
    return None


def _go_scan_stmt_clause(tokens, pairs, start, end, scopes, refs):
    if start >= end:
        return
    if tokens[start] in ("var", "const"):
        i = start + 1
        specs = (_go_split_semis(tokens, pairs, i + 1, pairs[i])
                 if i < end and tokens[i] == "(" and i in pairs else [(i, end)])
        for s, e in specs:
            names, rest = _go_var_const_spec(tokens, pairs, s, e)
            _go_scan_expr(tokens, pairs, rest, e, scopes, refs)
            scopes[-1].update(names)
        return
    if tokens[start] == "type":
        i = start + 1
        specs = (_go_split_semis(tokens, pairs, i + 1, pairs[i])
                 if i < end and tokens[i] == "(" and i in pairs else [(i, end)])
        for s, e in specs:
            if s < e and _go_is_ident(tokens[s]):
                name = tokens[s]
                rest = s + 1
                type_scope = set()
                if rest < e and tokens[rest] == "[" and rest in pairs:
                    type_scope.update(_go_parse_param_list(tokens, pairs, rest + 1, pairs[rest], scopes, refs))
                    rest = pairs[rest] + 1
                if type_scope:
                    scopes.append(type_scope)
                _go_scan_expr(tokens, pairs, rest, e, scopes, refs)
                if type_scope:
                    scopes.pop()
                if name != "_":
                    scopes[-1].add(name)
        return
    colon_eq = _go_find_short_decl(tokens, pairs, start, end)
    if colon_eq is not None:
        _go_scan_expr(tokens, pairs, colon_eq + 1, end, scopes, refs)
        for j in range(start, colon_eq):
            if _go_is_ident(tokens[j]) and tokens[j] != "_":
                scopes[-1].add(tokens[j])
        return
    _go_scan_expr(tokens, pairs, start, end, scopes, refs)


def _go_find_stmt_body(tokens, pairs, start, end, kw):
    j = start
    has_short_decl = False
    has_range = False
    has_type_switch = False
    while j < end:
        tok = tokens[j]
        if tok == ";":
            has_short_decl = False
            has_range = False
            has_type_switch = False
            j += 1
            continue
        if tok == ":=":
            has_short_decl = True
            j += 1
            continue
        if tok == "range":
            has_range = True
            j += 1
            continue
        if tok == "(" and j in pairs:
            if j >= 1 and tokens[j - 1] == "." and j + 2 == pairs[j] and tokens[j + 1] == "type":
                has_type_switch = True
            j = pairs[j] + 1
            continue
        if tok == "[" and j in pairs:
            j = pairs[j] + 1
            continue
        if tok in ("struct", "interface") and j + 1 < end and tokens[j + 1] == "{" and j + 1 in pairs:
            j = pairs[j + 1] + 1
            continue
        if tok == "{" and j in pairs:
            after = pairs[j] + 1
            if after < end and tokens[after] not in (";", "else", "}"):
                j = after
                continue
            if (after < end and tokens[after] == ";" and has_short_decl
                    and not has_range and not (kw == "switch" and has_type_switch)):
                j = after
                continue
            return j
        j += 1
    return j


def _go_scan_block(tokens, pairs, start, end, scopes, refs):
    scopes.append(set())
    in_case = False
    try:
        i = start
        while i < end:
            tok = tokens[i]
            if tok == ";":
                i += 1
                continue
            if tok == "{" and i in pairs:
                _go_scan_block(tokens, pairs, i + 1, pairs[i], scopes, refs)
                i = pairs[i] + 1
                continue
            if tok == "case":
                if in_case:
                    scopes.pop()
                scopes.append(set())
                in_case = True
                j = i + 1
                while j < end and tokens[j] != ":":
                    j = pairs[j] + 1 if tokens[j] in ("(", "[", "{") and j in pairs else j + 1
                _go_scan_stmt_clause(tokens, pairs, i + 1, j, scopes, refs)
                i = j + 1
                continue
            if tok == "default" and i + 1 < end and tokens[i + 1] == ":":
                if in_case:
                    scopes.pop()
                scopes.append(set())
                in_case = True
                i += 2
                continue
            if _go_is_ident(tok) and i + 1 < end and tokens[i + 1] == ":":
                i += 2
                continue
            if tok in ("if", "for", "switch", "select"):
                stmt_scope = set()
                scopes.append(stmt_scope)
                try:
                    j = _go_find_stmt_body(tokens, pairs, i + 1, end, tok)
                    for cs, ce in _go_split_semis(tokens, pairs, i + 1, j):
                        _go_scan_stmt_clause(tokens, pairs, cs, ce, scopes, refs)
                    if j < end and tokens[j] == "{" and j in pairs:
                        _go_scan_block(tokens, pairs, j + 1, pairs[j], scopes, refs)
                        i = pairs[j] + 1
                    else:
                        i = j
                    while i < end and tokens[i] == "else":
                        i += 1
                        if i < end and tokens[i] == "if":
                            j = _go_find_stmt_body(tokens, pairs, i + 1, end, "if")
                            for cs, ce in _go_split_semis(tokens, pairs, i + 1, j):
                                _go_scan_stmt_clause(tokens, pairs, cs, ce, scopes, refs)
                            if j < end and tokens[j] == "{" and j in pairs:
                                _go_scan_block(tokens, pairs, j + 1, pairs[j], scopes, refs)
                                i = pairs[j] + 1
                            else:
                                i = j
                        elif i < end and tokens[i] == "{" and i in pairs:
                            _go_scan_block(tokens, pairs, i + 1, pairs[i], scopes, refs)
                            i = pairs[i] + 1
                            break
                        else:
                            break
                finally:
                    scopes.pop()
                continue
            # Regular statement up to next top-level `;`
            j = i
            while j < end and tokens[j] != ";":
                j = pairs[j] + 1 if tokens[j] in ("(", "[", "{") and j in pairs else j + 1
            _go_scan_stmt_clause(tokens, pairs, i, j, scopes, refs)
            i = j + 1
    finally:
        if in_case:
            scopes.pop()
        scopes.pop()


@lru_cache(maxsize=512)
def _go_file_summary(source):
    """Return (package_name, pkg_level_declarations, unshadowed_references) for a Go source file."""
    tokens, pairs = _go_tokens(source)
    n = len(tokens)
    package = None
    imports = set()
    declarations = set()
    refs = set()

    # Pass 1: package name, file-scoped import bindings, and package-level declarations.
    i = 0
    while i < n:
        tok = tokens[i]
        if tok == ";":
            i += 1
            continue
        if tok == "package" and package is None and i + 1 < n and _go_is_ident(tokens[i + 1]):
            package = tokens[i + 1] if tokens[i + 1] != "_" else None
            i += 2
            continue
        if tok == "import":
            i += 1
            if i < n and tokens[i] == "(" and i in pairs:
                for s, e in _go_split_semis(tokens, pairs, i + 1, pairs[i]):
                    if s < e and tokens[s][:1] in ('"', "`"):
                        if bound := _go_import_binding(tokens[s]):
                            imports.add(bound)
                    elif s + 1 < e and _go_is_ident(tokens[s]) and tokens[s] not in ("_", "."):
                        imports.add(tokens[s])
                i = pairs[i] + 1
            else:
                j = i
                while j < n and tokens[j] != ";":
                    j += 1
                if i < j and tokens[i][:1] in ('"', "`"):
                    if bound := _go_import_binding(tokens[i]):
                        imports.add(bound)
                elif i + 1 < j and _go_is_ident(tokens[i]) and tokens[i] not in ("_", "."):
                    imports.add(tokens[i])
                i = j + 1
            continue
        if tok == "func":
            i += 1
            if i < n and tokens[i] == "(" and i in pairs:
                # Method declaration: skip receiver and method name.
                i = pairs[i] + 1
                if i < n and _go_is_ident(tokens[i]):
                    i += 1
            elif i < n and _go_is_ident(tokens[i]):
                if tokens[i] not in _GO_IGNORED_DECLS:
                    declarations.add(tokens[i])
                i += 1
            i = _go_find_func_body(tokens, pairs, i, n)
            if i < n and tokens[i] == "{" and i in pairs:
                i = pairs[i] + 1
            continue
        if tok == "type":
            i += 1
            if i < n and tokens[i] == "(" and i in pairs:
                for s, e in _go_split_semis(tokens, pairs, i + 1, pairs[i]):
                    if s < e and _go_is_ident(tokens[s]) and tokens[s] not in _GO_IGNORED_DECLS:
                        declarations.add(tokens[s])
                i = pairs[i] + 1
            else:
                if i < n and _go_is_ident(tokens[i]) and tokens[i] not in _GO_IGNORED_DECLS:
                    declarations.add(tokens[i])
                while i < n and tokens[i] != ";":
                    i = pairs[i] + 1 if tokens[i] in ("(", "[", "{") and i in pairs else i + 1
            continue
        if tok in ("var", "const"):
            i += 1
            if i < n and tokens[i] == "(" and i in pairs:
                for s, e in _go_split_semis(tokens, pairs, i + 1, pairs[i]):
                    names, _ = _go_var_const_spec(tokens, pairs, s, e)
                    declarations.update(name for name in names if name not in _GO_IGNORED_DECLS)
                i = pairs[i] + 1
            else:
                j = i
                while j < n and tokens[j] != ";":
                    j = pairs[j] + 1 if tokens[j] in ("(", "[", "{") and j in pairs else j + 1
                names, _ = _go_var_const_spec(tokens, pairs, i, j)
                declarations.update(name for name in names if name not in _GO_IGNORED_DECLS)
                i = j + 1
            continue
        i = pairs[i] + 1 if tok in ("(", "[", "{") and i in pairs else i + 1

    if not package:
        return None, frozenset(), frozenset()

    # Pass 2: scan top-level expressions and function/method bodies with file+own-decl scope.
    scopes = [imports | declarations]
    i = 0
    while i < n:
        tok = tokens[i]
        if tok == ";":
            i += 1
            continue
        if tok == "package":
            i += 2
            continue
        if tok == "import":
            i += 1
            if i < n and tokens[i] == "(" and i in pairs:
                i = pairs[i] + 1
            else:
                while i < n and tokens[i] != ";":
                    i += 1
            continue
        if tok == "func":
            i += 1
            fn_scope = set()
            if i < n and tokens[i] == "(" and i in pairs:
                fn_scope.update(_go_parse_param_list(tokens, pairs, i + 1, pairs[i], scopes, refs))
                i = pairs[i] + 1
            if i < n and _go_is_ident(tokens[i]):
                i += 1
            sig_end = _go_find_func_body(tokens, pairs, i, n)
            _, sig_locals = _go_scan_func_sig(tokens, pairs, i, sig_end, scopes, refs)
            fn_scope.update(sig_locals)
            i = sig_end
            if i < n and tokens[i] == "{" and i in pairs:
                scopes.append(fn_scope)
                try:
                    _go_scan_block(tokens, pairs, i + 1, pairs[i], scopes, refs)
                finally:
                    scopes.pop()
                i = pairs[i] + 1
            continue
        if tok == "type":
            i += 1
            if i < n and tokens[i] == "(" and i in pairs:
                specs = _go_split_semis(tokens, pairs, i + 1, pairs[i])
                i = pairs[i] + 1
            else:
                j = i
                while j < n and tokens[j] != ";":
                    j = pairs[j] + 1 if tokens[j] in ("(", "[", "{") and j in pairs else j + 1
                specs = [(i, j)]
                i = j + 1
            for s, e in specs:
                if s < e and _go_is_ident(tokens[s]):
                    rest = s + 1
                    type_scope = set()
                    if rest < e and tokens[rest] == "[" and rest in pairs:
                        type_scope.update(_go_parse_param_list(tokens, pairs, rest + 1, pairs[rest], scopes, refs))
                        rest = pairs[rest] + 1
                    if type_scope:
                        scopes.append(type_scope)
                    _go_scan_expr(tokens, pairs, rest, e, scopes, refs)
                    if type_scope:
                        scopes.pop()
            continue
        if tok in ("var", "const"):
            i += 1
            if i < n and tokens[i] == "(" and i in pairs:
                specs = _go_split_semis(tokens, pairs, i + 1, pairs[i])
                i = pairs[i] + 1
            else:
                j = i
                while j < n and tokens[j] != ";":
                    j = pairs[j] + 1 if tokens[j] in ("(", "[", "{") and j in pairs else j + 1
                specs = [(i, j)]
                i = j + 1
            for s, e in specs:
                _, rest = _go_var_const_spec(tokens, pairs, s, e)
                _go_scan_expr(tokens, pairs, rest, e, scopes, refs)
            continue
        i = pairs[i] + 1 if tok in ("(", "[", "{") and i in pairs else i + 1

    return package, frozenset(declarations), frozenset(refs)


def _go_same_package_siblings(path, source, files, read_source, *, files_in_directory=None):
    if path.endswith("_test.go"):
        return
    pkg, _, refs = _go_file_summary(source)
    if not pkg or not refs:
        return
    parent = posixpath.dirname(path)
    members = (files_in_directory(parent) if files_in_directory is not None else
               (p for p in files if posixpath.dirname(p) == parent))
    for sibling in members:
        if sibling == path or not sibling.endswith(".go") or sibling.endswith("_test.go"):
            continue
        sibling_source = read_source(sibling)
        if not sibling_source:
            continue
        sib_pkg, sib_decls, _ = _go_file_summary(sibling_source)
        if sib_pkg == pkg and sib_decls and not refs.isdisjoint(sib_decls):
            yield sibling


def _imports_for(
    path, source, files, go_module, *, runtime_only=False, files_in_directory=None, read_source=None, tsconfig=None
):
    suffix = PurePosixPath(path).suffix
    parent = posixpath.dirname(path)
    if suffix == ".py":
        yield from python_targets(_source_python_modules(path, source, runtime_only), files, path)
    elif suffix in JS_SUFFIXES:
        yield from js_targets(
            (spec for spec, _ in _js_imports(js_tokens(source), runtime_only=runtime_only, include_aliases=True)),
            files,
            path,
            tsconfig=tsconfig,
            read_source=read_source,
        )
    elif suffix == ".go":
        if go_module:
            for statement in re.findall(r"(?m)^\s*import\s*(\([^)]*\)|[^\n]+)", source):
                for spec in re.findall(r'["`]([^"`]+)["`]', statement):
                    if spec == go_module or spec.startswith(go_module + "/"):
                        package = spec[len(go_module):].lstrip("/")
                        members = (files_in_directory(package) if files_in_directory is not None else
                                   (p for p in files if posixpath.dirname(p) == package))
                        yield from (p for p in members if p.endswith(".go") and not p.endswith("_test.go"))
        if read_source is not None:
            yield from _go_same_package_siblings(
                path, source, files, read_source, files_in_directory=files_in_directory,
            )
    elif suffix in {".h", ".c", ".cc", ".cpp"}:
        for spec in re.findall(r'(?m)^\s*#\s*include\s+"([^"]+)"', source):
            local = posixpath.normpath(posixpath.join(parent, spec))
            if local in files:
                yield local
            elif spec in files:
                yield spec


class _TreeFiles:
    def __init__(self, entries, head, *, read_source=None):
        self.entries = entries
        self.head = head
        self.read_source = read_source

    def _directory(self, parts):
        tree = self.head
        for part in parts:
            kind, tree = self.entries(tree).get(part, (None, None))
            if kind != b"tree":
                return {}
        return self.entries(tree)

    def entry(self, path):
        *parts, name = path.split("/")
        kind, oid = self._directory(parts).get(name, (None, None))
        return (None, None) if kind == b"tree" else (kind, oid)

    def __contains__(self, path):
        return self.entry(path)[0] is not None

    def in_directory(self, path):
        for name, (kind, _) in self._directory(path.split("/") if path else ()).items():
            if kind != b"tree":
                yield posixpath.join(path, name)


class _OverlayTreeFiles:
    """In-memory file view overlaying a per-head blob delta onto a pre-warmed base tree."""

    __slots__ = ("_base", "_base_dirs", "_changed", "_added_dirs", "_deleted_dirs", "read_source")

    def __init__(self, base_blobs, base_dirs, changed_blobs, *, read_source=None):
        self._base = base_blobs
        self._base_dirs = base_dirs
        self._changed = changed_blobs
        self._added_dirs = None
        self._deleted_dirs = None
        self.read_source = read_source

    def entry(self, path):
        if path in self._changed:
            oid = self._changed[path]
            return (b"blob", oid) if oid is not None else (None, None)
        oid = self._base.get(path)
        return (b"blob", oid) if oid is not None else (None, None)

    def __contains__(self, path):
        return self.entry(path)[0] is not None

    def _ensure_dir_deltas(self):
        if self._added_dirs is not None:
            return
        added = {}
        deleted = {}
        for path, oid in self._changed.items():
            parent = posixpath.dirname(path)
            if oid is None:
                deleted.setdefault(parent, set()).add(path)
            elif path not in self._base:
                added.setdefault(parent, set()).add(path)
        self._added_dirs = added
        self._deleted_dirs = deleted

    def in_directory(self, path):
        base_files = self._base_dirs.get(path, ())
        if not self._changed:
            yield from base_files
            return
        self._ensure_dir_deltas()
        deleted = self._deleted_dirs.get(path)
        added = self._added_dirs.get(path)
        if not deleted and not added:
            yield from base_files
            return
        for item in base_files:
            if not deleted or item not in deleted:
                yield item
        if added:
            for item in sorted(added):
                yield item


def _is_test_only_path(path: str) -> bool:
    norm = path.lstrip("./")
    parts = norm.split("/")
    fname = parts[-1] if parts else ""
    return (
        norm.startswith(("test/", "tests/"))
        or any(p in ("test", "tests") for p in parts[:-1])
        or fname.startswith("test_")
        or fname.endswith("_test.py")
    )


class _MovedTreeFiles:
    """File view where deleted moved providers resolve at their old paths to their landed sources."""

    def __init__(self, files, moved_old_to_new):
        self._files = files
        self._moved = dict(moved_old_to_new)
        self._synthetic_inits = {
            str(parent / "__init__.py")
            for old in self._moved if old.endswith(".py")
            for parent in PurePosixPath(old).parents if str(parent) != "."
        }

    def __contains__(self, path):
        return path in self._files or path in self._moved or path in self._synthetic_inits

    def read_source(self, path):
        if path in self._moved:
            return self._files.read_source(self._moved[path])
        if path in self._files:
            return self._files.read_source(path)
        if path in self._synthetic_inits:
            return ""
        return None


class _TransientGitError(Exception):
    """Raised when git fails or times out so lru_cache does not cache empty results."""


_CACHE_MISSING = object()


class _SingleFlightCache:
    """Thread-safe bounded cache with lock-free read hits and single-flight miss dedup."""

    __slots__ = ("_fn", "_maxsize", "_lock", "_cache", "_inflight")

    def __init__(self, fn, *, maxsize: int = 512):
        self._fn = fn
        self._maxsize = max(1, int(maxsize))
        self._lock = threading.Lock()
        self._cache: dict = {}
        self._inflight: dict = {}

    def __call__(self, *args, **kwargs):
        key = (args, tuple(sorted(kwargs.items()))) if kwargs else args
        cached = self._cache.get(key, _CACHE_MISSING)
        if cached is not _CACHE_MISSING:
            return cached
        while True:
            with self._lock:
                cached = self._cache.get(key, _CACHE_MISSING)
                if cached is not _CACHE_MISSING:
                    return cached
                event = self._inflight.get(key)
                if event is None:
                    event = threading.Event()
                    self._inflight[key] = event
                    leader = True
                else:
                    leader = False
            if not leader:
                event.wait()
                continue
            try:
                value = self._fn(*args, **kwargs)
            except BaseException:
                with self._lock:
                    self._inflight.pop(key, None)
                    event.set()
                raise
            with self._lock:
                if len(self._cache) >= self._maxsize and key not in self._cache:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[key] = value
                self._inflight.pop(key, None)
                event.set()
            return value

    def cache_clear(self) -> None:
        with self._lock:
            self._cache.clear()


class GitImportGraph:
    def __init__(self, repo):
        self.repo = repo
        self._tree = _SingleFlightCache(self._tree_uncached, maxsize=512)
        self._imports = _SingleFlightCache(self._imports_uncached, maxsize=1024)
        self._blob = _SingleFlightCache(self._blob_uncached, maxsize=512)
        self._go_module = _SingleFlightCache(self._go_module_uncached, maxsize=8)
        self._reachable_imports = _SingleFlightCache(self._reachable_imports_uncached, maxsize=256)
        self._candidates_imports = _SingleFlightCache(self._candidates_imports_uncached, maxsize=256)
        self._edges_cached = _SingleFlightCache(self._edges_uncached, maxsize=2048)
        self._blob_imports = _SingleFlightCache(self._blob_imports_base_uncached, maxsize=8192)
        self._blob_py_modules = _SingleFlightCache(self._blob_py_modules_uncached, maxsize=8192)
        self._head_diffs = _SingleFlightCache(self._head_diff_uncached, maxsize=512)
        self._prewarm_lock = threading.Lock()
        self._base_head: str | None = None
        self._base_blobs: dict[str, str] = {}
        self._base_dir_index: dict[str, tuple[str, ...]] = {}
        self._batch_lock = threading.Lock()
        self._batch_pool: list[subprocess.Popen[bytes]] = []
        self._batch_pool_max = 8
        self._batch_sem = threading.BoundedSemaphore(self._batch_pool_max)
        self._batch_procs: set[subprocess.Popen[bytes]] = set()
        self._finalizer = weakref.finalize(self, self._terminate_procs_ref, self._batch_procs)

    @staticmethod
    def _terminate_procs_ref(procs: set[subprocess.Popen[bytes]]) -> None:
        for proc in list(procs):
            GitImportGraph._terminate_proc_ref(proc)
        procs.clear()

    @staticmethod
    def _terminate_proc_ref(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def close(self) -> None:
        with self._batch_lock:
            procs = list(self._batch_procs)
            self._batch_pool.clear()
            self._batch_procs.clear()
        for proc in procs:
            self._terminate_proc_ref(proc)

    def _borrow_batch_proc(self) -> subprocess.Popen[bytes]:
        self._batch_sem.acquire()
        try:
            with self._batch_lock:
                while self._batch_pool:
                    proc = self._batch_pool.pop()
                    if proc.poll() is None:
                        return proc
                    self._batch_procs.discard(proc)
            try:
                proc = subprocess.Popen(
                    ["git", "cat-file", "--batch"],
                    cwd=self.repo,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise _TransientGitError() from exc
            with self._batch_lock:
                self._batch_procs.add(proc)
            return proc
        except BaseException:
            self._batch_sem.release()
            raise

    def _return_batch_proc(self, proc: subprocess.Popen[bytes], *, broken: bool = False) -> None:
        try:
            if broken or proc.poll() is not None:
                with self._batch_lock:
                    self._batch_procs.discard(proc)
                self._terminate_proc_ref(proc)
                return
            with self._batch_lock:
                if len(self._batch_pool) < self._batch_pool_max:
                    self._batch_pool.append(proc)
                    return
                self._batch_procs.discard(proc)
            self._terminate_proc_ref(proc)
        finally:
            self._batch_sem.release()

    def _cat_file_blob(self, oid: str) -> bytes:
        for _attempt in range(2):
            proc = self._borrow_batch_proc()
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(f"{oid}\n".encode("ascii"))
                proc.stdin.flush()
                header = proc.stdout.readline()
                if not header:
                    raise OSError("EOF from git cat-file --batch")
                parts = header.strip().split()
                if len(parts) < 3 or parts[1] == b"missing":
                    self._return_batch_proc(proc)
                    raise _TransientGitError()
                size = int(parts[2])
                data = proc.stdout.read(size)
                trail = proc.stdout.read(1)
                if len(data) != size or trail != b"\n":
                    raise OSError("short read from git cat-file --batch")
                self._return_batch_proc(proc)
                return data
            except _TransientGitError:
                raise
            except (OSError, ValueError):
                self._return_batch_proc(proc, broken=True)
        return self._git("cat-file", "blob", oid)

    def _git(self, *args, ok_codes=(0,), input=None, env=None):
        try:
            result = subprocess.run(["git", *args], cwd=self.repo, capture_output=True,
                                    input=input, env=env, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise _TransientGitError() from exc
        if result.returncode not in ok_codes:
            raise _TransientGitError()
        return result.stdout

    def _tree_uncached(self, head):
        entries = self._git("ls-tree", "-z", "--full-tree", head).split(b"\0")
        tree = {}
        for entry in filter(None, entries):
            info, _, path = entry.partition(b"\t")
            _, kind, oid = info.split()
            tree[path.decode("utf-8", errors="surrogateescape")] = kind, oid.decode("ascii")
        return tree

    def prewarm(self, head: str | None = None, *, max_files: int = 2000) -> int:
        """Pre-warm the base tree and blob-keyed import cache once at ``head`` (default ``HEAD``).

        Eliminates synchronous per-worker ``git ls-tree`` and AST-walk stalls on ``/decision``
        ``kind='read'`` by serving per-worker ``edges(head, ...)`` as an O(1) overlay over
        the pre-warmed base adjacency map.
        """
        with self._prewarm_lock:
            try:
                eff_head = (
                    head.strip()
                    if isinstance(head, str) and head.strip()
                    else self._git("rev-parse", "--verify", "HEAD").decode("ascii").strip()
                )
                if not eff_head:
                    return 0
                if self._base_head == eff_head and self._base_blobs:
                    return len(self._base_blobs)
                raw = self._git("ls-tree", "-r", "-z", "--full-tree", eff_head)
            except (_TransientGitError, UnicodeDecodeError):
                return 0
            blobs: dict[str, str] = {}
            dirs: dict[str, list[str]] = {}
            for entry in filter(None, raw.split(b"\0")):
                info, _, raw_path = entry.partition(b"\t")
                parts = info.split()
                if len(parts) < 3 or parts[1] != b"blob":
                    continue
                path = raw_path.decode("utf-8", errors="surrogateescape")
                oid = parts[2].decode("ascii")
                blobs[path] = oid
                dirs.setdefault(posixpath.dirname(path), []).append(path)
            dir_index = {d: tuple(sorted(items)) for d, items in dirs.items()}
            self._base_head = eff_head
            self._base_blobs = blobs
            self._base_dir_index = dir_index
            self._blob_imports.cache_clear()
            self._blob_py_modules.cache_clear()
            self._head_diffs.cache_clear()
            # Pre-parse non-test source files first, then test source files, up to max_files.
            src_paths = [p for p in blobs if PurePosixPath(p).suffix in _SOURCE_SUFFIXES]
            src_paths.sort(key=lambda p: (1 if _is_test_only_path(p) else 0, p.count("/"), p))
            warmed = 0
            for path in src_paths[: max(0, int(max_files))]:
                oid = blobs[path]
                try:
                    self._blob_imports(path, oid, False)
                    warmed += 1
                except _TransientGitError:
                    continue
            return warmed

    def _head_diff_uncached(self, head: str):
        base_head = self._base_head
        if not base_head or head == base_head:
            return {}, frozenset()
        raw = self._git("diff-tree", "--no-commit-id", "-r", "--raw", "-z", base_head, head)
        tokens = raw.split(b"\0")
        changed: dict[str, str | None] = {}
        path_set_changed: set[str] = set()
        idx = 0
        n = len(tokens)
        while idx + 1 < n:
            meta = tokens[idx]
            if not meta:
                idx += 1
                continue
            path_bytes = tokens[idx + 1]
            idx += 2
            parts = meta.lstrip(b":").split()
            if len(parts) < 5:
                continue
            new_oid = parts[3].decode("ascii", errors="ignore")
            status = parts[4].decode("ascii", errors="ignore")
            path = path_bytes.decode("utf-8", errors="surrogateescape")
            if status.startswith("D") or set(new_oid) == {"0"}:
                changed[path] = None
                path_set_changed.add(path)
            else:
                changed[path] = new_oid
                if status.startswith("A") or path not in self._base_blobs:
                    path_set_changed.add(path)
        return changed, frozenset(path_set_changed)

    def _compute_imports_with_files(self, path, oid, files, *, runtime_only=False, go_module=None):
        source = self._blob(oid) if oid else ""
        if not source:
            return frozenset()

        def _read_target(target):
            if not _safe_path(target):
                return ""
            kind, t_oid = files.entry(target)
            return self._blob(t_oid) if kind == b"blob" and t_oid else ""

        direct = frozenset(_imports_for(
            path, source, files,
            go_module,
            runtime_only=runtime_only,
            files_in_directory=files.in_directory,
            read_source=_read_target,
        ))
        reexports = frozenset(reexport_imports_for(
            path, source, files, _read_target, runtime_only=runtime_only
        ))
        return (direct | reexports) - {path}

    def _blob_imports_base_uncached(self, path: str, oid: str, runtime_only: bool):
        files = _OverlayTreeFiles(self._base_blobs, self._base_dir_index, {})
        go_mod = self._go_module(self._base_head) if (path.endswith(".go") and self._base_head) else None
        return self._compute_imports_with_files(path, oid, files, runtime_only=runtime_only, go_module=go_mod)

    def _blob_py_modules_uncached(self, path: str, oid: str, runtime_only: bool):
        source = self._blob(oid) if oid else ""
        if not source:
            return ()
        return _source_python_modules(path, source, runtime_only)

    def _imports_uncached(self, head, path, *, runtime_only=False):
        if PurePosixPath(path).suffix not in _SOURCE_SUFFIXES:
            return frozenset()
        base_head = self._base_head
        if base_head is not None and self._base_blobs:
            if head == base_head:
                oid = self._base_blobs.get(path)
                if not oid:
                    return frozenset()
                return self._blob_imports(path, oid, bool(runtime_only))
            try:
                changed, path_set_changed = self._head_diffs(head)
            except _TransientGitError:
                changed = None
                path_set_changed = None
            if changed is not None:
                oid = changed[path] if path in changed else self._base_blobs.get(path)
                if not oid:
                    return frozenset()
                base_tree_compatible = (not path_set_changed) or all(
                    _is_test_only_path(p) for p in path_set_changed
                )
                if path not in changed and not (
                    path.endswith(JS_SUFFIXES)
                    and any(
                        posixpath.basename(p).startswith("tsconfig") and p.endswith(".json")
                        for p in changed
                    )
                ):
                    if base_tree_compatible:
                        base_imports = self._blob_imports(path, oid, bool(runtime_only))
                        if not (base_imports & changed.keys()):
                            return base_imports
                    elif path.endswith(".py"):
                        base_imports = self._blob_imports(path, oid, bool(runtime_only))
                        if not (base_imports & changed.keys()):
                            changed_py = frozenset(p for p in path_set_changed if p.endswith(".py"))
                            # _python_reexport_imports only inspects path and its immediate
                            # Python imports, so checking those nodes against added/deleted .py
                            # paths is both exact and bounded to direct imports.
                            if not changed_py or not any(
                                node.endswith(".py")
                                and (node_oid := self._base_blobs.get(node))
                                and any(
                                    python_targets(
                                        self._blob_py_modules(node, node_oid, bool(runtime_only)),
                                        changed_py,
                                        node,
                                    )
                                )
                                for node in (path, *base_imports)
                            ):
                                return base_imports
                files = _OverlayTreeFiles(self._base_blobs, self._base_dir_index, changed)
                go_mod = self._go_module(head) if path.endswith(".go") else None
                return self._compute_imports_with_files(
                    path, oid, files, runtime_only=bool(runtime_only), go_module=go_mod
                )
        files = _TreeFiles(self._tree, head)
        source = self._source_strict(head, path)
        if not source:
            return frozenset()
        read_source = lambda target: self._source_strict(head, target)
        direct = frozenset(_imports_for(path, source, files,
                                        self._go_module(head) if path.endswith(".go") else None,
                                        runtime_only=runtime_only, files_in_directory=files.in_directory,
                                        read_source=read_source))
        reexports = frozenset(reexport_imports_for(path, source, files, read_source, runtime_only=runtime_only))
        return (direct | reexports) - {path}

    def _source_strict(self, head, path):
        if not _safe_path(path):
            return ""
        base_head = self._base_head
        if base_head is not None and self._base_blobs:
            if head == base_head:
                oid = self._base_blobs.get(path)
                return self._blob(oid) if oid else ""
            try:
                changed, _ = self._head_diffs(head)
            except _TransientGitError:
                changed = None
            if changed is not None:
                oid = changed[path] if path in changed else self._base_blobs.get(path)
                return self._blob(oid) if oid else ""
        kind, oid = _TreeFiles(self._tree, head).entry(path)
        return self._blob(oid) if kind == b"blob" else ""

    def source(self, head, path):
        try:
            return self._source_strict(head, path)
        except _TransientGitError:
            return ""

    def changed_path_origins(self, base, head):
        try:
            self._git("merge-base", "--is-ancestor", base, head)
            raw = self._git("log", "--first-parent", "-m", "--reverse", "--find-renames=30%",
                            "--name-status", "-z", "--format=", f"{base}..{head}", "--")
            diff_raw = self._git("diff", "--name-only", "-z", base, head, "--")
            diff_paths = {p for p in diff_raw.decode("utf-8", errors="surrogateescape").split("\0") if p}
        except _TransientGitError:
            raw = self._git("diff", "--find-renames=30%", "--name-status", "-z", base, head, "--")
            diff_paths = None
        entries = iter(raw.decode("utf-8", errors="surrogateescape").split("\0"))
        origins = {}
        for status in entries:
            if not status:
                continue
            previous = next(entries)
            if status.startswith("R"):
                path = next(entries)
                origins[path] = origins.pop(previous, previous)
            elif status.startswith("C"):
                path = next(entries)
                origins.setdefault(path, path)
            else:
                origins.setdefault(previous, previous)
        if diff_paths is not None:
            origins = {path: previous for path, previous in origins.items()
                       if path in diff_paths or previous in diff_paths}
        return origins

    def _structural_reader_candidates(self, head, targets, globs, *, python):
        stems, packages = set(), set()
        for target in map(PurePosixPath, targets):
            stems.add(target.stem)
            if target.stem == ("__init__" if python else "index"):
                if target.parent.name:
                    stems.add(target.parent.name)
                packages.add(target.parent)
        prefix = "" if python else "/"
        patterns = "".join(f"{prefix}{stem}\n" for stem in sorted(stems))
        flags = ("-F", "-f", "-", "--and", "-e", "from") if python else ("-F", "-f", "-")
        candidates = self._structural_grep(head, flags, globs,
                                           input=patterns.encode("utf-8", errors="surrogateescape"))
        if packages:
            paths = globs if PurePosixPath(".") in packages else [f":(top,literal){p}" for p in sorted(packages)]
            flags = ("-F", "-e", "from") if python else ("-F", "-e", "import", "-e", "export")
            candidates.update(self._structural_grep(head, flags, paths))
        return {path for path in candidates if _safe_path(path)
                and (path.endswith(".py") if python else is_structural_js(path))}

    def _structural_grep(self, head, flags, paths, **kwargs):
        raw = self._git("grep", "-l", "-z", "--no-textconv", *flags, head, "--", *paths,
                        ok_codes=(0, 1), **kwargs)
        return {entry.partition(b":")[2].decode("utf-8", errors="surrogateescape")
                for entry in raw.split(b"\0") if entry}

    def _structural_blob_ids(self, head):
        raw = self._git("ls-tree", "-r", "-l", "-z", "--full-tree", head)
        blobs = {}
        for entry in filter(None, raw.split(b"\0")):
            info, _, path = entry.partition(b"\t")
            _, kind, oid, size = info.split()
            if kind == b"blob" and int(size) <= 512_000:
                blobs[path.decode("utf-8", errors="surrogateescape")] = oid
        return blobs

    def _structural_blobs(self, oids):
        if not oids:
            return {}
        raw = self._git("cat-file", "--batch", input=b"\n".join(oids) + b"\n")
        sources = {}
        offset = 0
        for oid in oids:
            boundary = raw.find(b"\n", offset)
            header = raw[offset:boundary].split()
            if boundary < 0 or len(header) != 3 or header[:2] != [oid, b"blob"]:
                raise _TransientGitError()
            end = boundary + 1 + int(header[2])
            if raw[end:end + 1] != b"\n":
                raise _TransientGitError()
            sources[oid] = raw[boundary + 1:end].decode("utf-8", errors="replace")
            offset = end + 1
        return sources

    def structural_readers(self, head, providers):
        """Find candidate readers through the same maximum depth as structural binding resolution."""
        files = _TreeFiles(self._tree, head)
        imports = {}
        blobs = None
        python_fallback = None
        seen = set(providers)
        frontier = seen.copy()
        # Landed Python imports cannot ascend past the first directory or leave their regular package.
        py_roots = {path.partition("/")[0] for path in seen if "/" in path and path.endswith(".py")}
        py_globs = [":(top,glob)" + re.sub(r"([*?\[])", r"\\\1", root) + "/**/*.py"
                    for root in sorted(py_roots)]
        js_globs = ("*.js", "*.mjs", "*.ts", "*.tsx")
        for _ in range(_STRUCTURAL_IMPORT_HOPS):
            if not frontier:
                break
            py = {path for path in frontier if path.endswith(".py")}
            js = {path for path in frontier if is_structural_js(path)}
            candidates = set()
            if py and py_globs:
                candidates.update(self._structural_reader_candidates(head, py, py_globs, python=True))
                if python_fallback is None:
                    # AST normalizes Unicode module names; a continued import can split the raw operand.
                    flags = ("-E", "-e", b"(^|[;\r])[[:space:]]*from([[:space:]].*[\x80-\xff]|.*\\\\[[:space:]]*$)")
                    python_fallback = self._structural_grep(head, flags, py_globs,
                                                           env={**os.environ, "LC_ALL": "C"})
                candidates.update(path for path in python_fallback if _safe_path(path))
            if js:
                candidates.update(self._structural_reader_candidates(head, js, js_globs, python=False))
            candidates -= seen
            if not candidates:
                break
            if blobs is None:
                blobs = self._structural_blob_ids(head)
            fresh = candidates - imports.keys()
            sources = self._structural_blobs(sorted({blobs[path] for path in fresh if path in blobs}))
            for path in fresh:
                source = sources.get(blobs.get(path), "")
                if path.endswith(".py"):
                    tree = _python_tree(source)
                    imports[path] = {
                        _python_import_target(path, node, files, landed=True)
                        for node in tree.body if isinstance(node, ast.ImportFrom)
                    } if tree else set()
                else:
                    tokens, _ = js_structural_tokens(source, path)
                    specs = (
                        spec
                        for spec, _ in _js_imports(
                            tokens or (), runtime_only=True, structural=True, include_aliases=True
                        )
                    )
                    imports[path] = set(js_targets(specs, files, path, structural=True))
            frontier = {path for path in candidates if imports[path] & frontier}
            seen |= frontier
        return seen - providers

    def structural_calls(self, head, path, *, unique=True, include_opaque=False):
        try:
            source = self._source_strict(head, path)
            files = _TreeFiles(self._tree, head, read_source=lambda target: self._source_strict(head, target))
            if is_structural_js(path):
                return _js_file_structural_calls(path, source, files, unique=unique)
            if path.endswith(".py"):
                calls = _python_named_calls(path, source, files, landed=True, include_opaque=include_opaque)
                return list(dict.fromkeys(calls) if unique else calls)
        except _TransientGitError:
            pass
        return []

    def _blob_uncached(self, oid):
        source = self._cat_file_blob(oid)
        return source.decode("utf-8", errors="replace") if len(source) <= 512 * 1024 else ""

    def _go_module_uncached(self, head):
        kind, oid = _TreeFiles(self._tree, head).entry("go.mod")
        if kind != b"blob":
            return None
        match = re.search(rb"(?m)^module\s+(\S+)", self._cat_file_blob(oid))
        return match[1].decode("utf-8", errors="replace") if match else None

    def _reachable_imports_uncached(self, head, provider):
        seen = {provider}
        pending = deque([(provider, 0)])
        while pending:
            path, depth = pending.popleft()
            for dep in self._imports(head, path, runtime_only=True):
                if dep in seen:
                    continue
                seen.add(dep)
                if depth + 1 < _CYCLE_MAX_DEPTH:
                    pending.append((dep, depth + 1))
        return frozenset(seen - {provider})

    def reaches(self, head, provider, reader):
        if not head:
            return False
        try:
            return reader in self._reachable_imports(head, provider)
        except _TransientGitError:
            return False

    def retained_reexport_edges(self, head, path, modules):
        if not head or not path or not modules:
            return frozenset()
        suffix = PurePosixPath(path).suffix
        if suffix != ".py" and suffix not in JS_SUFFIXES:
            return frozenset()
        try:
            files = _TreeFiles(self._tree, head)
            source = self._source_strict(head, path)
            if not source:
                return frozenset()
            allowed = frozenset(modules)
            if suffix == ".py":
                return frozenset(_python_reexport_imports(
                    path, source, files, lambda target: self._source_strict(head, target),
                    allowed_modules=allowed,
                )) - {path}
            return frozenset(_js_reexport_imports(
                path, source, files, lambda target: self._source_strict(head, target),
                allowed_specifiers=allowed,
            )) - {path}
        except _TransientGitError:
            return frozenset()

    def _candidates_imports_uncached(self, head, candidates_key):
        return {path: self._imports(head, path) for path in candidates_key}

    def _edges_uncached(self, head, paths_key, candidates_key, two_hop, expand_candidates=False):
        direct = dict(self._candidates_imports(head, candidates_key)) if candidates_key else {}
        for path in paths_key:
            if path not in direct:
                direct[path] = self._imports(head, path)
        if two_hop:
            seeds = (paths_key | candidates_key) if expand_candidates else paths_key
            for dep in {dep for path in seeds for dep in direct[path]} - direct.keys():
                direct[dep] = self._imports(head, dep)
        return tuple((path, deps) for path, deps in direct.items() if deps)

    def edges(self, head, paths, candidates, *, two_hop=False):
        if not head or not paths:
            return {}
        try:
            items = self._edges_cached(head, frozenset(paths), frozenset(candidates), bool(two_hop), False)
            return dict(items)
        except _TransientGitError:
            return {}

    def undirected_edges(self, head, paths, candidates):
        """Return cached directed edges expanded 1-hop from both ``paths`` and ``candidates``."""
        if not head or not paths:
            return {}
        try:
            items = self._edges_cached(head, frozenset(paths), frozenset(candidates), True, True)
            return dict(items)
        except _TransientGitError:
            return {}

    def undirected_neighbors(self, head, paths, candidates):
        """Return candidate paths within 1-2 undirected local import hops of ``paths``."""
        if not head or not paths or not candidates:
            return frozenset()
        edges = self.undirected_edges(head, paths, candidates)
        return undirected_import_neighbors(paths, candidates, edges)


def undirected_import_neighbors(reader_paths, candidate_paths, edges):
    """Return subset of ``candidate_paths`` within 1-2 undirected local import hops of ``reader_paths``.

    Reuses the directed ``edges`` map (from ``GitImportGraph.edges`` plus dynamic/runtime edges)
    with zero extra git subprocesses:
    - 0-hop: same file
    - 1-hop undirected: ``reader -> writer`` or ``writer -> reader``
    - 2-hop undirected: shared local import (``reader -> m <- writer``),
      directed 2-hop (``reader -> m -> writer``), or reverse 2-hop (``writer -> m -> reader``).
    """
    readers = set(reader_paths)
    if not readers or not candidate_paths:
        return frozenset()
    reader_out = set()
    reader_2hop = set()
    for r in readers:
        outs = edges.get(r, ())
        reader_out.update(outs)
        for m in outs:
            reader_2hop.update(edges.get(m, ()))
    matched = set()
    for w in candidate_paths:
        if w in readers or w in reader_out or w in reader_2hop:
            matched.add(w)
            continue
        w_out = edges.get(w, ())
        if not w_out:
            continue
        if (readers & w_out) or (reader_out & w_out):
            matched.add(w)
            continue
        if any(readers & edges.get(m, ()) for m in w_out if m in edges):
            matched.add(w)
    return frozenset(matched)
