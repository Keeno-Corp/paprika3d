"""General, repo-agnostic behavioral diff and provider test-assertion extraction.

Extracts compact, exact-revision behavioral contracts from real Python code and
test diffs (never docstrings, never task-ID labels, fleet G7 compliant):

1. Code deltas are computed from docstring-stripped Python ASTs, so pure
   docstring edits produce zero behavioral advisories and prose never consumes
   the advisory budget.
2. Class-attribute edits (e.g., lookup tables on a subclass) and private helper
   method edits propagate intra-module to public methods in the same file that
   read those attributes or call those helpers.
3. Changed/added assertions from the provider's passing test diff are matched
   to changed symbols and attached as concrete input->output behavioral evidence.
"""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
import subprocess
from typing import Iterable, Mapping

from swarm_coordinator.import_graph import _python_tree

SOURCE_LIMIT = 512_000
CODE_DELTA_LIMIT = 640
TEST_ASSERTION_LIMIT = 520
ADVISORY_LIMIT = 1300
MAX_SYMBOLS = 10
MAX_ASSERTIONS_PER_SYMBOL = 6
MAX_LOCAL_BINDINGS = 3
MAX_BINDING_CHARS = 120


@dataclass(frozen=True)
class BehavioralAdvisory:
    """Compact exact-revision behavioral contract for a single changed symbol."""

    path: str
    symbol: str
    code_delta: str
    test_assertions: tuple[str, ...] = ()
    test_paths: tuple[str, ...] = ()
    provider_revision: str = ""
    verified_by_tests: bool = False
    fingerprint: str = ""

    def format(self) -> str:
        """Render a compact, repo-agnostic advisory payload (no docstrings)."""
        rev_tag = f" [rev:{self.provider_revision}]" if self.provider_revision else ""
        parts = [f"{self.symbol}{rev_tag}", "Code delta:", self.code_delta]
        if self.test_assertions:
            test_label = ", ".join(self.test_paths[:2])
            header = f"Provider test assertions ({test_label}):" if test_label else "Provider test assertions:"
            parts.append(header)
            parts.extend(self.test_assertions[:MAX_ASSERTIONS_PER_SYMBOL])
        text = "\n".join(parts)
        if len(text) > ADVISORY_LIMIT:
            text = text[: ADVISORY_LIMIT - 4] + "\n..."
        return text


@dataclass(frozen=True)
class _ExtractedAssertion:
    test_path: str
    test_name: str
    text: str
    called_names: frozenset[str]
    qualified_calls: frozenset[str] = frozenset()
    is_modification: bool = False


def is_test_path(path: str) -> bool:
    """Return True if ``path`` looks like a Python test file by standard conventions."""
    norm = path.replace("\\", "/").lstrip("./")
    if not norm.endswith(".py"):
        return False
    parts = norm.split("/")
    filename = parts[-1]
    if filename.startswith("test_") or filename.endswith("_test.py") or filename == "tests.py":
        return True
    return any(part in ("tests", "test") for part in parts[:-1])


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _strip_docstrings_inplace(node: ast.AST) -> None:
    if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and _is_docstring_stmt(body[0]):
            body.pop(0)
            if not body:
                body.append(ast.Pass())
    for child in ast.iter_child_nodes(node):
        _strip_docstrings_inplace(child)


def _parse_code_only(source: str | None) -> ast.Module | None:
    if source is not None and len(source) > SOURCE_LIMIT:
        return None
    tree = _python_tree(source or "")
    if tree is None:
        return None
    cleaned = deepcopy(tree)
    _strip_docstrings_inplace(cleaned)
    return cleaned


def _compact_diff(old: str, new: str, *, limit: int = CODE_DELTA_LIMIT) -> str:
    if old == new:
        return ""
    if len(old) + len(new) <= limit - 20:
        return f"Before:\n{old or '(absent)'}\nAfter:\n{new or '(absent)'}"
    lines = list(unified_diff(old.splitlines(), new.splitlines(), n=1, lineterm=""))[2:]
    diff = "\n".join(lines)
    if not diff:
        return ""
    return diff if len(diff) <= limit else diff[: limit - 4] + "\n..."


def _collect_functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    out: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    def walk(body: list[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[f"{prefix}{node.name}"] = node

    walk(tree.body)
    return out


def _collect_classes(tree: ast.Module) -> dict[str, ast.ClassDef]:
    out: dict[str, ast.ClassDef] = {}

    def walk(body: list[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                qual = f"{prefix}{node.name}"
                out[qual] = node
                walk(node.body, f"{qual}.")

    walk(tree.body)
    return out


def _collect_class_attrs(cls_node: ast.ClassDef) -> dict[str, ast.stmt]:
    attrs: dict[str, ast.stmt] = {}
    for stmt in cls_node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    attrs[target.id] = stmt
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            attrs[stmt.target.id] = stmt
    return attrs


def _self_reads_and_calls(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[set[str], set[str]]:
    """Return attribute names read on ``self``/``cls`` and method names called on ``self``/``cls``."""
    first_arg = fn_node.args.args[0].arg if fn_node.args.args else ""
    receivers = {first_arg} if first_arg in ("self", "cls") else {"self", "cls"}
    attr_reads: set[str] = set()
    method_calls: set[str] = set()
    for node in ast.walk(fn_node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id in receivers:
                method_calls.add(node.func.attr)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if isinstance(node.value, ast.Name) and node.value.id in receivers:
                attr_reads.add(node.attr)
    return attr_reads, method_calls


def _ancestor_chain(cls_name: str, classes: Mapping[str, ast.ClassDef]) -> list[str]:
    """Return ``[cls_name, base1, ...]`` for ancestors defined in the same module."""
    chain: list[str] = []
    seen: set[str] = set()
    queue = [cls_name]
    while queue:
        cur = queue.pop(0)
        if cur in seen or cur not in classes:
            continue
        seen.add(cur)
        chain.append(cur)
        for base in classes[cur].bases:
            if isinstance(base, ast.Name) and base.id in classes:
                queue.append(base.id)
            elif isinstance(base, ast.Attribute) and base.attr in classes:
                queue.append(base.attr)
    return chain


def extract_code_behavior_deltas(
    before: str | None,
    after: str | None,
    *,
    limit: int = CODE_DELTA_LIMIT,
    max_symbols: int | None = MAX_SYMBOLS,
) -> list[tuple[str, str, str]]:
    """Extract ``(symbol, code_delta, fingerprint)`` from a production Python file diff.

    Docstrings are always stripped before comparison and rendering. Includes:
    - Direct function/method behavioral diffs.
    - Public methods affected via changed class attributes on a class/subclass.
    - Public methods affected via changed private helper methods on a class/subclass.
    """
    old_tree = _parse_code_only(before)
    new_tree = _parse_code_only(after)
    if old_tree is None or new_tree is None:
        return []

    old_fns = _collect_functions(old_tree)
    new_fns = _collect_functions(new_tree)
    results: list[tuple[str, str, str]] = []
    emitted: set[str] = set()
    changed_private_methods: dict[tuple[str, str], tuple[str, str]] = {}

    for name in dict.fromkeys((*new_fns, *old_fns)):
        if len(name) > 128:
            continue
        old_node, new_node = old_fns.get(name), new_fns.get(name)
        old_key = ast.dump(old_node, include_attributes=False) if old_node is not None else ""
        new_key = ast.dump(new_node, include_attributes=False) if new_node is not None else ""
        if old_key == new_key:
            continue
        old_src = ast.unparse(old_node) if old_node is not None else ""
        new_src = ast.unparse(new_node) if new_node is not None else ""
        delta = _compact_diff(old_src, new_src, limit=limit)
        if not delta:
            continue
        fp = sha256(f"{old_key}\0{new_key}".encode("utf-8")).hexdigest()
        results.append((name, delta, fp))
        emitted.add(name)
        if "." in name:
            cls_name, method_name = name.rsplit(".", 1)
            if method_name.startswith("_") and not (method_name.startswith("__") and method_name.endswith("__")):
                changed_private_methods[(cls_name, method_name)] = (delta, fp)

    # Propagate class-attribute changes and private-helper changes to public methods
    # defined on the class or its same-module ancestors.
    old_classes = _collect_classes(old_tree)
    new_classes = _collect_classes(new_tree)
    for cls_name, new_cls in new_classes.items():
        if len(cls_name) > 96:
            continue
        old_cls = old_classes.get(cls_name)
        old_attrs = _collect_class_attrs(old_cls) if old_cls is not None else {}
        new_attrs = _collect_class_attrs(new_cls)
        changed_attrs: dict[str, tuple[str, str]] = {}
        for attr_name, new_stmt in new_attrs.items():
            old_stmt = old_attrs.get(attr_name)
            old_key = ast.dump(old_stmt, include_attributes=False) if old_stmt is not None else ""
            new_key = ast.dump(new_stmt, include_attributes=False)
            if old_key == new_key:
                continue
            old_src = ast.unparse(old_stmt) if old_stmt is not None else ""
            new_src = ast.unparse(new_stmt)
            delta = _compact_diff(old_src, new_src, limit=limit)
            if delta:
                fp = sha256(f"attr:{cls_name}.{attr_name}\0{old_key}\0{new_key}".encode("utf-8")).hexdigest()
                changed_attrs[attr_name] = (delta, fp)

        class_private = {
            method: info
            for (c_name, method), info in changed_private_methods.items()
            if c_name == cls_name
        }
        if not changed_attrs and not class_private:
            continue

        ancestors = _ancestor_chain(cls_name, new_classes)
        for anc_name in ancestors:
            anc_cls = new_classes[anc_name]
            for stmt in anc_cls.body:
                if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if stmt.name.startswith("_"):
                    continue
                target_sym = f"{cls_name}.{stmt.name}"
                if target_sym in emitted or len(target_sym) > 128:
                    continue
                attr_reads, method_calls = _self_reads_and_calls(stmt)
                matched_attr_names = sorted(attr_reads & set(changed_attrs))
                matched_helper_names = sorted(method_calls & set(class_private))
                if not matched_attr_names and not matched_helper_names:
                    continue
                snippets: list[str] = []
                fp_parts = [f"prop:{target_sym}"]
                for attr_name in matched_attr_names[:2]:
                    a_delta, a_fp = changed_attrs[attr_name]
                    snippets.append(f"Class attribute {cls_name}.{attr_name} changed:\n{a_delta}")
                    fp_parts.append(a_fp)
                for helper_name in matched_helper_names[:2]:
                    h_delta, h_fp = class_private[helper_name]
                    snippets.append(f"Helper {cls_name}.{helper_name} changed:\n{h_delta}")
                    fp_parts.append(h_fp)
                combined = "\n".join(snippets)
                if len(combined) > limit:
                    combined = combined[: limit - 4] + "\n..."
                fp = sha256("\0".join(fp_parts).encode("utf-8")).hexdigest()
                results.append((target_sym, combined, fp))
                emitted.add(target_sym)

    return results[:max_symbols]


def _receiver_name(expr: ast.AST, var_types: Mapping[str, str] | None = None) -> str:
    if isinstance(expr, ast.Name):
        if var_types and expr.id in var_types:
            return var_types[expr.id]
        return expr.id
    if isinstance(expr, ast.Call):
        fn = expr.func
        if isinstance(fn, ast.Name):
            return fn.id
        if isinstance(fn, ast.Attribute):
            return fn.attr
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return ""


def _called_names(
    node: ast.AST,
    var_types: Mapping[str, str] | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return ``(bare_names, qualified_names)`` called inside ``node``."""
    bare: set[str] = set()
    qualified: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            if isinstance(child.func, ast.Name):
                bare.add(child.func.id)
            elif isinstance(child.func, ast.Attribute):
                bare.add(child.func.attr)
                recv = _receiver_name(child.func.value, var_types)
                if recv:
                    qualified.add(f"{recv}.{child.func.attr}")
    return frozenset(bare), frozenset(qualified)


def _referenced_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
            names.add(child.id)
    return names


def _is_assertion_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Assert):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        fn = stmt.value.func
        if isinstance(fn, ast.Attribute) and fn.attr.startswith("assert"):
            return True
    if isinstance(stmt, ast.With):
        for item in stmt.items:
            ctx = item.context_expr
            if isinstance(ctx, ast.Call):
                name = ctx.func.attr if isinstance(ctx.func, ast.Attribute) else (
                    ctx.func.id if isinstance(ctx.func, ast.Name) else ""
                )
                if name in ("raises", "assertRaises", "assertRaisesRegex", "warns"):
                    return True
    return False


def _assigned_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
            names.add(child.id)
    return names


def _collect_assertion_stmts_with_bindings(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[tuple[ast.stmt, dict[str, str], dict[str, str]]]:
    """Collect assertions in source order paired with active local bindings and inferred receiver types."""
    out: list[tuple[ast.stmt, dict[str, str], dict[str, str]]] = []

    def _inferred_type(val: ast.AST) -> str:
        if isinstance(val, ast.Call):
            if isinstance(val.func, ast.Name):
                return val.func.id
            if isinstance(val.func, ast.Attribute):
                return val.func.attr
        return ""

    def walk(stmts: list[ast.stmt], bindings: dict[str, str], var_types: dict[str, str]) -> None:
        for stmt in stmts:
            if _is_assertion_stmt(stmt):
                out.append((stmt, dict(bindings), dict(var_types)))
            elif isinstance(stmt, ast.Assign):
                if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    rendered = ast.unparse(stmt)
                    name = stmt.targets[0].id
                    if len(rendered) <= MAX_BINDING_CHARS:
                        bindings[name] = rendered
                    else:
                        bindings.pop(name, None)
                    tname = _inferred_type(stmt.value)
                    if tname:
                        var_types[name] = tname
                    else:
                        var_types.pop(name, None)
                else:
                    for name in _assigned_names(stmt):
                        bindings.pop(name, None)
                        var_types.pop(name, None)
            elif isinstance(stmt, (ast.AugAssign, ast.AnnAssign)):
                for name in _assigned_names(stmt):
                    bindings.pop(name, None)
                    var_types.pop(name, None)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                target_names = _assigned_names(stmt.target)
                if any(_is_assertion_stmt(s) for s in stmt.body):
                    loop_bindings = {k: v for k, v in bindings.items() if k not in target_names}
                    loop_types = {k: v for k, v in var_types.items() if k not in target_names}
                    out.append((stmt, loop_bindings, loop_types))
                else:
                    inner_b = {k: v for k, v in bindings.items() if k not in target_names}
                    inner_t = {k: v for k, v in var_types.items() if k not in target_names}
                    walk(stmt.body, inner_b, inner_t)
                for name in _assigned_names(stmt):
                    bindings.pop(name, None)
                    var_types.pop(name, None)
            elif isinstance(stmt, ast.If):
                walk(stmt.body, dict(bindings), dict(var_types))
                walk(stmt.orelse, dict(bindings), dict(var_types))
                for name in _assigned_names(stmt):
                    bindings.pop(name, None)
                    var_types.pop(name, None)
            elif isinstance(stmt, ast.With):
                inner_b = dict(bindings)
                inner_t = dict(var_types)
                for item in stmt.items:
                    if item.optional_vars is not None:
                        for name in _assigned_names(item.optional_vars):
                            inner_b.pop(name, None)
                            inner_t.pop(name, None)
                walk(stmt.body, inner_b, inner_t)
                for name in _assigned_names(stmt):
                    bindings.pop(name, None)
                    var_types.pop(name, None)

    walk(fn_node.body, {}, {})
    return out


def _collect_assertion_stmts(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
    """Collect assertion statements (including loops whose body asserts) in source order."""
    return [stmt for stmt, _, _ in _collect_assertion_stmts_with_bindings(fn_node)]


def _assertion_lhs_key(stmt: ast.stmt) -> str:
    """Return a canonical call/LHS key to pair modified assertions (old vs new)."""
    if isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Compare):
        return ast.unparse(stmt.test.left)
    return ""


def _is_test_function(name: str) -> bool:
    leaf = name.rsplit(".", 1)[-1]
    return leaf.startswith("test_")


def _passed_test_keys(passed_test_nodeids: Iterable[str]) -> set[tuple[str, str]]:
    """Normalize pytest nodeids (e.g. ``tests/test_a.py::Cls::test_fn[p]``) to ``(rel_path, qualname)``."""
    keys: set[tuple[str, str]] = set()
    for raw in passed_test_nodeids:
        nodeid = str(raw).strip()
        if "::" not in nodeid:
            continue
        raw_path, rest = nodeid.split("::", 1)
        rel_path = raw_path.replace("\\", "/").lstrip("./")
        qual = rest.split("[", 1)[0].replace("::", ".")
        if rel_path and qual:
            keys.add((rel_path, qual))
    return keys


def extract_provider_test_assertions(
    test_changes: Mapping[str, tuple[str | None, str | None]],
    *,
    passed_test_nodeids: Iterable[str] | None = None,
) -> list[_ExtractedAssertion]:
    """Extract changed or added assertions from edited/added provider test files.

    When ``passed_test_nodeids`` is provided, only test functions that actually
    ran and passed in that pytest invocation are extracted.
    """
    passed_keys = _passed_test_keys(passed_test_nodeids) if passed_test_nodeids is not None else None
    extracted: list[_ExtractedAssertion] = []
    for test_path, (before, after) in sorted(test_changes.items()):
        if not test_path.endswith(".py"):
            continue
        norm_test_path = test_path.replace("\\", "/").lstrip("./")
        old_tree = _parse_code_only(before)
        new_tree = _parse_code_only(after)
        if old_tree is None or new_tree is None:
            continue
        old_fns = _collect_functions(old_tree)
        new_fns = _collect_functions(new_tree)
        for fn_name, new_fn in new_fns.items():
            if not _is_test_function(fn_name):
                continue
            if passed_keys is not None and (norm_test_path, fn_name) not in passed_keys:
                continue
            old_fn = old_fns.get(fn_name)
            old_dump = ast.dump(old_fn, include_attributes=False) if old_fn is not None else ""
            new_dump = ast.dump(new_fn, include_attributes=False)
            if old_dump == new_dump:
                continue

            old_asserts = _collect_assertion_stmts(old_fn) if old_fn is not None else []
            new_asserts_with_bindings = _collect_assertion_stmts_with_bindings(new_fn)
            old_rendered = [ast.unparse(s) for s in old_asserts]
            old_set = set(old_rendered)
            old_by_lhs: dict[str, list[str]] = {}
            for s, r in zip(old_asserts, old_rendered):
                key = _assertion_lhs_key(s)
                if key:
                    old_by_lhs.setdefault(key, []).append(r)

            emitted_bindings: dict[str, str] = {}

            for stmt, bindings, var_types in new_asserts_with_bindings:
                rendered = ast.unparse(stmt)
                if rendered in old_set:
                    continue
                called, qualified = _called_names(stmt, var_types)
                if not called:
                    continue
                lhs = _assertion_lhs_key(stmt)
                prev_matches = [r for r in old_by_lhs.get(lhs, ()) if r != rendered] if lhs else []
                prefix_lines: list[str] = []
                for ref in sorted(_referenced_names(stmt)):
                    binding_val = bindings.get(ref)
                    if binding_val and emitted_bindings.get(ref) != binding_val and len(prefix_lines) < MAX_LOCAL_BINDINGS:
                        prefix_lines.append(f"  {binding_val}")
                        emitted_bindings[ref] = binding_val
                if prev_matches:
                    body = f"- {prev_matches[0]}\n+ {rendered}"
                    is_mod = True
                else:
                    body = f"+ {rendered}"
                    is_mod = False
                if prefix_lines:
                    body = "\n".join(prefix_lines) + "\n" + body
                if len(body) > 260:
                    body = body[:256] + " ..."
                extracted.append(
                    _ExtractedAssertion(
                        test_path=test_path,
                        test_name=fn_name,
                        text=body,
                        called_names=called,
                        qualified_calls=qualified,
                        is_modification=is_mod,
                    )
                )
    return extracted


def extract_behavioral_advisories(
    file_changes: Mapping[str, tuple[str | None, str | None]],
    *,
    provider_revision: str = "",
    verified_by_tests: bool = False,
    passed_test_nodeids: Iterable[str] | None = None,
    targets: set[tuple[str, str]] | None = None,
) -> list[BehavioralAdvisory]:
    """Extract compact exact-revision behavioral advisories across provider code + test diffs.

    ``file_changes`` maps repo-relative POSIX paths to ``(before_source, after_source)``.
    Production ``.py`` files provide docstring-stripped behavioral code deltas;
    test ``.py`` files provide changed/added provider test assertions matched to
    the changed production symbols.
    """
    prod_changes: dict[str, tuple[str | None, str | None]] = {}
    test_changes: dict[str, tuple[str | None, str | None]] = {}
    for rel_path, pair in sorted(file_changes.items()):
        if not rel_path.endswith(".py"):
            continue
        if is_test_path(rel_path):
            test_changes[rel_path] = pair
        else:
            prod_changes[rel_path] = pair

    if not prod_changes:
        return []

    assertions = (
        extract_provider_test_assertions(test_changes, passed_test_nodeids=passed_test_nodeids)
        if test_changes
        else []
    )
    all_deltas: list[tuple[str, str, str, str]] = []
    short_counts: dict[str, int] = {}
    for prod_path, (before, after) in prod_changes.items():
        for symbol, code_delta, code_fp in extract_code_behavior_deltas(
            before, after, max_symbols=MAX_SYMBOLS if targets is None else None,
        ):
            all_deltas.append((prod_path, symbol, code_delta, code_fp))
            short = symbol.rsplit(".", 1)[-1]
            short_counts[short] = short_counts.get(short, 0) + 1

    def _assertion_matches_symbol(item: _ExtractedAssertion, prod_path: str, symbol: str) -> bool:
        short_name = symbol.rsplit(".", 1)[-1]
        if short_name not in item.called_names and symbol not in item.qualified_calls:
            return False
        module_stem = Path(prod_path).stem
        expected_qualified = {symbol}
        if "." not in symbol and module_stem:
            expected_qualified.add(f"{module_stem}.{symbol}")
        if item.qualified_calls & expected_qualified:
            return True
        # When multiple changed symbols share the same short name (namesakes),
        # require an explicit qualified receiver match rather than broadcasting
        # an ambiguous bare call to both implementations.
        if short_counts.get(short_name, 0) > 1:
            return False
        # Even for a single changed method `Cls.method`, if the assertion calls a
        # *different* explicit class/receiver `OtherCls.method` (capitalized class name),
        # avoid attaching it to `Cls.method`.
        if "." in symbol:
            cls_name = symbol.rsplit(".", 1)[0]
            conflicting = [
                q for q in item.qualified_calls
                if q.endswith(f".{short_name}")
                and q.rsplit(".", 1)[0][:1].isupper()
                and q.rsplit(".", 1)[0] != cls_name
            ]
            if conflicting:
                return False
        return True

    advisories: list[BehavioralAdvisory] = []

    for prod_path, symbol, code_delta, code_fp in all_deltas:
        if targets is not None and (prod_path, symbol) not in targets:
            continue
        matched = [
            item
            for item in assertions
            if _assertion_matches_symbol(item, prod_path, symbol)
        ]
        # Prefer modified assertions (before -> after) first, then added assertions.
        matched.sort(key=lambda item: (not item.is_modification, item.test_path, item.test_name))
        selected_texts: list[str] = []
        selected_paths: list[str] = []
        char_budget = 0
        seen_texts: set[str] = set()
        for item in matched:
            if item.text in seen_texts:
                continue
            if len(selected_texts) >= MAX_ASSERTIONS_PER_SYMBOL:
                break
            if char_budget + len(item.text) > TEST_ASSERTION_LIMIT and selected_texts:
                break
            seen_texts.add(item.text)
            selected_texts.append(item.text)
            if item.test_path not in selected_paths:
                selected_paths.append(item.test_path)
            char_budget += len(item.text)

        fp_input = "\0".join([
            prod_path,
            symbol,
            code_fp,
            "verified" if verified_by_tests else "unverified",
            provider_revision,
            *selected_texts,
        ])
        fp = sha256(fp_input.encode("utf-8")).hexdigest()
        advisories.append(
            BehavioralAdvisory(
                path=prod_path,
                symbol=symbol,
                code_delta=code_delta,
                test_assertions=tuple(selected_texts),
                test_paths=tuple(selected_paths),
                provider_revision=provider_revision,
                verified_by_tests=verified_by_tests,
                fingerprint=fp,
            )
        )
        if targets is None and len(advisories) >= MAX_SYMBOLS:
            return advisories
    return advisories


def _git_show(repo: Path, rev: str, rel_path: str, *, timeout: float = 15.0) -> str | None:
    proc = subprocess.run(
        ["git", "show", f"{rev}:{rel_path}"],
        cwd=str(repo),
        text=True,
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=timeout,
    )
    return proc.stdout if proc.returncode == 0 else None


def extract_behavioral_advisories_from_revisions(
    repo: Path,
    base_sha: str,
    provider_sha: str,
    *,
    target_path: str | None = None,
    target_symbol: str | None = None,
    verified_by_tests: bool = True,
    timeout: float = 15.0,
) -> list[BehavioralAdvisory]:
    """Extract behavioral advisories directly from git revisions ``base_sha..provider_sha``."""
    proc = subprocess.run(
        ["git", "diff", "--name-only", base_sha, provider_sha],
        cwd=str(repo),
        text=True,
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        return []
    changed_py = [
        line.strip()
        for line in proc.stdout.splitlines()
        if line.strip().endswith(".py")
    ]
    if not changed_py:
        return []
    file_changes: dict[str, tuple[str | None, str | None]] = {}
    for rel_path in changed_py:
        file_changes[rel_path] = (
            _git_show(repo, base_sha, rel_path, timeout=timeout),
            _git_show(repo, provider_sha, rel_path, timeout=timeout),
        )
    advisories = extract_behavioral_advisories(
        file_changes,
        provider_revision=provider_sha,
        verified_by_tests=verified_by_tests,
    )
    if target_path:
        advisories = [adv for adv in advisories if adv.path == target_path]
    if target_symbol:
        exact = [adv for adv in advisories if adv.symbol == target_symbol]
        if exact:
            advisories = exact
        elif "." not in target_symbol:
            advisories = [
                adv for adv in advisories
                if adv.symbol.rsplit(".", 1)[-1] == target_symbol
            ]
        else:
            advisories = []
    return advisories


def format_behavioral_advisories_block(
    advisories: Iterable[BehavioralAdvisory],
    *,
    max_items: int = 3,
) -> str:
    """Format one or more advisories as a bounded text block (e.g. for caller repair)."""
    rendered = [adv.format() for adv in list(advisories)[:max_items]]
    return "\n\n".join(rendered)
