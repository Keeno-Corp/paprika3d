"""Resolve repository-local source imports without importing the source."""

from __future__ import annotations

import ast
from collections import Counter, deque
from functools import lru_cache
from itertools import islice
import os
from pathlib import PurePosixPath
import posixpath
import re
import subprocess
from textwrap import dedent

from swarm_coordinator.js_contract import (
    JS_IDENTIFIER, JS_SUFFIXES, _pairs, _segments, js_structural_tokens, js_tokens,
)

_SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".h", ".c", ".cc", ".cpp"}
_CYCLE_MAX_DEPTH = 8
_STRUCTURAL_IMPORT_HOPS = 9  # Eight re-export barrels plus the terminal provider.
_JS_NAME = re.compile(JS_IDENTIFIER)
_JS_BINDING_ASSIGNMENTS = {"=", "+=", "-=", "*=", "/=", "%=", "**=", "&=", "|=", "^=",
                           "<<=", ">>=", ">>>=", "&&=", "||=", "??="}


def is_typescript(path):
    return path.endswith((".ts", ".tsx")) and not path.endswith(".d.ts")


def is_structural_js(path):
    return path.endswith((".js", ".mjs")) or is_typescript(path)


def _safe_path(path):
    return bool(path and not path.startswith("/") and "\\" not in path
                and not any(part in {"", ".", ".."} for part in path.split("/")))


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
            elif isinstance(node, ast.ImportFrom) and node.module:
                module = posixpath.normpath(_from_module(node, path)).replace("/", ".")
                references.update(dict.fromkeys(module + "." + alias.name for alias in node.names))
    evidence = {"modules": _bounded_identifiers(modules), "references": _bounded_identifiers(references)}
    if full_write and parsed:
        evidence["replaces_file"] = True
    return evidence


def _bounded_identifiers(values):
    return list(islice((value for value in values if len(value) <= 128), 512))


def _js_imports(tokens, *, runtime_only=False, structural=False):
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
            if path.startswith(("./", "../")) or (structural and path in (".", "..")):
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
    for specifier, clause in _js_imports(tokens, runtime_only=True, structural=True):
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
    escaped_classes = set()
    for i, name in enumerate(tokens):
        if (name not in bindings or (i and tokens[i - 1] in (".", "#"))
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


@lru_cache(maxsize=128)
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


def _python_import_target(path, node, files, *, landed=False):
    if node.level:
        if node.level > len(PurePosixPath(path).parent.parts):
            return None
        base = posixpath.normpath(_from_module(node, path))
        if not _safe_path(base):
            return None
        candidates = (base + ".py", base + "/__init__.py") if node.module else (base + "/__init__.py",)
        targets = [target for target in candidates if target in files]
    elif landed and node.module:
        return _python_absolute_import_target(path, node.module, files)
    else:
        return None
    return targets[0] if len(targets) == 1 else None


def _python_absolute_import_target(path, module, files):
    # Only resolve absolute imports inside the caller's own regular package.
    package = module.partition(".")[0]
    packages = [
        prefix for root in _python_roots(path)
        if path.startswith((prefix := posixpath.join(root, package)) + "/")
        and prefix + "/__init__.py" in files
    ]
    targets = tuple(dict.fromkeys(python_targets([module.replace(".", "/")], files, path)))
    if len(targets) == 1 and any(targets[0].startswith(prefix + "/") for prefix in packages):
        return targets[0]


def _python_imported_submodule(package, name, files):
    if not package.endswith("/__init__.py"):
        return None
    tree, counts = _python_module_bindings(files.read_source(package))
    if tree is None or counts[name] or counts["*"] or counts["__getattr__"]:
        return None
    base = posixpath.join(posixpath.dirname(package), name)
    targets = [target for target in (base + ".py", base + "/__init__.py") if target in files]
    return targets[0] if len(targets) == 1 else None


@lru_cache(maxsize=128)
def _python_module_bindings(source):
    tree = _python_tree(source)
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
    for node in ast.walk(scope):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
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


def _python_resolved_call_nodes(path, tree, files, *, landed, filter_landed=None):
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
                target = _python_import_target(path, node, files, landed=landed)
                if target is None:
                    continue
            for alias in node.names:
                local = alias.asname or alias.name
                bound = local.partition(".")[0]
                if scope_counts[bound] != 1 or bound in excluded:
                    continue
                if isinstance(node, ast.Import):
                    module = _python_absolute_import_target(path, alias.name, files)
                    resolved = (module, None) if module else None
                elif module := _python_imported_submodule(target, alias.name, files):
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
        path, tree, files, landed=True, filter_landed=False,
    ):
        if target != path and any(start <= call.lineno <= end for start, end in ranges):
            if "." not in symbol and _python_class_member_kind(files.read_source(target), symbol) is not None:
                symbol += ".__init__"
            yield target, symbol, ast.get_source_segment(source, call) or symbol, call.lineno


def js_targets(specifiers, files, reader, *, structural=False):
    parent = posixpath.dirname(reader)
    for spec in specifiers:
        if not (spec.startswith(("./", "../")) or (structural and spec in (".", ".."))):
            continue
        base = posixpath.normpath(posixpath.join(parent, spec))
        if structural and base == ".":
            yield from (candidate for ext in JS_SUFFIXES if (candidate := "index" + ext) in files)
            continue
        if not _safe_path(base):
            continue
        if base in files:
            yield base
            if structural and base.endswith(".js"):
                yield from (base[:-3] + ext for ext in (".ts", ".tsx") if base[:-3] + ext in files)
        else:
            js_name = base.removesuffix(".js")
            for ext in JS_SUFFIXES:
                yield from (candidate for candidate in (js_name + ext, base + "/index" + ext) if candidate in files)


def task_references(task):
    # Count explicit code identifiers, not ordinary words or substrings.
    code_name = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
    refs = re.findall(rf"`({code_name})`", task) + re.findall(rf"\b({code_name})(?=\()", task)
    refs += [name for name in re.findall(rf"\b{code_name}\b", task) if "_" in name or "." in name]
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


def _imports_for(path, source, files, go_module, *, runtime_only=False, files_in_directory=None):
    suffix = PurePosixPath(path).suffix
    parent = posixpath.dirname(path)
    if suffix == ".py":
        yield from python_targets(_source_python_modules(path, source, runtime_only), files, path)
    elif suffix in JS_SUFFIXES:
        yield from js_targets((spec for spec, _ in _js_imports(js_tokens(source), runtime_only=runtime_only)),
                              files, path)
    elif suffix == ".go" and go_module:
        for statement in re.findall(r"(?m)^\s*import\s*(\([^)]*\)|[^\n]+)", source):
            for spec in re.findall(r'["`]([^"`]+)["`]', statement):
                if spec == go_module or spec.startswith(go_module + "/"):
                    package = spec[len(go_module):].lstrip("/")
                    members = (files_in_directory(package) if files_in_directory is not None else
                               (p for p in files if posixpath.dirname(p) == package))
                    yield from (p for p in members if p.endswith(".go") and not p.endswith("_test.go"))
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


class GitImportGraph:
    def __init__(self, repo):
        self.repo = repo
        self._tree = lru_cache(maxsize=512)(self._tree_uncached)
        self._imports = lru_cache(maxsize=1024)(self._imports_uncached)
        self._blob = lru_cache(maxsize=512)(self._blob_uncached)
        self._go_module = lru_cache(maxsize=8)(self._go_module_uncached)
        self._reachable_imports = lru_cache(maxsize=256)(self._reachable_imports_uncached)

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

    def _imports_uncached(self, head, path, *, runtime_only=False):
        files = _TreeFiles(self._tree, head)
        if PurePosixPath(path).suffix not in _SOURCE_SUFFIXES:
            return frozenset()
        source = self._source_strict(head, path)
        if not source:
            return frozenset()
        return frozenset(_imports_for(path, source, files,
                                      self._go_module(head) if path.endswith(".go") else None,
                                      runtime_only=runtime_only, files_in_directory=files.in_directory)) - {path}

    def _source_strict(self, head, path):
        if not _safe_path(path):
            return ""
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
                    specs = (spec for spec, _ in _js_imports(tokens or (), runtime_only=True, structural=True))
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
        source = self._git("cat-file", "blob", oid)
        return source.decode("utf-8", errors="replace") if len(source) <= 512 * 1024 else ""

    def _go_module_uncached(self, head):
        kind, oid = _TreeFiles(self._tree, head).entry("go.mod")
        if kind != b"blob":
            return None
        match = re.search(rb"(?m)^module\s+(\S+)", self._git("cat-file", "blob", oid))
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

    def edges(self, head, paths, candidates, *, two_hop=False):
        if not head or not paths:
            return {}
        try:
            direct = {path: self._imports(head, path) for path in set(paths).union(candidates)}
            if two_hop:
                for dep in {dep for path in paths for dep in direct[path]} - direct.keys():
                    direct[dep] = self._imports(head, dep)
            return {path: deps for path, deps in direct.items() if deps}
        except _TransientGitError:
            return {}
