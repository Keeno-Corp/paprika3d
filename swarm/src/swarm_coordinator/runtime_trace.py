"""Stdlib-only runtime import and call tracing for Python repositories.

Captures cross-file runtime call edges (via ``sys.setprofile``) and runtime
module/symbol import edges (via ``sys.modules``) during ``pytest`` or direct
Python execution, plus a star-import-safe static fallback when no runtime
trace exists yet.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Callable, Mapping

_DEFAULT_MAX_EDGES = 4096
_TRACE_ENV_OUT = "SWARM_RUNTIME_TRACE_OUT"
_TRACE_ENV_REPO = "SWARM_RUNTIME_TRACE_REPO"
_SKIP_SYMBOLS = frozenset({"<module>", "<listcomp>", "<dictcomp>", "<setcomp>", "<genexpr>", "<lambda>"})


def _norm_rel_path(repo_root: Path, filename: str | None) -> str | None:
    if not filename or filename.startswith("<"):
        return None
    try:
        resolved = Path(filename).resolve()
        rel = resolved.relative_to(repo_root)
    except (OSError, ValueError):
        return None
    parts = rel.parts
    if not parts or any(p in {".git", "__pycache__", "site-packages", "dist-packages"} for p in parts):
        return None
    rel_str = rel.as_posix()
    return rel_str if rel_str.endswith(".py") else None


def _source_digest(repo_root: Path, caller: str) -> str | None:
    try:
        path = (repo_root / caller).resolve()
        path.relative_to(repo_root)
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, ValueError, RuntimeError):
        return None


@dataclass
class RuntimeTrace:
    """Repo-relative runtime call and import edges observed during execution."""

    call_edges: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    import_edges: dict[str, list[str]] = field(default_factory=dict)
    imported_symbols: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    source_digests: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "call_edges": self.call_edges,
            "import_edges": self.import_edges,
            "imported_symbols": self.imported_symbols,
            "source_digests": self.source_digests,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> RuntimeTrace:
        if not isinstance(data, Mapping):
            return cls()
        raw_calls = data.get("call_edges")
        call_edges: dict[str, dict[str, list[str]]] = {}
        if isinstance(raw_calls, Mapping):
            for caller, targets in raw_calls.items():
                if not isinstance(caller, str) or not isinstance(targets, Mapping):
                    continue
                inner: dict[str, list[str]] = {}
                for target, syms in targets.items():
                    if isinstance(target, str) and isinstance(syms, list):
                        clean = sorted({str(s) for s in syms if isinstance(s, str) and s})
                        if clean:
                            inner[target] = clean
                if inner:
                    call_edges[caller] = inner

        raw_imports = data.get("import_edges")
        import_edges: dict[str, list[str]] = {}
        if isinstance(raw_imports, Mapping):
            for caller, targets in raw_imports.items():
                if isinstance(caller, str) and isinstance(targets, list):
                    clean = sorted({str(t) for t in targets if isinstance(t, str) and t and t != caller})
                    if clean:
                        import_edges[caller] = clean

        raw_imp_syms = data.get("imported_symbols")
        imported_symbols: dict[str, dict[str, list[str]]] = {}
        if isinstance(raw_imp_syms, Mapping):
            for caller, targets in raw_imp_syms.items():
                if not isinstance(caller, str) or not isinstance(targets, Mapping):
                    continue
                inner_syms: dict[str, list[str]] = {}
                for target, syms in targets.items():
                    if isinstance(target, str) and isinstance(syms, list):
                        clean = sorted({str(s) for s in syms if isinstance(s, str) and s})
                        if clean:
                            inner_syms[target] = clean
                if inner_syms:
                    imported_symbols[caller] = inner_syms

        raw_digests = data.get("source_digests")
        return cls(
            call_edges=call_edges,
            import_edges=import_edges,
            imported_symbols=imported_symbols,
            source_digests={
                caller: digest for caller, digest in raw_digests.items()
                if isinstance(caller, str) and isinstance(digest, str) and len(digest) == 64
                and (caller in call_edges or caller in import_edges or caller in imported_symbols)
            } if isinstance(raw_digests, Mapping) else {},
        )

    def is_empty(self) -> bool:
        return not (self.call_edges or self.import_edges or self.imported_symbols)


def merge_runtime_traces(
    base: RuntimeTrace,
    delta: RuntimeTrace,
    *,
    max_edges: int = _DEFAULT_MAX_EDGES,
) -> RuntimeTrace:
    """Merge edges of the same source revision with bounded edge counts."""
    calls: dict[str, dict[str, set[str]]] = {}
    source_digests = base.source_digests | delta.source_digests
    for trace in (base, delta):
        for caller, targets in trace.call_edges.items():
            if trace.source_digests.get(caller) != source_digests.get(caller):
                continue
            c_map = calls.setdefault(caller, {})
            for target, syms in targets.items():
                if target == caller:
                    continue
                c_map.setdefault(target, set()).update(syms)

    imports: dict[str, set[str]] = {}
    for trace in (base, delta):
        for caller, targets in trace.import_edges.items():
            if trace.source_digests.get(caller) != source_digests.get(caller):
                continue
            imports.setdefault(caller, set()).update(t for t in targets if t != caller)

    imp_syms: dict[str, dict[str, set[str]]] = {}
    for trace in (base, delta):
        for caller, targets in trace.imported_symbols.items():
            if trace.source_digests.get(caller) != source_digests.get(caller):
                continue
            s_map = imp_syms.setdefault(caller, {})
            for target, syms in targets.items():
                if target == caller:
                    continue
                s_map.setdefault(target, set()).update(syms)

    def _cap_nested(nested: dict[str, dict[str, set[str]]]) -> dict[str, dict[str, list[str]]]:
        out: dict[str, dict[str, list[str]]] = {}
        count = 0
        for caller in sorted(nested):
            inner: dict[str, list[str]] = {}
            for target in sorted(nested[caller]):
                if count >= max_edges:
                    break
                syms = sorted(nested[caller][target])[:256]
                if syms:
                    inner[target] = syms
                    count += len(syms)
            if inner:
                out[caller] = inner
            if count >= max_edges:
                break
        return out

    capped_imports: dict[str, list[str]] = {}
    imp_count = 0
    for caller in sorted(imports):
        if imp_count >= max_edges:
            break
        targets = sorted(imports[caller])[: max(1, max_edges - imp_count)]
        if targets:
            capped_imports[caller] = targets
            imp_count += len(targets)

    capped_calls = _cap_nested(calls)
    capped_symbols = _cap_nested(imp_syms)
    return RuntimeTrace(
        call_edges=capped_calls,
        import_edges=capped_imports,
        imported_symbols=capped_symbols,
        source_digests={
            caller: digest for caller, digest in source_digests.items()
            if caller in capped_calls or caller in capped_imports or caller in capped_symbols
        },
    )


def _secure_trace_dir() -> Path:
    """Return a current-user-owned 0700 temp directory for runtime traces."""
    uid = os.getuid() if hasattr(os, "getuid") else None
    suffix = f"-{uid}" if uid is not None else ""
    trace_dir = Path(tempfile.gettempdir()) / f"swarm-runtime-traces{suffix}"
    try:
        if not trace_dir.exists() and not trace_dir.is_symlink():
            trace_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = os.lstat(trace_dir)
        is_dir = not trace_dir.is_symlink() and trace_dir.is_dir()
        uid_ok = uid is None or st.st_uid == uid
        if is_dir and uid_ok:
            if uid is not None and (st.st_mode & 0o077):
                os.chmod(trace_dir, 0o700)
            return trace_dir
    except OSError:
        pass
    return Path(tempfile.mkdtemp(prefix=f"swarm-runtime-traces{suffix}-"))


def runtime_trace_path_for(repo_root: Path | str, agent_id: str) -> Path:
    """Return a worktree-external trace path so ``git status`` stays clean."""
    root_str = str(Path(repo_root).resolve())
    digest = hashlib.sha256(f"{root_str}\0{agent_id}".encode("utf-8")).hexdigest()[:20]
    trace_dir = _secure_trace_dir()
    return trace_dir / f"trace-{digest}.json"


def load_runtime_trace(path: Path | str | None) -> RuntimeTrace:
    if path is None:
        return RuntimeTrace()
    p = Path(path)
    if not p.is_file():
        return RuntimeTrace()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return RuntimeTrace()
    return RuntimeTrace.from_dict(data)


def save_runtime_trace(path: Path | str, trace: RuntimeTrace) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    merged = merge_runtime_traces(load_runtime_trace(p), trace)
    fd, tmp_name = tempfile.mkstemp(prefix=".trace-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(merged.to_dict(), fh, sort_keys=True)
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class RuntimeEdgeCollector:
    """In-process ``sys.setprofile`` + ``sys.modules`` collector for a repo."""

    def __init__(self, repo_root: Path | str, *, max_edges: int = _DEFAULT_MAX_EDGES) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.max_edges = max(1, int(max_edges))
        self._code_cache: dict[Any, tuple[str | None, str]] = {}
        self._call_edges: dict[str, dict[str, set[str]]] = {}
        self._source_digests: dict[str, str | None] = {}
        self._edge_count = 0
        self._prev_profile: Any = None

    def _code_info(self, code: Any) -> tuple[str | None, tuple[str, ...]]:
        cached = self._code_cache.get(code)
        if cached is not None:
            return cached
        rel = _norm_rel_path(self.repo_root, getattr(code, "co_filename", None))
        name = str(getattr(code, "co_name", "") or "")
        qual = str(getattr(code, "co_qualname", "") or "")
        if "<locals>." in qual:
            qual = qual.rsplit("<locals>.", 1)[-1]
        names: list[str] = []
        if qual and qual not in _SKIP_SYMBOLS:
            names.append(qual)
        if name and name not in _SKIP_SYMBOLS and name not in names:
            names.append(name)
        info = (rel, tuple(names))
        self._code_cache[code] = info
        return info

    def _profile(self, frame: Any, event: str, arg: Any) -> None:
        if event != "call":
            return
        target_path, target_names = self._code_info(frame.f_code)
        if target_path is not None and target_path not in self._source_digests:
            self._source_digests[target_path] = _source_digest(self.repo_root, target_path)
        if self._edge_count >= self.max_edges or target_path is None or not target_names:
            return
        back = frame.f_back
        if back is None:
            return
        caller_path, _ = self._code_info(back.f_code)
        if caller_path is None or caller_path == target_path:
            return
        if caller_path not in self._source_digests:
            self._source_digests[caller_path] = _source_digest(self.repo_root, caller_path)
        targets = self._call_edges.setdefault(caller_path, {})
        syms = targets.setdefault(target_path, set())
        for target_name in target_names:
            if target_name not in syms:
                syms.add(target_name)
                self._edge_count += 1

    def __enter__(self) -> RuntimeEdgeCollector:
        for mod in list(sys.modules.values()):
            if mod is None:
                continue
            mod_file = getattr(mod, "__file__", None)
            rel = _norm_rel_path(self.repo_root, mod_file if isinstance(mod_file, str) else None)
            if rel is not None and rel not in self._source_digests:
                self._source_digests[rel] = _source_digest(self.repo_root, rel)
        self._prev_profile = sys.getprofile()
        sys.setprofile(self._profile)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        sys.setprofile(self._prev_profile)

    def snapshot(self) -> RuntimeTrace:
        """Harvest recorded call edges plus loaded ``sys.modules`` import edges."""
        import_edges: dict[str, set[str]] = {}
        imported_symbols: dict[str, dict[str, set[str]]] = {}

        mod_file_by_name: dict[str, str] = {}
        repo_mods: list[tuple[str, Any, str]] = []
        for mod_name, mod in list(sys.modules.items()):
            if mod is None:
                continue
            mod_file = getattr(mod, "__file__", None)
            rel = _norm_rel_path(self.repo_root, mod_file if isinstance(mod_file, str) else None)
            if rel is not None:
                mod_file_by_name[mod_name] = rel
                repo_mods.append((mod_name, mod, rel))

        for _, mod, caller_path in repo_mods:
            mod_dict = getattr(mod, "__dict__", None)
            if not isinstance(mod_dict, Mapping):
                continue
            for attr_name, val in list(mod_dict.items()):
                if not isinstance(attr_name, str) or (attr_name.startswith("__") and attr_name.endswith("__")):
                    continue
                target_path: str | None = None
                target_symbol: str | None = None
                if inspect.ismodule(val):
                    target_path = _norm_rel_path(
                        self.repo_root,
                        getattr(val, "__file__", None) if isinstance(getattr(val, "__file__", None), str) else None,
                    )
                else:
                    val_mod = getattr(val, "__module__", None)
                    if isinstance(val_mod, str):
                        target_path = mod_file_by_name.get(val_mod)
                        if target_path is not None:
                            orig_name = getattr(val, "__name__", None)
                            target_symbol = orig_name if isinstance(orig_name, str) and orig_name else attr_name
                if target_path is None or target_path == caller_path:
                    continue
                import_edges.setdefault(caller_path, set()).add(target_path)
                if target_symbol and target_symbol not in _SKIP_SYMBOLS:
                    imported_symbols.setdefault(caller_path, {}).setdefault(target_path, set()).add(target_symbol)
                    if attr_name != target_symbol:
                        imported_symbols[caller_path][target_path].add(attr_name)

        source_digests: dict[str, str] = {}
        for caller in self._call_edges.keys() | import_edges.keys() | imported_symbols.keys():
            digest = _source_digest(self.repo_root, caller)
            if digest is not None and self._source_digests.get(caller, digest) == digest:
                source_digests[caller] = digest
        call_dict = {
            caller: {target: sorted(syms) for target, syms in sorted(targets.items()) if syms}
            for caller, targets in sorted(self._call_edges.items())
            if caller in source_digests
        }
        imp_dict = {
            caller: sorted(targets)
            for caller, targets in sorted(import_edges.items())
            if targets and caller in source_digests
        }
        imp_sym_dict = {
            caller: {target: sorted(syms) for target, syms in sorted(targets.items()) if syms}
            for caller, targets in sorted(imported_symbols.items())
            if caller in source_digests
        }
        return RuntimeTrace(
            call_edges=call_dict,
            import_edges=imp_dict,
            imported_symbols=imp_sym_dict,
            source_digests=source_digests,
        )


def trace_python_runtime_in_process(
    repo_root: Path | str,
    fn: Callable[[], Any],
    *,
    max_edges: int = _DEFAULT_MAX_EDGES,
) -> tuple[Any, RuntimeTrace]:
    """Run ``fn()`` under ``RuntimeEdgeCollector`` and return ``(result, trace)``."""
    collector = RuntimeEdgeCollector(repo_root, max_edges=max_edges)
    with collector:
        result = fn()
    return result, collector.snapshot()


def runtime_evidence_for_path(
    trace: RuntimeTrace,
    focus_path: str,
    *,
    repo_root: Path | str | None = None,
    max_calls: int = 128,
    max_imports: int = 128,
) -> dict[str, Any]:
    """Project a trace onto a caller, checking source freshness for live worktrees.

    Returns:
      - ``runtime_imports``: direct + 2-hop repo-relative target paths reached
        from ``focus_path`` via runtime imports or runtime calls.
      - ``runtime_calls``: structured call/import symbol edges
        ``{"target_path", "symbol", "caller_path", "source"}``.
    """
    root = Path(repo_root).resolve() if repo_root is not None else None

    def fresh(caller: str) -> bool:
        if root is None:
            return True
        digest = trace.source_digests.get(caller)
        return digest is not None and digest == _source_digest(root, caller)

    if not fresh(focus_path):
        return {"runtime_imports": [], "runtime_calls": []}

    direct_targets: set[str] = set()
    direct_targets.update(trace.import_edges.get(focus_path, ()))
    direct_targets.update(trace.call_edges.get(focus_path, {}).keys())
    direct_targets.update(trace.imported_symbols.get(focus_path, {}).keys())
    direct_targets.discard(focus_path)

    two_hop: set[str] = set(direct_targets)
    for hop1 in list(direct_targets):
        if not fresh(hop1):
            continue
        two_hop.update(trace.import_edges.get(hop1, ()))
        two_hop.update(trace.call_edges.get(hop1, {}).keys())
    two_hop.discard(focus_path)

    calls: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for target, syms in sorted(trace.call_edges.get(focus_path, {}).items()):
        if target == focus_path:
            continue
        for sym in syms:
            key = (target, sym)
            if key in seen:
                continue
            seen.add(key)
            calls.append({
                "target_path": target,
                "symbol": sym,
                "caller_path": focus_path,
                "source": "runtime_call",
            })
            if len(calls) >= max_calls:
                break
        if len(calls) >= max_calls:
            break

    if len(calls) < max_calls:
        for target, syms in sorted(trace.imported_symbols.get(focus_path, {}).items()):
            if target == focus_path:
                continue
            for sym in syms:
                key = (target, sym)
                if key in seen:
                    continue
                seen.add(key)
                calls.append({
                    "target_path": target,
                    "symbol": sym,
                    "caller_path": focus_path,
                    "source": "runtime_import",
                })
                if len(calls) >= max_calls:
                    break
            if len(calls) >= max_calls:
                break

    return {
        "runtime_imports": sorted(two_hop)[:max_imports],
        "runtime_calls": calls,
    }


def _resolve_python_module_path(repo_root: Path, focus_path: str, module: str | None, level: int) -> str | None:
    """Resolve a Python relative or absolute import module to a repo-relative ``.py`` path."""
    focus_parts = Path(focus_path).with_suffix("").parts
    pkg_parts = list(focus_parts[:-1]) if focus_parts else []
    if level > 0:
        up = level - 1
        if up > len(pkg_parts):
            return None
        base_parts = pkg_parts[: len(pkg_parts) - up] if up else pkg_parts
        mod_parts = base_parts + ([p for p in (module or "").split(".") if p])
    else:
        mod_parts = [p for p in (module or "").split(".") if p]
    if not mod_parts:
        return None

    for prefix in (repo_root, repo_root / "src"):
        cand_file = prefix.joinpath(*mod_parts).with_suffix(".py")
        if cand_file.is_file():
            return _norm_rel_path(repo_root, str(cand_file))
        cand_pkg = prefix.joinpath(*mod_parts, "__init__.py")
        if cand_pkg.is_file():
            return _norm_rel_path(repo_root, str(cand_pkg))
    return None


def _exported_python_symbols(repo_root: Path, rel_path: str) -> list[str]:
    """Return top-level public symbol names defined in ``rel_path``."""
    try:
        tree = ast.parse((repo_root / rel_path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return []
    all_names: list[str] | None = None
    defined: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                defined.append(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if target.id == "__all__" and isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
                        names = [
                            elt.value
                            for elt in node.value.elts
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                        ]
                        if names:
                            all_names = names
                    elif not target.id.startswith("_"):
                        defined.append(target.id)
    return sorted(set(all_names if all_names is not None else defined))


def python_static_import_edges_star_safe(
    repo_root: Path | str,
    focus_path: str,
    source: str | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    """Resolve static Python imports for ``focus_path`` without aborting on ``import *``.

    Returns ``(imported_paths, imported_symbols_by_path)``.
    """
    root = Path(repo_root).resolve()
    if source is None:
        try:
            source = (root / focus_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return [], {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [], {}

    imported_paths: set[str] = set()
    imported_syms: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                resolved = _resolve_python_module_path(root, focus_path, alias.name, 0)
                if resolved and resolved != focus_path:
                    imported_paths.add(resolved)
        elif isinstance(node, ast.ImportFrom):
            base_target = _resolve_python_module_path(root, focus_path, node.module, node.level)
            for alias in node.names:
                if alias.name == "*":
                    if base_target and base_target != focus_path:
                        imported_paths.add(base_target)
                        exported = _exported_python_symbols(root, base_target)
                        if exported:
                            imported_syms.setdefault(base_target, set()).update(exported)
                    continue
                sub_mod = f"{node.module}.{alias.name}" if node.module else alias.name
                sub_target = _resolve_python_module_path(root, focus_path, sub_mod, node.level)
                if sub_target and sub_target != focus_path:
                    imported_paths.add(sub_target)
                elif base_target and base_target != focus_path:
                    imported_paths.add(base_target)
                    imported_syms.setdefault(base_target, set()).add(alias.name)

    return (
        sorted(imported_paths),
        {target: sorted(syms) for target, syms in sorted(imported_syms.items()) if syms},
    )


PYTEST_WITH_RUNTIME_TRACE_WRAPPER = """
import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import pytest

class ExecutionCheck:
    passed = False

    def __init__(self):
        self.passed_nodeids = []
        self.failed_nodeids = []

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self.passed = True
            self.passed_nodeids.append(report.nodeid)
        elif report.failed:
            self.failed_nodeids.append(report.nodeid)

    def pytest_collectreport(self, report):
        if report.failed and getattr(report, "nodeid", None):
            self.failed_nodeids.append(report.nodeid)

_trace_out = os.environ.get("SWARM_RUNTIME_TRACE_OUT")
_trace_repo = os.environ.get("SWARM_RUNTIME_TRACE_REPO")
_skip_syms = {"<module>", "<listcomp>", "<dictcomp>", "<setcomp>", "<genexpr>", "<lambda>"}
_code_cache = {}
_call_edges = {}
_call_source_digests = {}
_edge_count = 0
_max_edges = 4096
_root_path = Path(_trace_repo).resolve() if _trace_repo else None

def _norm_rel(filename):
    if not filename or filename.startswith("<") or _root_path is None:
        return None
    try:
        rel = Path(filename).resolve().relative_to(_root_path)
    except (OSError, ValueError):
        return None
    parts = rel.parts
    if not parts or any(p in {".git", "__pycache__", "site-packages", "dist-packages"} for p in parts):
        return None
    s = rel.as_posix()
    return s if s.endswith(".py") else None

def _code_info(code):
    cached = _code_cache.get(code)
    if cached is not None:
        return cached
    rel = _norm_rel(getattr(code, "co_filename", None))
    name = str(getattr(code, "co_name", "") or "")
    qual = str(getattr(code, "co_qualname", "") or "")
    if "<locals>." in qual:
        qual = qual.rsplit("<locals>.", 1)[-1]
    names = []
    if qual and qual not in _skip_syms:
        names.append(qual)
    if name and name not in _skip_syms and name not in names:
        names.append(name)
    info = (rel, tuple(names))
    _code_cache[code] = info
    return info

def _caller_digest(caller):
    try:
        path = (_root_path / caller).resolve()
        path.relative_to(_root_path)
        if path.is_file():
            return hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, ValueError, RuntimeError):
        pass
    return None

def _profile(frame, event, arg):
    global _edge_count
    if event != "call":
        return
    t_path, t_names = _code_info(frame.f_code)
    if t_path is not None and t_path not in _call_source_digests:
        _call_source_digests[t_path] = _caller_digest(t_path)
    if _edge_count >= _max_edges or t_path is None or not t_names:
        return
    back = frame.f_back
    if back is None:
        return
    c_path, _ = _code_info(back.f_code)
    if c_path is None or c_path == t_path:
        return
    if c_path not in _call_source_digests:
        _call_source_digests[c_path] = _caller_digest(c_path)
    syms = _call_edges.setdefault(c_path, {}).setdefault(t_path, set())
    for t_name in t_names:
        if t_name not in syms:
            syms.add(t_name)
            _edge_count += 1

def _flush_trace():
    if not _trace_out or _root_path is None:
        return
    try:
        imp_edges = {}
        imp_syms = {}
        mod_file_by_name = {}
        repo_mods = []
        for mod_name, mod in list(sys.modules.items()):
            if mod is None:
                continue
            mf = getattr(mod, "__file__", None)
            rel = _norm_rel(mf if isinstance(mf, str) else None)
            if rel is not None:
                mod_file_by_name[mod_name] = rel
                repo_mods.append((mod_name, mod, rel))
        for _, mod, c_path in repo_mods:
            md = getattr(mod, "__dict__", None)
            if not isinstance(md, dict):
                continue
            for attr, val in list(md.items()):
                if not isinstance(attr, str) or (attr.startswith("__") and attr.endswith("__")):
                    continue
                t_path = None
                t_sym = None
                if inspect.ismodule(val):
                    mf = getattr(val, "__file__", None)
                    t_path = _norm_rel(mf if isinstance(mf, str) else None)
                else:
                    vm = getattr(val, "__module__", None)
                    if isinstance(vm, str):
                        t_path = mod_file_by_name.get(vm)
                        if t_path is not None:
                            orig = getattr(val, "__name__", None)
                            t_sym = orig if isinstance(orig, str) and orig else attr
                if t_path is None or t_path == c_path:
                    continue
                imp_edges.setdefault(c_path, set()).add(t_path)
                if t_sym and t_sym not in _skip_syms:
                    imp_syms.setdefault(c_path, {}).setdefault(t_path, set()).add(t_sym)
                    if attr != t_sym:
                        imp_syms[c_path][t_path].add(attr)
        out_path = Path(_trace_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        source_digests = {}
        for caller in _call_edges.keys() | imp_edges.keys() | imp_syms.keys():
            digest = _caller_digest(caller)
            if digest is not None and _call_source_digests.get(caller, digest) == digest:
                source_digests[caller] = digest
        def _serialize_nested(new_sets):
            return {
                c: {t: sorted(ss)[:256] for t, ss in sorted(ts.items()) if ss}
                for c, ts in sorted(new_sets.items()) if c in source_digests
            }
        payload = {
            "version": 1,
            "call_edges": _serialize_nested(_call_edges),
            "import_edges": {c: sorted(ts) for c, ts in sorted(imp_edges.items()) if ts and c in source_digests},
            "imported_symbols": _serialize_nested(imp_syms),
            "source_digests": source_digests,
        }
        fd, tmp_name = tempfile.mkstemp(prefix=".trace-", suffix=".tmp", dir=str(out_path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, sort_keys=True)
        os.replace(tmp_name, out_path)
    except Exception:
        pass

check = ExecutionCheck()
if _trace_out and _root_path is not None:
    for _mod in list(sys.modules.values()):
        if _mod is None:
            continue
        _mf = getattr(_mod, "__file__", None)
        _rel = _norm_rel(_mf if isinstance(_mf, str) else None)
        if _rel is not None and _rel not in _call_source_digests:
            _call_source_digests[_rel] = _caller_digest(_rel)
    sys.setprofile(_profile)
try:
    status = pytest.main(sys.argv[1:], plugins=[check])
finally:
    if _trace_out and _root_path is not None:
        sys.setprofile(None)
        _flush_trace()
    _passed_out = os.environ.get("SWARM_PASSED_TESTS_OUT")
    if _passed_out:
        try:
            Path(_passed_out).write_text(json.dumps(check.passed_nodeids), encoding="utf-8")
        except Exception:
            pass
    _failed_out = os.environ.get("SWARM_FAILED_TESTS_OUT")
    if _failed_out:
        try:
            Path(_failed_out).write_text(json.dumps(check.failed_nodeids), encoding="utf-8")
        except Exception:
            pass
if status == 0 and not check.passed:
    print("Verification requires at least one passing test.", file=sys.stderr)
    status = pytest.ExitCode.NO_TESTS_COLLECTED
sys.exit(status)
"""
