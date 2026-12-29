"""Stdlib-only code surface, symbol-span, and test-failure extractor (zero external deps).

Splits file identity into `(api_hash, body_hash)` so body-only edits stay quiet while
signature/contract edits emit targeted `rw-skew` alerts only to stale readers across
disjoint files. Also maps edit snippets to enclosing `(start_line, end_line, symbol)`
cache lines and parses failing test output (`pytest`, `cargo test`, `go test`, `bun/jest`).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import hashlib
import re
from typing import Iterable

from swarm_coordinator.ts_extractor import (
    extract_ts_references,
    extract_ts_surface,
    is_ts_source_path,
)


def short_hash(text: str | None) -> str:
    if text is None:
        return "deleted"
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]


@dataclass(frozen=True)
class SymbolSpan:
    name: str
    kind: str  # func | class | struct | trait | type | export
    signature: str
    sig_hash: str
    start_line: int
    end_line: int
    contract_hash: str = ""
    contract_summary: str = ""


@dataclass(frozen=True)
class FileSurface:
    path: str
    api_hash: str
    body_hash: str
    symbols: tuple[SymbolSpan, ...] = ()
    references: tuple[str, ...] = ()

    def symbol_map(self) -> dict[str, SymbolSpan]:
        return {s.name: s for s in self.symbols}


@dataclass(frozen=True)
class TestFailure:
    test_name: str
    path: str = ""
    symbol: str = ""
    summary: str = ""


_NON_PY_DEF_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:abstract\s+)?"
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?"
    r"(fn|struct|enum|trait|type|interface|class|function|func)\s+"
    r"(?:\([^)]*\)\s+)?"  # Go receiver
    r"([A-Za-z_][A-Za-z0-9_]*)\s*"
    r"([(<\[][^;{\n]*)?"
)
_TS_CONST_FN_RE = re.compile(
    r"^\s*(?:export\s+)?const\s+([A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?::[^=]+)?=\s*(?:async\s+)?(\([^)]*\)[^={\n]*=>)"
)
_PY_FALLBACK_DEF_RE = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_][A-Za-z0-9_]*)\s*([^:\n]*)")
_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b")
_STOP_WORDS = frozenset({
    "def", "class", "return", "import", "from", "self", "cls", "None", "True", "False",
    "for", "while", "with", "try", "except", "finally", "raise", "pass", "break", "continue",
    "let", "mut", "const", "var", "pub", "struct", "enum", "impl", "trait", "match", "async",
    "await", "function", "export", "default", "interface", "type", "func", "package", "string",
    "int", "float", "bool", "dict", "list", "tuple", "set", "str", "Any", "Optional", "assert",
})


def _unparse_arg(arg: ast.arg) -> str:
    if arg.annotation is not None:
        return f"{arg.arg}:{ast.unparse(arg.annotation)}"
    return arg.arg


def _py_func_signature(node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str = "") -> str:
    args = node.args
    parts: list[str] = []
    positional = [_unparse_arg(a) for a in (*args.posonlyargs, *args.args)]
    offset = len(positional) - len(args.defaults)
    for i, d in enumerate(args.defaults, start=offset):
        positional[i] = f"{positional[i]}={ast.unparse(d)}"
    if args.posonlyargs:
        positional.insert(len(args.posonlyargs), "/")
    parts.extend(positional)
    if args.vararg:
        parts.append("*" + _unparse_arg(args.vararg))
    elif args.kwonlyargs:
        parts.append("*")
    for a, d in zip(args.kwonlyargs, args.kw_defaults):
        s = _unparse_arg(a)
        if d is not None:
            s = f"{s}={ast.unparse(d)}"
        parts.append(s)
    if args.kwarg:
        parts.append("**" + _unparse_arg(args.kwarg))
    ret = f"->{ast.unparse(node.returns)}" if node.returns is not None else ""
    kind = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    name = f"{prefix}{node.name}"
    return f"{kind} {name}({','.join(parts)}){ret}"


_CONTRACT_STR_RE = re.compile(r"""['"]([A-Za-z0-9_./:-]{2,48})['"]""")
_ROUTE_OR_FLAG_RE = re.compile(r"""^(?:--[A-Za-z0-9_-]+|/[A-Za-z0-9_./:-]+|[A-Z][A-Z0-9_]{2,})$""")


def _summarize_contract(anchors: set[str]) -> str:
    if not anchors:
        return ""
    ret_keys = sorted(a[8:] for a in anchors if a.startswith("ret_key:"))
    raises = sorted(a[6:] for a in anchors if a.startswith("raise:"))
    lits = sorted(a[4:] for a in anchors if a.startswith("lit:"))
    parts: list[str] = []
    if ret_keys:
        parts.append("ret_keys=" + ",".join(ret_keys[:8]))
    if raises:
        parts.append("raises=" + ",".join(raises[:4]))
    if lits:
        parts.append("lits=" + ",".join(lits[:4]))
    return "; ".join(parts)[:110]


def _py_contract_info(node: ast.AST) -> tuple[str, str]:
    """Hash & summarize behavioral contract anchors inside a function/class: returned dict keys,
    subscript keys, raised exception types, CLI flags, HTTP routes, and env vars."""
    anchors: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Return) and child.value is not None:
            for sub in ast.walk(child.value):
                if isinstance(sub, ast.Dict):
                    for k in sub.keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str) and 1 <= len(k.value) <= 48:
                            anchors.add(f"ret_key:{k.value}")
        elif isinstance(child, ast.Subscript):
            sl = child.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str) and 1 <= len(sl.value) <= 48:
                anchors.add(f"sub_key:{sl.value}")
        elif isinstance(child, ast.Call):
            if isinstance(child.func, ast.Attribute) and child.func.attr in ("get", "pop", "setdefault") and child.args:
                arg0 = child.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and 1 <= len(arg0.value) <= 48:
                    anchors.add(f"get_key:{arg0.value}")
        elif isinstance(child, ast.Raise) and child.exc is not None:
            exc = child.exc
            if isinstance(exc, ast.Call):
                exc = exc.func
            if isinstance(exc, ast.Name):
                anchors.add(f"raise:{exc.id}")
            elif isinstance(exc, ast.Attribute):
                anchors.add(f"raise:{exc.attr}")
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            val = child.value
            if _ROUTE_OR_FLAG_RE.match(val):
                anchors.add(f"lit:{val}")
    h = short_hash("\n".join(sorted(anchors))) if anchors else short_hash("empty")
    return h, _summarize_contract(anchors)


def _regex_contract_info(body_lines: list[str]) -> tuple[str, str]:
    anchors: set[str] = set()
    body = "\n".join(body_lines)
    for m in _CONTRACT_STR_RE.finditer(body):
        val = m.group(1)
        if _ROUTE_OR_FLAG_RE.match(val):
            anchors.add(f"lit:{val}")
    for m in re.finditer(r"""\b(?:return|Ok|Err|throw\s+new)\b[^\n;]{0,160}""", body):
        chunk = m.group(0)
        for km in re.finditer(r"""['"]([a-zA-Z_][a-zA-Z0-9_]{1,32})['"]\s*:""", chunk):
            anchors.add(f"ret_key:{km.group(1)}")
        if "{" in chunk:
            brace_part = chunk[chunk.find("{") :]
            for km in re.finditer(r"""(?:[{,]\s*)([a-zA-Z_][a-zA-Z0-9_]{1,32})\s*:""", brace_part):
                anchors.add(f"ret_key:{km.group(1)}")
        tm = re.search(r"""throw\s+new\s+([A-Za-z_][A-Za-z0-9_]*)""", chunk)
        if tm:
            anchors.add(f"raise:{tm.group(1)}")
    h = short_hash("\n".join(sorted(anchors))) if anchors else short_hash("empty")
    return h, _summarize_contract(anchors)


def _extract_python_surface(path: str, text: str) -> FileSurface | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None

    symbols: list[SymbolSpan] = []
    api_lines: list[str] = []
    refs: set[str] = set()
    defined_names: set[str] = set()

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sig = _py_func_signature(node)
            ch, csum = _py_contract_info(node)
            dec_start = min((int(d.lineno) for d in node.decorator_list), default=int(node.lineno))
            symbols.append(
                SymbolSpan(
                    name=node.name,
                    kind="func",
                    signature=sig,
                    sig_hash=short_hash(sig),
                    start_line=min(int(node.lineno), dec_start),
                    end_line=int(node.end_lineno or node.lineno),
                    contract_hash=ch,
                    contract_summary=csum,
                )
            )
            api_lines.append(sig)
            defined_names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            bases = ",".join(ast.unparse(b) for b in node.bases)
            cls_sig = f"class {node.name}({bases})"
            method_sigs: list[str] = []
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    msig = _py_func_signature(child, prefix=f"{node.name}.")
                    mch, mcsum = _py_contract_info(child)
                    m_dec_start = min((int(d.lineno) for d in child.decorator_list), default=int(child.lineno))
                    method_sigs.append(msig)
                    symbols.append(
                        SymbolSpan(
                            name=f"{node.name}.{child.name}",
                            kind="func",
                            signature=msig,
                            sig_hash=short_hash(msig),
                            start_line=min(int(child.lineno), m_dec_start),
                            end_line=int(child.end_lineno or child.lineno),
                            contract_hash=mch,
                            contract_summary=mcsum,
                        )
                    )
                    defined_names.add(child.name)
                    defined_names.add(f"{node.name}.{child.name}")
                elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                    field_sig = f"{node.name}.{child.target.id}:{ast.unparse(child.annotation)}"
                    method_sigs.append(field_sig)
            full_cls_sig = ";".join([cls_sig, *method_sigs])
            cch, ccsum = _py_contract_info(node)
            cls_dec_start = min((int(d.lineno) for d in node.decorator_list), default=int(node.lineno))
            symbols.append(
                SymbolSpan(
                    name=node.name,
                    kind="class",
                    signature=full_cls_sig,
                    sig_hash=short_hash(full_cls_sig),
                    start_line=min(int(node.lineno), cls_dec_start),
                    end_line=int(node.end_lineno or node.lineno),
                    contract_hash=cch,
                    contract_summary=ccsum,
                )
            )
            api_lines.append(full_cls_sig)
            defined_names.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id.isupper():
                    api_lines.append(f"const {tgt.id}={ast.unparse(node.value)[:80]}")
                    defined_names.add(tgt.id)

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                refs.add(alias.name)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                refs.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                refs.add(node.func.attr)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in _STOP_WORDS and len(node.id) >= 3:
                refs.add(node.id)

    refs -= defined_names
    api_text = "\n".join(sorted(api_lines)) if api_lines else ""
    return FileSurface(
        path=path,
        api_hash=short_hash(api_text) if api_lines else short_hash(text),
        body_hash=short_hash(text),
        symbols=tuple(symbols),
        references=tuple(sorted(refs)[:2048]),
    )


def _extract_regex_surface(path: str, text: str) -> FileSurface:
    lines = text.splitlines()
    is_py = path.endswith(".py")
    pat = _PY_FALLBACK_DEF_RE if is_py else _NON_PY_DEF_RE
    raw_defs: list[tuple[int, str, str, str]] = []
    for idx, line in enumerate(lines, start=1):
        m = pat.match(line)
        if m:
            kind = m.group(1)
            name = m.group(2)
            tail = (m.group(3) or "").strip()
            sig = f"{kind} {name}{tail}"
            raw_defs.append((idx, kind, name, sig))
            continue
        if not is_py:
            tm = _TS_CONST_FN_RE.match(line)
            if tm:
                name = tm.group(1)
                tail = tm.group(2).strip()
                raw_defs.append((idx, "const", name, f"const {name} = {tail}"))

    symbols: list[SymbolSpan] = []
    api_lines: list[str] = []
    defined: set[str] = set()
    for i, (start, kind, name, sig) in enumerate(raw_defs):
        end = (raw_defs[i + 1][0] - 1) if i + 1 < len(raw_defs) else max(start, len(lines))
        ch, csum = _regex_contract_info(lines[start - 1 : max(start, end)])
        symbols.append(
            SymbolSpan(
                name=name,
                kind=kind,
                signature=sig,
                sig_hash=short_hash(sig),
                start_line=start,
                end_line=max(start, end),
                contract_hash=ch,
                contract_summary=csum,
            )
        )
        api_lines.append(sig)
        defined.add(name)

    refs = {
        tok
        for tok in _IDENT_RE.findall(text)
        if tok not in _STOP_WORDS and tok not in defined
    }
    api_text = "\n".join(sorted(api_lines))
    return FileSurface(
        path=path,
        api_hash=short_hash(api_text) if api_lines else short_hash(text),
        body_hash=short_hash(text),
        symbols=tuple(symbols),
        references=tuple(sorted(refs)[:2048]),
    )


_CONFLICT_MARKER_RE = re.compile(r"^(?:<{7}\s|={7}$|>{7}\s)", re.MULTILINE)


def has_conflict_markers(text: str | None) -> bool:
    """Return True if text contains unresolved Git merge conflict markers."""
    if not text or "<<<<<<< " not in text:
        return False
    return bool(
        re.search(r"^<{7}\s", text, re.MULTILINE)
        and re.search(r"^={7}$", text, re.MULTILINE)
        and re.search(r"^>{7}\s", text, re.MULTILINE)
    )


def _extract_ts_file_surface(path: str, text: str) -> FileSurface:
    ts_surf = extract_ts_surface(path, text)
    spans = tuple(
        SymbolSpan(
            name=s.name,
            kind=s.kind,
            signature=s.signature,
            sig_hash=s.sig_hash,
            start_line=s.start_line,
            end_line=s.end_line,
            contract_hash=s.contract_hash,
            contract_summary=s.contract_summary,
        )
        for s in ts_surf.symbols
    )
    return FileSurface(
        path=path,
        api_hash=ts_surf.api_hash,
        body_hash=ts_surf.body_hash,
        symbols=spans,
        references=ts_surf.references,
    )


def extract_file_references(path: str, text: str | None) -> frozenset[str]:
    """Fast caller-side identifier reference extraction for witness filtering.

    Avoids full symbol/signature/contract extraction on hot read paths while
    returning the same expanded `(ref, ref.split('.')[-1])` reference set.
    """
    if not text or has_conflict_markers(text):
        return frozenset()
    if is_ts_source_path(path):
        raw_refs = extract_ts_references(text)
    else:
        raw_refs = extract_file_surface(path, text).references
    out: set[str] = set()
    for ref in raw_refs:
        out.add(ref)
        if "." in ref:
            out.add(ref.split(".")[-1])
    return frozenset(out)


def extract_file_surface(path: str, text: str | None) -> FileSurface:
    """Extract split `(api_hash, body_hash)`, symbol spans, and symbol references."""
    if text is None:
        return FileSurface(path=path, api_hash="deleted", body_hash="deleted")
    if has_conflict_markers(text):
        return FileSurface(path=path, api_hash="conflict", body_hash=short_hash(text))
    if path.endswith(".py"):
        parsed = _extract_python_surface(path, text)
        if parsed is not None:
            return parsed
    if is_ts_source_path(path):
        return _extract_ts_file_surface(path, text)
    return _extract_regex_surface(path, text)


def locate_edit_span(
    path: str,
    text: str | None,
    *,
    old_string: str | None = None,
    start_line: int = 0,
    end_line: int = 0,
) -> tuple[int, int, str]:
    """Map an edit snippet or line range to `(start_line, end_line, enclosing_symbol)`."""
    if not text:
        return (max(0, start_line), max(0, end_line), "")

    s_line = max(0, int(start_line))
    e_line = max(0, int(end_line))
    if old_string and s_line == 0:
        idx = text.find(old_string)
        if idx >= 0:
            s_line = text[:idx].count("\n") + 1
            e_line = s_line + old_string.count("\n")

    surface = extract_file_surface(path, text)
    if s_line > 0:
        # Pick the tightest enclosing symbol span
        best: SymbolSpan | None = None
        for sym in surface.symbols:
            if sym.start_line <= s_line and sym.end_line >= max(s_line, e_line):
                if best is None or (sym.end_line - sym.start_line) < (best.end_line - best.start_line):
                    best = sym
        if best is not None:
            return (s_line, max(s_line, e_line), best.name)
        # Check partial overlap if edit crosses symbol boundary
        for sym in surface.symbols:
            if not (max(s_line, e_line) < sym.start_line or s_line > sym.end_line):
                return (s_line, max(s_line, e_line), sym.name)
    return (s_line, max(s_line, e_line), "")


def diff_changed_symbols(old_surface: FileSurface | None, new_surface: FileSurface) -> list[str]:
    """Return names of symbols whose signature OR behavioral contract changed, were added, or removed."""
    if old_surface is None:
        return []
    old_map = old_surface.symbol_map()
    new_map = new_surface.symbol_map()
    changed: list[str] = []
    for name in sorted(set(old_map) | set(new_map)):
        o = old_map.get(name)
        n = new_map.get(name)
        if o is None or n is None or o.sig_hash != n.sig_hash or o.contract_hash != n.contract_hash:
            changed.append(name)
    return changed


def spans_overlap(
    sym_a: str,
    span_a: tuple[int, int],
    sym_b: str,
    span_b: tuple[int, int],
) -> bool:
    """True when two edits in the same file collide on symbol or line span.

    If either side has no span/symbol information (whole-file edit), conservatively True.
    If both have disjoint named symbols (and non-overlapping lines when lines are known), False.
    """
    a0, a1 = span_a
    b0, b1 = span_b
    if sym_a and sym_b:
        if sym_a == sym_b or sym_a.startswith(sym_b + ".") or sym_b.startswith(sym_a + "."):
            return True
        if a0 > 0 and b0 > 0:
            return not (max(a0, a1) < b0 or max(b0, b1) < a0)
        return False
    if a0 > 0 and b0 > 0:
        return not (max(a0, a1) < b0 or max(b0, b1) < a0)
    return True


_PYTEST_FAIL_RE = re.compile(r"FAILED\s+([^\s:]+)::([^\s\-]+)(?:\s*-\s*(.*))?")
_CARGO_FAIL_RE = re.compile(r"test\s+([A-Za-z0-9_:]+)\s+\.\.\.\s+FAILED")
_GO_FAIL_RE = re.compile(r"---\s+FAIL:\s+([A-Za-z0-9_/]+)")
_JS_FAIL_RE = re.compile(r"(?:FAIL|✗|\(fail\))\s+([^\s:(]+\.(?:ts|tsx|js|jsx|mjs))(?:\s*>\s*([^\n]+))?")
_TRACEBACK_FILE_RE = re.compile(r'File\s+"([^"]+)",\s+line\s+\d+,\s+in\s+([A-Za-z0-9_<>]+)')
_PYTEST_LOC_RE = re.compile(r"^([A-Za-z0-9_./\\-]+\.(?:py|rs|ts|js|go)):(\d+):\s*(.*)", re.MULTILINE)


def parse_test_failures(output: str) -> list[TestFailure]:
    """Extract failing test names, file paths, and symbols from test runner output."""
    if not output:
        return []
    found: list[TestFailure] = []
    seen: set[tuple[str, str, str]] = set()

    def add(test_name: str, path: str = "", symbol: str = "", summary: str = "") -> None:
        key = (test_name, path, symbol)
        if key not in seen:
            seen.add(key)
            found.append(TestFailure(test_name=test_name, path=path, symbol=symbol, summary=summary[:120]))

    for m in _PYTEST_FAIL_RE.finditer(output):
        fpath, nodeid, msg = m.group(1), m.group(2), (m.group(3) or "").strip()
        sym = nodeid.split("::")[-1].split("[")[0]
        add(f"{fpath}::{nodeid}", path=fpath, symbol=sym, summary=msg)

    for m in _CARGO_FAIL_RE.finditer(output):
        tname = m.group(1)
        sym = tname.split("::")[-1]
        add(tname, symbol=sym, summary="cargo test failed")

    for m in _GO_FAIL_RE.finditer(output):
        tname = m.group(1)
        add(tname, symbol=tname, summary="go test failed")

    for m in _JS_FAIL_RE.finditer(output):
        fpath, tname = m.group(1), (m.group(2) or m.group(1)).strip()
        add(tname, path=fpath, symbol=tname.split()[-1][:40], summary="js/ts test failed")

    # Also capture traceback / pytest error source files so edits to source files get tainted
    for m in _TRACEBACK_FILE_RE.finditer(output):
        fpath, sym = m.group(1), m.group(2)
        if "site-packages" not in fpath and not fpath.startswith("<"):
            add(f"tb:{sym}", path=fpath, symbol=sym, summary="traceback frame")

    for m in _PYTEST_LOC_RE.finditer(output):
        fpath, _line, msg = m.group(1), m.group(2), m.group(3).strip()
        if any(err in msg for err in ("Error", "Exception", "AssertionError", "FAILED", "panic")):
            add(f"loc:{fpath}", path=fpath, summary=msg)

    return found[:32]


def extract_candidate_paths(text: str, *, limit: int = 12) -> list[str]:
    """Extract repo file paths mentioned in Grep/Glob/test stdout for ECN hotspot tracking."""
    if not text:
        return []
    paths: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r"(?<![A-Za-z0-9_])([A-Za-z0-9_./-]+\.(?:py|rs|ts|tsx|js|jsx|go|toml|json|md))\b", text):
        p = m.group(1).lstrip("./")
        if p not in seen and ".." not in p:
            seen.add(p)
            paths.append(p)
            if len(paths) >= limit:
                break
    return paths


@dataclass(frozen=True)
class ABISurface:
    """Deterministic ABI interface hashes derived from ``extract_file_surface``."""

    path: str
    file_abi_hash: str
    body_hash: str
    symbol_abi_hashes: dict[str, str] = field(default_factory=dict)
    symbol_signatures: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ABIDiff:
    """Comparison of two ``ABISurface`` snapshots for early-cutoff epoch gating."""

    path: str
    abi_changed: bool
    body_changed: bool
    base_abi_hash: str
    peer_abi_hash: str
    added_symbols: tuple[str, ...] = ()
    removed_symbols: tuple[str, ...] = ()
    changed_abi_symbols: tuple[str, ...] = ()
    modified_body_symbols: tuple[str, ...] = ()


def compute_abi_surface(path: str, text: str | None) -> ABISurface:
    """Compute deterministic file- and symbol-level ABI surface hashes via ``extract_file_surface``.

    Private implementation body edits, comments, and formatting changes leave
    ``file_abi_hash`` and every symbol's ``abi_hash`` unchanged so downstream
    callers can early-cutoff when no counterfactual witness diverges.
    """
    surface = extract_file_surface(path, text)
    sym_hashes: dict[str, str] = {}
    sym_sigs: dict[str, str] = {}
    for sym in surface.symbols:
        sym_hashes[sym.name] = short_hash(f"{sym.kind}:{sym.signature}")
        sym_sigs[sym.name] = sym.signature
    return ABISurface(
        path=path,
        file_abi_hash=surface.api_hash,
        body_hash=surface.body_hash,
        symbol_abi_hashes=sym_hashes,
        symbol_signatures=sym_sigs,
    )


def _strip_docstring(stmts: list[ast.stmt]) -> list[ast.stmt]:
    if (
        stmts
        and isinstance(stmts[0], ast.Expr)
        and isinstance(stmts[0].value, ast.Constant)
        and isinstance(stmts[0].value.value, str)
    ):
        return stmts[1:]
    return stmts


def _is_typing_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id == "overload":
            return True
        if isinstance(dec, ast.Attribute) and dec.attr == "overload":
            return True
    return False


def _python_symbol_body_hashes(text: str | None) -> dict[str, str]:
    """Hash executable AST bodies (excluding docstrings/line numbers) per Python callable."""
    if not text:
        return {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    hashes: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_typing_overload(node):
                continue
            body_dump = "\n".join(ast.dump(st, include_attributes=False) for st in _strip_docstring(node.body))
            hashes[node.name] = short_hash(body_dump)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if _is_typing_overload(child):
                        continue
                    body_dump = "\n".join(
                        ast.dump(st, include_attributes=False) for st in _strip_docstring(child.body)
                    )
                    hashes[f"{node.name}.{child.name}"] = short_hash(body_dump)
    return hashes


def diff_modified_body_symbols(path: str, base_text: str | None, peer_text: str | None) -> tuple[str, ...]:
    """Return callable symbol names whose executable body changed between ``base_text`` and ``peer_text``.

    Excludes pure docstring/comment/whitespace edits and brand-new symbols that
    have no ``base_sha`` counterpart to replay against.
    """
    if not base_text or not peer_text or base_text == peer_text:
        return ()
    if path.endswith(".py"):
        base_bodies = _python_symbol_body_hashes(base_text)
        peer_bodies = _python_symbol_body_hashes(peer_text)
        return tuple(
            sorted(
                name
                for name, peer_h in peer_bodies.items()
                if name in base_bodies and base_bodies[name] != peer_h
            )
        )
    if is_ts_source_path(path):
        base_ts = extract_ts_surface(path, base_text).symbol_map()
        peer_ts = extract_ts_surface(path, peer_text).symbol_map()
        return tuple(
            sorted(
                name
                for name, ps in peer_ts.items()
                if name in base_ts and base_ts[name].body_hash != ps.body_hash
            )
        )
    # Non-Python fallback: compare symbol source slices from extract_file_surface.
    base_surf = extract_file_surface(path, base_text)
    peer_surf = extract_file_surface(path, peer_text)
    base_lines = base_text.splitlines()
    peer_lines = peer_text.splitlines()
    base_map = base_surf.symbol_map()
    peer_map = peer_surf.symbol_map()
    changed: list[str] = []
    for name in sorted(set(base_map) & set(peer_map)):
        bs, ps = base_map[name], peer_map[name]
        b_slice = "\n".join(base_lines[max(0, bs.start_line - 1) : bs.end_line])
        p_slice = "\n".join(peer_lines[max(0, ps.start_line - 1) : ps.end_line])
        if b_slice != p_slice:
            changed.append(name)
    return tuple(changed)


def diff_abi_surfaces(
    base_surface: ABISurface,
    peer_surface: ABISurface,
    *,
    base_text: str | None = None,
    peer_text: str | None = None,
) -> ABIDiff:
    """Compare ``base_surface`` and ``peer_surface`` to determine ABI vs body-only changes."""
    base_syms = base_surface.symbol_abi_hashes
    peer_syms = peer_surface.symbol_abi_hashes
    added = tuple(sorted(set(peer_syms) - set(base_syms)))
    removed = tuple(sorted(set(base_syms) - set(peer_syms)))
    changed_abi = tuple(
        sorted(name for name in (set(base_syms) & set(peer_syms)) if base_syms[name] != peer_syms[name])
    )
    abi_changed = (
        base_surface.file_abi_hash != peer_surface.file_abi_hash
        or bool(added)
        or bool(removed)
        or bool(changed_abi)
    )
    body_changed = base_surface.body_hash != peer_surface.body_hash
    modified_bodies = (
        diff_modified_body_symbols(peer_surface.path, base_text, peer_text)
        if body_changed and base_text is not None and peer_text is not None
        else ()
    )
    return ABIDiff(
        path=peer_surface.path,
        abi_changed=abi_changed,
        body_changed=body_changed,
        base_abi_hash=base_surface.file_abi_hash,
        peer_abi_hash=peer_surface.file_abi_hash,
        added_symbols=added,
        removed_symbols=removed,
        changed_abi_symbols=changed_abi,
        modified_body_symbols=modified_bodies,
    )
