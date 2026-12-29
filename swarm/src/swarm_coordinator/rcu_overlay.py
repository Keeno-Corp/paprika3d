"""Generation-pinned live read-only RCU dependency overlay for git worktrees.

Keeps every worker's own writes strictly private in its worktree (never mutating
a caller's git index or working tree; no ``--skip-worktree``).

Publication lifecycle:
- When a peer reaches a verified gate (**test-green**, or **commit-verified**
  fallback — never raw syntax-only mid-refactor saves), modified peer files are
  atomically published to ``<git-common-dir>/swarm-coordinator/rcu/<gen>/<path>``
  using a dedicated file lock completely outside ``DecisionBoardSlot.lock``.
- Generations are immutable snapshots with read-only (``0o444``) files and an
  atomically replaced ``latest.json`` pointer so readers are 100% lock-free.

Caller read/test overlay:
- On ``read_file`` / ``run_pytest`` (``READ_TOOLS`` / ``TEST_TOOLS``), the caller
  pins one generation ``<gen>`` and overlays **only unowned imported dependencies**
  (resolved via ``GitImportGraph``, strictly excluding files in the caller's own
  ``git diff --name-only`` and files published by the caller itself) ahead of
  ``base_sha`` via ``sitecustomize.py`` (``sys.meta_path`` / ``PYTHONPATH``) and
  read-through file shadowing.
"""

from __future__ import annotations

import ast
import base64
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import difflib
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import ssl
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Iterable, Iterator, Literal, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request

from swarm_coordinator.git_snoop import list_head_commit_paths, resolve_repo_context
from swarm_coordinator.import_graph import (
    GitImportGraph,
    _SOURCE_SUFFIXES,
    _imports_for,
    _safe_path,
    fast_js_import_specifiers,
    js_targets,
    reexport_imports_for,
)
from swarm_coordinator.ts_extractor import (
    extract_ts_import_bindings,
    extract_ts_member_accesses,
    extract_ts_surface,
    find_tsconfig_for_importer,
    is_ts_barrel_path,
    is_ts_js_path,
    parse_ts_barrel,
    resolve_ts_import_specifier,
)

RCU_ENV_ENABLED = "SWARM_RCU_OVERLAY"
RCU_MANIFEST_ENV = "SWARM_RCU_OVERLAY_MANIFEST"
RCU_SITE_DIR = Path(__file__).resolve().parent / "_rcu_site"
_RCU_GEN_MANIFEST_NAME = ".swarm_rcu_manifest.json"
_EXCLUDED_PATH_PARTS = frozenset(
    {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".venv", "venv"}
)
_VALID_TRIGGERS = frozenset({"test_green", "commit_verified"})
RCU_WIRE_MAX_FILE_BYTES = 2 * 1024 * 1024
RCU_WIRE_MAX_BATCH_BYTES = 6 * 1024 * 1024
RCU_WIRE_MAX_PULL_BYTES = 64 * 1024 * 1024
RCU_WIRE_MAX_FILES_PER_PUSH = 256
_WIRE_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP 3xx redirects so bearer tokens are never forwarded to another origin or plain HTTP."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"Refusing HTTP {code} redirect during authenticated RCU delta sync",
            headers,
            fp,
        )


def _default_tls_context() -> ssl.SSLContext:
    """Return a strict TLS context that locates system/certifi CAs on macOS Framework Python."""
    env_ca = os.environ.get("SSL_CERT_FILE", "").strip()
    if env_ca and os.path.isfile(env_ca):
        return ssl.create_default_context(cafile=env_ca)
    try:
        import certifi  # type: ignore[import-untyped]

        ca_path = certifi.where()
        if ca_path and os.path.isfile(ca_path):
            return ssl.create_default_context(cafile=ca_path)
    except Exception:
        pass
    if os.path.isfile("/etc/ssl/cert.pem"):
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ssl.create_default_context()


def _build_no_redirect_opener() -> urllib.request.OpenerDirector:
    opener = urllib.request.build_opener(
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=_default_tls_context()),
    )
    opener.addheaders = [("User-Agent", "swarm-coordinator/0.3.0")]
    return opener


_IN_MEMORY_MERGE_MAX_DIFF_LINES = 2500


def _merge_three_way_in_memory(
    ours: bytes,
    base: bytes,
    theirs: bytes,
    *,
    rel_posix: str = "",
) -> tuple[bytes, bool]:
    """Pure in-memory 3-way line merge (zero disk I/O, zero subprocesses) for diskless RCU boards."""
    if ours == theirs:
        return ours, True
    if ours == base:
        return theirs, True
    if theirs == base:
        return ours, True
    if b"\x00" in ours or b"\x00" in base or b"\x00" in theirs:
        return theirs, False
    try:
        base_txt = base.decode("utf-8")
        ours_txt = ours.decode("utf-8")
        theirs_txt = theirs.decode("utf-8")
    except UnicodeDecodeError:
        return theirs, False

    base_lines = base_txt.splitlines(keepends=True)
    ours_lines = ours_txt.splitlines(keepends=True)
    theirs_lines = theirs_txt.splitlines(keepends=True)

    # O(N) common-prefix and common-suffix stripping prevents SequenceMatcher stalls on large/repetitive files.
    prefix_len = 0
    min_len = min(len(base_lines), len(ours_lines), len(theirs_lines))
    while (
        prefix_len < min_len
        and base_lines[prefix_len] == ours_lines[prefix_len] == theirs_lines[prefix_len]
    ):
        prefix_len += 1
    b_mid = base_lines[prefix_len:]
    o_mid = ours_lines[prefix_len:]
    t_mid = theirs_lines[prefix_len:]
    suffix_len = 0
    min_mid = min(len(b_mid), len(o_mid), len(t_mid))
    while (
        suffix_len < min_mid
        and b_mid[len(b_mid) - 1 - suffix_len]
        == o_mid[len(o_mid) - 1 - suffix_len]
        == t_mid[len(t_mid) - 1 - suffix_len]
    ):
        suffix_len += 1
    if suffix_len:
        suffix_lines = b_mid[len(b_mid) - suffix_len :]
        b_mid = b_mid[: len(b_mid) - suffix_len]
        o_mid = o_mid[: len(o_mid) - suffix_len]
        t_mid = t_mid[: len(t_mid) - suffix_len]
    else:
        suffix_lines = []
    prefix_lines = base_lines[:prefix_len]

    if max(len(b_mid), len(o_mid), len(t_mid)) > _IN_MEMORY_MERGE_MAX_DIFF_LINES:
        return theirs, False

    def _edits(target: list[str]) -> list[tuple[int, int, list[str]]]:
        sm = difflib.SequenceMatcher(None, b_mid, target, autojunk=True)
        out: list[tuple[int, int, list[str]]] = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "equal":
                out.append((i1, i2, target[j1:j2]))
        return out

    ext = PurePosixPath(rel_posix).suffix.lower() if rel_posix else ""

    def _try_fold_overlap(
        b_seg: list[str],
        o_seg: list[str],
        t_seg: list[str],
        preceding_lines: list[str],
    ) -> list[str] | None:
        if not ext:
            return None
        try:
            from swarm_coordinator import merge_resolver as _mr
        except Exception:
            return None
        b_plain = [ln.rstrip("\r\n") for ln in b_seg]
        o_plain = [ln.rstrip("\r\n") for ln in o_seg]
        t_plain = [ln.rstrip("\r\n") for ln in t_seg]
        prev_plain = [ln.rstrip("\r\n") for ln in preceding_lines]
        prev_nb = next((ln for ln in reversed(prev_plain) if ln.strip()), None)
        folded: list[str] | None = None
        if ext == ".py":
            folded = _mr._try_fold_py_hunk(o_plain, b_plain, t_plain, prev_line=prev_nb)
        elif ext in _mr._JS_TS_EXTS:
            inside_brace = _mr._is_inside_js_export_brace(prev_plain)
            folded = _mr._try_fold_js_ts_hunk(
                o_plain, b_plain, t_plain, inside_export_brace=inside_brace, prev_line=prev_nb
            )
            if folded is None:
                folded = _try_fold_ts_additive_declarations(
                    o_plain,
                    b_plain,
                    t_plain,
                    rel_posix=rel_posix,
                    has_balanced_braces=_mr._has_balanced_braces,
                )
        elif ext in _mr._RUST_EXTS:
            folded = _mr._try_fold_rust_hunk(o_plain, b_plain, t_plain, prev_line=prev_nb)
        if folded is None:
            return None
        return [f"{ln}\n" for ln in folded]

    ours_edits = _edits(o_mid)
    theirs_edits = _edits(t_mid)
    merged: list[str] = list(prefix_lines)
    pos = 0
    oi = 0
    ti = 0
    while oi < len(ours_edits) or ti < len(theirs_edits):
        if oi < len(ours_edits) and ti < len(theirs_edits):
            o_s, o_e, o_rep = ours_edits[oi]
            t_s, t_e, t_rep = theirs_edits[ti]
            # Identical edit at identical base span -> apply once.
            if o_s == t_s and o_e == t_e and o_rep == t_rep:
                if o_s < pos:
                    return theirs, False
                merged.extend(b_mid[pos:o_s])
                merged.extend(o_rep)
                pos = o_e
                oi += 1
                ti += 1
                continue
            overlaps = (o_s == o_e == t_s == t_e) or (
                (o_e > t_s and t_e > o_s)
                or (o_s == o_e and t_s < o_s < t_e)
                or (t_s == t_e and o_s < t_s < o_e)
            )
            if overlaps:
                span_s = min(o_s, t_s)
                span_e = max(o_e, t_e)
                if span_s < pos:
                    return theirs, False
                merged.extend(b_mid[pos:span_s])
                b_seg = b_mid[span_s:span_e]
                o_seg = b_mid[span_s:o_s] + o_rep + b_mid[o_e:span_e]
                t_seg = b_mid[span_s:t_s] + t_rep + b_mid[t_e:span_e]
                folded_lines = _try_fold_overlap(b_seg, o_seg, t_seg, merged)
                if folded_lines is None:
                    return theirs, False
                merged.extend(folded_lines)
                pos = span_e
                oi += 1
                ti += 1
                continue
            if (o_s, o_e) < (t_s, t_e):
                if o_s < pos:
                    return theirs, False
                merged.extend(b_mid[pos:o_s])
                merged.extend(o_rep)
                pos = o_e
                oi += 1
            else:
                if t_s < pos:
                    return theirs, False
                merged.extend(b_mid[pos:t_s])
                merged.extend(t_rep)
                pos = t_e
                ti += 1
        elif oi < len(ours_edits):
            o_s, o_e, o_rep = ours_edits[oi]
            if o_s < pos:
                return theirs, False
            merged.extend(b_mid[pos:o_s])
            merged.extend(o_rep)
            pos = o_e
            oi += 1
        else:
            t_s, t_e, t_rep = theirs_edits[ti]
            if t_s < pos:
                return theirs, False
            merged.extend(b_mid[pos:t_s])
            merged.extend(t_rep)
            pos = t_e
            ti += 1
    merged.extend(b_mid[pos:])
    merged.extend(suffix_lines)
    merged_txt = "".join(merged)
    if ext == ".py":
        try:
            ast.parse(merged_txt)
        except SyntaxError:
            return theirs, False
        if _py_introduces_duplicate_scope_symbol(merged_txt, ours_txt, theirs_txt):
            return theirs, False
    elif rel_posix and is_ts_barrel_path(rel_posix) and _ts_barrel_has_duplicate_exports(merged_txt):
        return theirs, False
    return merged_txt.encode("utf-8"), True


def rcu_overlay_enabled_from_env() -> bool:
    return os.environ.get(RCU_ENV_ENABLED, "").strip().lower() in ("1", "true", "yes", "on")


def _normalize_rel_path(raw: str) -> str:
    cleaned = str(raw or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _is_publishable_rel_path(rel_posix: str) -> bool:
    if not rel_posix or not _safe_path(rel_posix):
        return False
    if rel_posix == _RCU_GEN_MANIFEST_NAME:
        return False
    parts = PurePosixPath(rel_posix).parts
    if not parts or any(part in _EXCLUDED_PATH_PARTS for part in parts):
        return False
    return True


def _run_git(cwd: Path, *args: str, timeout: float = 10.0) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(args=["git", *args], returncode=124, stdout="", stderr="")


def _git_lines(cwd: Path, *args: str) -> list[str]:
    proc = _run_git(cwd, *args)
    if proc.returncode != 0:
        return []
    return [_normalize_rel_path(ln) for ln in proc.stdout.splitlines() if ln.strip()]


def _resolve_episode_base_sha(root: Path, *, trigger: str = "commit_verified") -> str:
    """Resolve the common base commit SHA for a worktree on first publish."""
    if trigger == "test_green":
        head_proc = _run_git(root, "rev-parse", "--verify", "-q", "HEAD")
        return head_proc.stdout.strip() if head_proc.returncode == 0 else ""
    parent_proc = _run_git(root, "rev-parse", "--verify", "-q", "HEAD~1")
    if parent_proc.returncode == 0 and parent_proc.stdout.strip():
        return parent_proc.stdout.strip()
    head_proc = _run_git(root, "rev-parse", "--verify", "-q", "HEAD")
    return head_proc.stdout.strip() if head_proc.returncode == 0 else ""


def _base_file_exists(
    root: Path,
    rel_posix: str,
    *,
    base_sha: str | None = None,
    trigger: str = "commit_verified",
) -> bool:
    """Return True if ``rel_posix`` existed (even if empty) at ``base_sha``."""
    eff_base = (base_sha or "").strip() or _resolve_episode_base_sha(root, trigger=trigger)
    if not eff_base:
        return False
    try:
        proc = subprocess.run(
            ["git", "cat-file", "-e", f"{eff_base}:{rel_posix}"],
            cwd=str(root),
            capture_output=True,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _read_base_file_bytes(
    root: Path,
    rel_posix: str,
    *,
    base_sha: str | None = None,
    trigger: str = "commit_verified",
) -> bytes:
    """Return file bytes at ``base_sha`` (or inferred base commit), or ``b''`` if absent."""
    eff_base = (base_sha or "").strip() or _resolve_episode_base_sha(root, trigger=trigger)
    if not eff_base:
        return b""
    try:
        proc = subprocess.run(
            ["git", "show", f"{eff_base}:{rel_posix}"],
            cwd=str(root),
            capture_output=True,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return b""
    return proc.stdout if proc.returncode == 0 else b""


def _try_fold_ts_additive_declarations(
    ours: list[str],
    base: list[str],
    theirs: list[str],
    *,
    rel_posix: str,
    has_balanced_braces: Any,
) -> list[str] | None:
    """Fold pure-additive EOF/insertion hunks in TS/TSX when both peers add disjoint top-level declarations."""
    if any(ln.strip() for ln in base):
        return None
    if not any(ln.strip() for ln in ours) or not any(ln.strip() for ln in theirs):
        return None
    ours_txt = "\n".join(ours)
    theirs_txt = "\n".join(theirs)
    if not has_balanced_braces(ours_txt) or not has_balanced_braces(theirs_txt):
        return None
    ours_surf = extract_ts_surface(rel_posix, ours_txt)
    theirs_surf = extract_ts_surface(rel_posix, theirs_txt)
    ours_top = [s for s in ours_surf.symbols if "." not in s.name]
    theirs_top = [s for s in theirs_surf.symbols if "." not in s.name]
    if not ours_top or not theirs_top:
        return None
    ours_names = {s.name for s in ours_top}
    theirs_names = {s.name for s in theirs_top}
    if not ours_names.isdisjoint(theirs_names):
        return None
    if any(s.signature.startswith("export default") for s in ours_top) and any(
        s.signature.startswith("export default") for s in theirs_top
    ):
        return None

    def _fully_covered(lines: list[str], spans: list[Any]) -> bool:
        covered: set[int] = set()
        for sp in spans:
            covered.update(range(sp.start_line, sp.end_line + 1))
        for lineno, ln in enumerate(lines, start=1):
            stripped = ln.strip()
            if not stripped or stripped.startswith(("//", "/*", "*", "*/")):
                continue
            if lineno not in covered:
                return False
        return True

    if not _fully_covered(ours, ours_top) or not _fully_covered(theirs, theirs_top):
        return None
    merged = list(ours)
    if merged and theirs and merged[-1].strip() and theirs[0].strip():
        merged.append("")
    merged.extend(theirs)
    return merged


def _ts_barrel_has_duplicate_exports(source: str) -> bool:
    """Return True if a JS/TS barrel re-exports the same exported symbol name more than once."""
    seen: set[str] = set()
    for b in extract_ts_import_bindings(source):
        if not b.is_reexport or b.is_namespace or not b.local_name:
            continue
        if b.local_name in seen:
            return True
        seen.add(b.local_name)
    return False


_PY_REPEATABLE_DECORATOR_ATTRS = frozenset({"overload", "setter", "deleter", "getter", "register"})


def _py_has_repeatable_decorator(node: ast.AST) -> bool:
    for dec in getattr(node, "decorator_list", ()) or ():
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Name) and target.id in _PY_REPEATABLE_DECORATOR_ATTRS:
            return True
        if isinstance(target, ast.Attribute) and target.attr in _PY_REPEATABLE_DECORATOR_ATTRS:
            return True
    return False


def _py_duplicate_scope_symbols(tree: ast.AST) -> set[tuple[tuple[str, ...], str]]:
    """Return ``(scope_path, symbol_name)`` for every duplicate def/class in the same
    module or class scope (excluding repeatable decorators like ``@overload`` / ``@*.setter``)."""
    dups: set[tuple[tuple[str, ...], str]] = set()

    def _visit_scope(body: Sequence[ast.stmt], scope: tuple[str, ...]) -> None:
        counts: dict[str, int] = {}
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not _py_has_repeatable_decorator(stmt):
                    counts[stmt.name] = counts.get(stmt.name, 0) + 1
            elif isinstance(stmt, ast.ClassDef):
                counts[stmt.name] = counts.get(stmt.name, 0) + 1
                _visit_scope(stmt.body, (*scope, stmt.name))
        for name, cnt in counts.items():
            if cnt > 1:
                dups.add((scope, name))

    if isinstance(tree, ast.Module):
        _visit_scope(tree.body, ())
    return dups


def _py_introduces_duplicate_scope_symbol(merged_src: str, ours_src: str, theirs_src: str) -> bool:
    """True when a Python 3-way merge introduces a duplicate function/method/class
    definition in the same module or class scope that existed in neither parent."""
    try:
        merged_tree = ast.parse(merged_src)
    except SyntaxError:
        return True
    try:
        ours_dups = _py_duplicate_scope_symbols(ast.parse(ours_src))
    except SyntaxError:
        ours_dups = set()
    try:
        theirs_dups = _py_duplicate_scope_symbols(ast.parse(theirs_src))
    except SyntaxError:
        theirs_dups = set()
    return bool(_py_duplicate_scope_symbols(merged_tree) - ours_dups - theirs_dups)


def merge_three_way_file_bytes(
    ours: bytes,
    base: bytes,
    theirs: bytes,
    *,
    rel_posix: str,
) -> tuple[bytes, bool]:
    """3-way merge ``ours`` and ``theirs`` against ``base`` without emitting conflict markers.

    Tries ``git merge-file -p --diff3`` first (clean non-overlapping merge for any
    language), then falls back to deterministic AST / barrel hunk folding from
    ``swarm_coordinator.merge_resolver`` (Python, JS/TS, Rust, additive docs).
    Returns ``(merged_bytes, merged_cleanly)``; on a genuine unresolvable conflict
    returns ``(theirs, False)`` so conflict markers never leak into the RCU overlay.
    """
    if ours == theirs:
        return ours, True
    if ours == base:
        return theirs, True
    if theirs == base:
        return ours, True
    if b"\x00" in ours or b"\x00" in base or b"\x00" in theirs:
        return theirs, False

    with tempfile.TemporaryDirectory(prefix=".swarm-rcu-merge-") as tmp_dir:
        tmp = Path(tmp_dir)
        ours_fp = tmp / "ours"
        base_fp = tmp / "base"
        theirs_fp = tmp / "theirs"
        ours_fp.write_bytes(ours)
        base_fp.write_bytes(base)
        theirs_fp.write_bytes(theirs)
        try:
            proc = subprocess.run(
                ["git", "merge-file", "-p", "--diff3", str(ours_fp), str(base_fp), str(theirs_fp)],
                capture_output=True,
                timeout=10.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return theirs, False

    ext = PurePosixPath(rel_posix).suffix.lower()

    if proc.returncode == 0:
        if ext == ".py":
            try:
                if _py_introduces_duplicate_scope_symbol(
                    proc.stdout.decode("utf-8"),
                    ours.decode("utf-8"),
                    theirs.decode("utf-8"),
                ):
                    return theirs, False
            except UnicodeDecodeError:
                pass
        return proc.stdout, True
    if proc.returncode < 0:
        return theirs, False

    # Overlapping / adjacent hunks: try deterministic AST / barrel merge in-memory.
    try:
        base_txt = base.decode("utf-8")
        ours_txt = ours.decode("utf-8")
        theirs_txt = theirs.decode("utf-8")
        diff3_txt = proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return theirs, False

    try:
        from swarm_coordinator import merge_resolver as _mr
    except Exception:
        return theirs, False

    trailing_nl = diff3_txt.endswith("\n")

    if ext == ".py":
        whole_cand = _mr._try_whole_file_ast_merge(base_txt, ours_txt, theirs_txt)
        if whole_cand is not None and not _mr._ANY_MARKER_RE.search(whole_cand):
            try:
                ast.parse(whole_cand)
                if not _py_introduces_duplicate_scope_symbol(whole_cand, ours_txt, theirs_txt):
                    return whole_cand.encode("utf-8"), True
            except SyntaxError:
                pass
        segments = _mr._parse_diff3_blocks(diff3_txt)
        if segments is not None:
            new_segs: list[dict[str, Any]] = []
            preceding: list[str] = []
            all_folded = True
            for seg in segments:
                if seg["kind"] == "conflict":
                    prev_nb = next((ln for ln in reversed(preceding) if ln.strip()), None)
                    folded = _mr._try_fold_py_hunk(seg["ours"], seg["base"], seg["theirs"], prev_line=prev_nb)
                    if folded is None:
                        all_folded = False
                        break
                    new_segs.append({"kind": "plain", "lines": folded})
                    preceding.extend(folded)
                else:
                    new_segs.append(seg)
                    preceding.extend(seg["lines"])
            if all_folded:
                cand = _mr._render_segments(new_segs, trailing_nl=trailing_nl)
                if not _mr._ANY_MARKER_RE.search(cand):
                    try:
                        ast.parse(cand)
                        if not _py_introduces_duplicate_scope_symbol(cand, ours_txt, theirs_txt):
                            return cand.encode("utf-8"), True
                    except SyntaxError:
                        pass
        return theirs, False

    if ext in _mr._JS_TS_EXTS or ext in _mr._RUST_EXTS:
        segments = _mr._parse_diff3_blocks(diff3_txt)
        if segments is not None:
            new_segs = []
            preceding = []
            all_folded = True
            for seg in segments:
                if seg["kind"] == "conflict":
                    prev_nb = next((ln for ln in reversed(preceding) if ln.strip()), None)
                    if ext in _mr._JS_TS_EXTS:
                        inside_brace = _mr._is_inside_js_export_brace(preceding)
                        folded = _mr._try_fold_js_ts_hunk(
                            seg["ours"],
                            seg["base"],
                            seg["theirs"],
                            inside_export_brace=inside_brace,
                            prev_line=prev_nb,
                        )
                        if folded is None:
                            folded = _try_fold_ts_additive_declarations(
                                seg["ours"],
                                seg["base"],
                                seg["theirs"],
                                rel_posix=rel_posix,
                                has_balanced_braces=_mr._has_balanced_braces,
                            )
                    else:
                        folded = _mr._try_fold_rust_hunk(
                            seg["ours"], seg["base"], seg["theirs"], prev_line=prev_nb
                        )
                    if folded is None:
                        all_folded = False
                        break
                    new_segs.append({"kind": "plain", "lines": folded})
                    preceding.extend(folded)
                else:
                    new_segs.append(seg)
                    preceding.extend(seg["lines"])
            if all_folded:
                cand = _mr._render_segments(new_segs, trailing_nl=trailing_nl)
                if not _mr._ANY_MARKER_RE.search(cand) and _mr._has_balanced_braces(cand):
                    if not (is_ts_barrel_path(rel_posix) and _ts_barrel_has_duplicate_exports(cand)):
                        return cand.encode("utf-8"), True
        return theirs, False

    if ext in _mr._DOC_EXTS:
        segments = _mr._parse_diff3_blocks(diff3_txt)
        if segments is not None and all(
            not any(ln.strip() for ln in s["base"]) for s in segments if s["kind"] == "conflict"
        ):
            new_segs = []
            for seg in segments:
                if seg["kind"] == "conflict":
                    merged_lines = list(seg["ours"])
                    if merged_lines and seg["theirs"] and merged_lines[-1].strip() and seg["theirs"][0].strip():
                        merged_lines.append("")
                    merged_lines.extend(seg["theirs"])
                    new_segs.append({"kind": "plain", "lines": merged_lines})
                else:
                    new_segs.append(seg)
            cand = _mr._render_segments(new_segs, trailing_nl=trailing_nl)
            if not _mr._ANY_MARKER_RE.search(cand):
                return cand.encode("utf-8"), True

    return theirs, False


@dataclass(frozen=True)
class RCUFileEntry:
    path: str
    agent_id: str
    sha256: str
    size: int
    deleted: bool
    trigger: str
    generation: int
    contributors: tuple[str, ...] = ()
    is_new_file: bool = False
    merged_peers: bool = False
    merge_conflict: bool = False
    dropped_peers: tuple[str, ...] = ()


def _extract_top_level_symbols_and_signatures(
    rel_posix: str,
    source_text: str,
    *,
    max_symbols: int = 16,
) -> tuple[list[str], list[str]]:
    """Extract top-level symbol names and compact signatures for Python or JS/TS files."""
    symbols: list[str] = []
    signatures: list[str] = []
    seen: set[str] = set()
    norm = _normalize_rel_path(rel_posix)
    if norm.endswith((".py", ".pyi")):
        try:
            tree = ast.parse(source_text)
        except SyntaxError:
            return [], []
        for node in tree.body:
            if len(symbols) >= max_symbols:
                break
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = node.name
                if name in seen:
                    continue
                seen.add(name)
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                try:
                    args_str = ast.unparse(node.args)
                except Exception:
                    args_str = "..."
                ret_str = ""
                if node.returns is not None:
                    try:
                        ret_str = f" -> {ast.unparse(node.returns)}"
                    except Exception:
                        ret_str = ""
                sig = f"{prefix} {name}({args_str}){ret_str}"[:120]
                symbols.append(name)
                signatures.append(sig)
            elif isinstance(node, ast.ClassDef):
                name = node.name
                if name in seen:
                    continue
                seen.add(name)
                bases = []
                for b in node.bases[:3]:
                    try:
                        bases.append(ast.unparse(b))
                    except Exception:
                        pass
                base_part = f"({', '.join(bases)})" if bases else ""
                symbols.append(name)
                signatures.append(f"class {name}{base_part}"[:120])
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and not (tgt.id.startswith("__") and tgt.id.endswith("__")):
                        if tgt.id not in seen and len(symbols) < max_symbols:
                            seen.add(tgt.id)
                            symbols.append(tgt.id)
                            signatures.append(tgt.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                name = node.target.id
                if name not in seen and not (name.startswith("__") and name.endswith("__")):
                    seen.add(name)
                    try:
                        ann = ast.unparse(node.annotation)
                        sig = f"{name}: {ann}"[:120]
                    except Exception:
                        sig = name
                    symbols.append(name)
                    signatures.append(sig)
        return symbols, signatures

    if is_ts_js_path(norm):
        try:
            surf = extract_ts_surface(norm, source_text)
        except Exception:
            return [], []
        top_exported = [s for s in surf.symbols if "." not in s.name and getattr(s, "exported", False)]
        chosen = top_exported if top_exported else [s for s in surf.symbols if "." not in s.name]
        for sym in chosen:
            if len(symbols) >= max_symbols:
                break
            if not sym.name or sym.name in seen:
                continue
            seen.add(sym.name)
            symbols.append(sym.name)
            sig = str(getattr(sym, "signature", "") or sym.name).strip()
            signatures.append(sig[:120])
        return symbols, signatures

    return [], []


@dataclass(frozen=True)
class RCUPinnedGeneration:
    generation: int
    rcu_gen_dir: Path
    published_at: float
    publisher_agent_id: str
    trigger: str
    files: Mapping[str, RCUFileEntry]
    base_sha: str = ""

    def file_path(self, rel_posix: str) -> Path | None:
        entry = self.files.get(rel_posix)
        if entry is None or entry.deleted:
            return None
        candidate = self.rcu_gen_dir / rel_posix
        if not candidate.is_file():
            return None
        return candidate

    def new_files_index(
        self,
        worktree: Path | str | None = None,
        *,
        exclude_agent_id: str = "",
        owned_paths: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        """Return read-only index of peer-created files absent from ``base_sha`` / ``worktree``.

        Each entry contains ``path``, ``agent_id``, ``generation``, ``symbols`` (top-level
        AST-extracted symbol names), and ``signatures`` (compact top-level signatures).
        """
        root = Path(worktree).resolve() if worktree is not None else None
        owned = {_normalize_rel_path(p) for p in owned_paths if p}
        index: list[dict[str, Any]] = []
        for rel_posix, entry in sorted(self.files.items()):
            if entry.deleted:
                continue
            if exclude_agent_id and entry.agent_id == exclude_agent_id:
                continue
            if rel_posix in owned:
                continue
            is_new = bool(entry.is_new_file)
            if not is_new and root is not None:
                is_new = not (root / rel_posix).exists()
            if not is_new:
                continue
            fp = self.file_path(rel_posix)
            if fp is None:
                continue
            try:
                text = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            symbols, signatures = _extract_top_level_symbols_and_signatures(rel_posix, text)
            index.append({
                "path": rel_posix,
                "agent_id": entry.agent_id,
                "generation": entry.generation,
                "symbols": symbols,
                "signatures": signatures,
            })
        return index


RCUSnapshot = RCUPinnedGeneration


@dataclass(frozen=True)
class RCUPublishResult:
    published: bool
    generation: int
    published_paths: tuple[str, ...]
    trigger: str
    latency_ms: float


@dataclass(frozen=True)
class RCUOverlayPlan:
    generation: int
    overlaid_files: Mapping[str, Path]
    owned_paths: frozenset[str]
    seed_paths: frozenset[str]
    resolve_ms: float


_TRACKED_PATHS_CACHE_MAX = 64
_TRACKED_PATHS_CACHE: dict[str, tuple[tuple[int, int, str], frozenset[str]]] = {}


def _resolve_worktree_git_dir(root: Path) -> Path | None:
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if text.startswith("gitdir:"):
            raw = text[len("gitdir:") :].strip()
            gd = Path(raw)
            return gd if gd.is_absolute() else (root / gd).resolve()
    return None


def _read_head_sig(git_dir: Path) -> str | None:
    try:
        head_txt = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not head_txt.startswith("ref:"):
        return head_txt
    ref_rel = head_txt[len("ref:") :].strip()
    # Check both worktree git_dir and common git dir (for linked worktrees).
    candidates = [git_dir / ref_rel]
    commondir_file = git_dir / "commondir"
    if commondir_file.is_file():
        try:
            cd_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
            cd = Path(cd_raw)
            cd = cd if cd.is_absolute() else (git_dir / cd).resolve()
            candidates.append(cd / ref_rel)
        except OSError:
            pass
    for cand in candidates:
        if cand.is_file():
            try:
                return cand.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return None
    return None


def _worktree_tracked_paths_cached(root: Path) -> frozenset[str] | None:
    """Return all paths in HEAD or the git index for ``root``, cached by ``(index_stat, HEAD)``.

    Cache hits use zero subprocesses (~0.05 ms). If a path neither exists on disk nor
    appears in this set, ``git status -- <path>`` is guaranteed empty (not untracked,
    not modified, not unstaged/staged deleted).
    """
    git_dir = _resolve_worktree_git_dir(root)
    if git_dir is None:
        return None
    try:
        st = os.stat(git_dir / "index")
        idx_mtime, idx_size = int(st.st_mtime_ns), int(st.st_size)
    except OSError:
        return None
    head_sha = _read_head_sig(git_dir)
    if head_sha is None:
        return None
    sig = (idx_mtime, idx_size, head_sha)
    key = str(root)
    cached = _TRACKED_PATHS_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    tracked: set[str] = set()
    ls_idx = _run_git(root, "--no-optional-locks", "ls-files", "-z")
    if ls_idx.returncode != 0:
        return None
    for tok in ls_idx.stdout.split("\0"):
        norm = _normalize_rel_path(tok)
        if norm:
            tracked.add(norm)
    if head_sha:
        ls_head = _run_git(root, "--no-optional-locks", "ls-tree", "-r", "--name-only", "-z", head_sha)
        if ls_head.returncode != 0:
            return None
        for tok in ls_head.stdout.split("\0"):
            norm = _normalize_rel_path(tok)
            if norm:
                tracked.add(norm)
    frozen = frozenset(tracked)
    if len(_TRACKED_PATHS_CACHE) >= _TRACKED_PATHS_CACHE_MAX:
        _TRACKED_PATHS_CACHE.clear()
    _TRACKED_PATHS_CACHE[key] = (sig, frozen)
    return frozen


def caller_owned_paths(
    worktree: Path | str,
    *,
    extra_owned: Iterable[str] = (),
    base_sha: str | None = None,
    pathspecs: Iterable[str] | None = None,
) -> frozenset[str]:
    """Return paths owned by the caller in ``worktree`` (never overlaid).

    Uses a single ``git --no-optional-locks status --porcelain=v1 -z --untracked-files=all``
    call (staged + unstaged vs HEAD + untracked non-ignored files), optional
    ``base_sha..HEAD`` diff, and ``extra_owned``. When ``pathspecs`` is given,
    restricts the git query to those specific paths for O(k) latency on large monorepos.
    Never mutates the worktree or git index.
    """
    root = Path(worktree).resolve()
    owned: set[str] = set()
    scoped_specs: list[str] | None = None
    if pathspecs is not None:
        seen_sp: set[str] = set()
        scoped_specs = []
        for raw_sp in pathspecs:
            norm_sp = _normalize_rel_path(str(raw_sp))
            if norm_sp and _safe_path(norm_sp) and norm_sp not in seen_sp:
                seen_sp.add(norm_sp)
                scoped_specs.append(norm_sp)
        if scoped_specs and not base_sha and all(not (root / sp).exists() for sp in scoped_specs):
            tracked = _worktree_tracked_paths_cached(root)
            if tracked is not None and not any(sp in tracked for sp in scoped_specs):
                scoped_specs = []
    if scoped_specs is None or scoped_specs:
        if scoped_specs is not None and len(scoped_specs) <= 64:
            proc = _run_git(
                root,
                "--no-optional-locks",
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
                "--",
                *scoped_specs,
            )
        else:
            proc = _run_git(root, "--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if proc.returncode == 0 and proc.stdout:
            tokens = proc.stdout.split("\0")
            idx = 0
            while idx < len(tokens):
                entry = tokens[idx]
                idx += 1
                if len(entry) < 4:
                    continue
                status = entry[:2]
                path_part = _normalize_rel_path(entry[3:])
                if path_part:
                    owned.add(path_part)
                # Renamed/copied entries in porcelain -z have a second NUL-delimited path.
                if status[0] in ("R", "C") or status[1] in ("R", "C"):
                    if idx < len(tokens):
                        orig = _normalize_rel_path(tokens[idx])
                        idx += 1
                        if orig:
                            owned.add(orig)
        if base_sha:
            head_proc = _run_git(root, "rev-parse", "HEAD")
            if head_proc.returncode == 0 and head_proc.stdout.strip() != base_sha:
                if scoped_specs is not None and len(scoped_specs) <= 64:
                    diff_paths = _git_lines(root, "diff", "--name-only", f"{base_sha}..HEAD", "--", *scoped_specs)
                else:
                    diff_paths = _git_lines(root, "diff", "--name-only", f"{base_sha}..HEAD")
                for p in diff_paths:
                    if p:
                        owned.add(p)
    for p in extra_owned:
        norm = _normalize_rel_path(p)
        if norm:
            owned.add(norm)
    return frozenset(owned)


def collect_worktree_modified_paths(
    worktree: Path | str,
    *,
    trigger: Literal["test_green", "commit_verified"],
    base_sha: str | None = None,
    extra_paths: Iterable[str] = (),
) -> list[str]:
    """Collect modified/added worktree-relative paths eligible for RCU publish."""
    root = Path(worktree).resolve()
    found: set[str] = set()
    if trigger == "test_green":
        found.update(_git_lines(root, "diff", "--name-only", "HEAD"))
        found.update(_git_lines(root, "ls-files", "--others", "--exclude-standard"))
        if base_sha:
            found.update(_git_lines(root, "diff", "--name-only", f"{base_sha}..HEAD"))
    elif trigger == "commit_verified":
        found.update(_normalize_rel_path(p) for p in list_head_commit_paths(root) if p)
        if base_sha:
            found.update(_git_lines(root, "diff", "--name-only", f"{base_sha}..HEAD"))
    for p in extra_paths:
        norm = _normalize_rel_path(p)
        if norm:
            found.add(norm)
    return sorted(p for p in found if _is_publishable_rel_path(p))


def _atomic_write_json(path: Path, payload: Mapping[str, Any], *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(4)}.tmp"
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(raw)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


class RCUOverlayStore:
    """Lock-free reader, atomically-published generation store under ``<git-common-dir>/swarm-coordinator/rcu``."""

    def __init__(self, rcu_dir: Path | str) -> None:
        self.rcu_dir = Path(rcu_dir).resolve()
        self._latest_cache: tuple[tuple[int, int, int], Path, RCUPinnedGeneration] | None = None

    @classmethod
    def for_worktree(cls, worktree: Path | str) -> RCUOverlayStore | None:
        ctx = resolve_repo_context(worktree)
        if ctx is None:
            return None
        return cls(ctx.common_dir / "swarm-coordinator" / "rcu")

    @property
    def latest_path(self) -> Path:
        return self.rcu_dir / "latest.json"

    @property
    def _lock_path(self) -> Path:
        return self.rcu_dir / ".publish.lock"

    @property
    def _blobs_dir(self) -> Path:
        return self.rcu_dir / ".blobs"

    def _store_blob(self, digest: str, raw: bytes) -> None:
        if not digest:
            return
        blob_path = self._blobs_dir / digest
        if blob_path.is_file():
            return
        self._blobs_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self._blobs_dir / f".{digest}.{secrets.token_hex(4)}.tmp"
        try:
            tmp_path.write_bytes(raw)
            os.chmod(tmp_path, 0o444)
            os.replace(tmp_path, blob_path)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _load_blob(self, digest: str) -> bytes | None:
        if not digest:
            return None
        blob_path = self._blobs_dir / digest
        if not blob_path.is_file():
            return None
        try:
            return blob_path.read_bytes()
        except OSError:
            return None

    @staticmethod
    def _prev_contributors(prev_entry: Mapping[str, Any] | None) -> list[tuple[str, str]]:
        if not isinstance(prev_entry, Mapping) or bool(prev_entry.get("deleted", False)):
            return []
        raw_c = prev_entry.get("contributors")
        if isinstance(raw_c, list) and raw_c:
            out: list[tuple[str, str]] = []
            for item in raw_c:
                if isinstance(item, (list, tuple)) and len(item) == 2 and item[0] and item[1]:
                    out.append((str(item[0]), str(item[1])))
            if out:
                return out
        aid = str(prev_entry.get("agent_id") or "")
        sha = str(prev_entry.get("sha256") or "")
        if aid and sha:
            return [(aid, sha)]
        return []

    def gen_dir(self, generation: int) -> Path:
        return self.rcu_dir / str(int(generation))

    def pin_generation(self, generation: int | None = None) -> RCUPinnedGeneration | None:
        """Pin the specified RCU generation (or latest when ``generation`` is None; 100% lock-free)."""
        latest_sig: tuple[int, int, int] | None = None
        if generation is None:
            try:
                st = os.stat(self.latest_path)
            except OSError:
                return None
            latest_sig = (st.st_ino, st.st_mtime_ns, st.st_size)
            cached = self._latest_cache
            if cached is not None and cached[0] == latest_sig and os.path.isfile(cached[1]):
                return cached[2]
            latest = _read_json_safe(self.latest_path)
            if latest is None:
                return None
            try:
                generation = int(latest.get("generation") or 0)
            except (TypeError, ValueError):
                return None
        else:
            try:
                generation = int(generation)
            except (TypeError, ValueError):
                return None
        if generation <= 0:
            return None
        gdir = self.gen_dir(generation)
        manifest_path = gdir / _RCU_GEN_MANIFEST_NAME
        manifest = _read_json_safe(manifest_path)
        if manifest is None:
            return None
        raw_files = manifest.get("files")
        if not isinstance(raw_files, dict):
            return None
        files: dict[str, RCUFileEntry] = {}
        for rel_posix, meta in raw_files.items():
            if not isinstance(rel_posix, str) or not isinstance(meta, dict):
                continue
            raw_contribs = meta.get("contributors")
            if isinstance(raw_contribs, list) and raw_contribs:
                contribs = tuple(
                    str(c[0]) for c in raw_contribs if isinstance(c, (list, tuple)) and len(c) >= 1 and c[0]
                )
            else:
                aid = str(meta.get("agent_id") or "")
                contribs = (aid,) if aid else ()
            raw_dropped = meta.get("dropped_peers")
            dropped = (
                tuple(str(p) for p in raw_dropped if p)
                if isinstance(raw_dropped, list)
                else ()
            )
            files[rel_posix] = RCUFileEntry(
                path=rel_posix,
                agent_id=str(meta.get("agent_id") or ""),
                sha256=str(meta.get("sha256") or ""),
                size=int(meta.get("size") or 0),
                deleted=bool(meta.get("deleted", False)),
                trigger=str(meta.get("trigger") or ""),
                generation=int(meta.get("generation") or generation),
                contributors=contribs,
                is_new_file=bool(meta.get("is_new_file", False)),
                merged_peers=bool(meta.get("merged_peers", False)),
                merge_conflict=bool(meta.get("merge_conflict", False)),
                dropped_peers=dropped,
            )
        pinned = RCUPinnedGeneration(
            generation=generation,
            rcu_gen_dir=gdir,
            published_at=float(manifest.get("published_at") or 0.0),
            publisher_agent_id=str(manifest.get("publisher_agent_id") or ""),
            trigger=str(manifest.get("trigger") or ""),
            files=files,
            base_sha=str(manifest.get("base_sha") or ""),
        )
        if latest_sig is not None:
            self._latest_cache = (latest_sig, manifest_path, pinned)
        return pinned

    def publish(
        self,
        worktree: Path | str,
        *,
        agent_id: str,
        trigger: Literal["test_green", "commit_verified"] = "test_green",
        paths: Sequence[str] | None = None,
        base_sha: str | None = None,
    ) -> RCUPublishResult:
        """Atomically publish verified peer files to ``rcu/<gen>/<path>``.

        Runs completely outside ``DecisionBoardSlot.lock``, using a dedicated
        ``.publish.lock`` file only for generation sequencing.
        """
        t0 = time.monotonic()
        if trigger not in _VALID_TRIGGERS:
            raise ValueError(f"unsupported RCU publish trigger: {trigger!r}")
        root = Path(worktree).resolve()
        rel_paths = (
            sorted({p for raw in paths if _is_publishable_rel_path(p := _normalize_rel_path(raw))})
            if paths is not None
            else collect_worktree_modified_paths(root, trigger=trigger, base_sha=base_sha)
        )
        if not rel_paths:
            pinned = self.pin_generation()
            return RCUPublishResult(
                published=False,
                generation=pinned.generation if pinned else 0,
                published_paths=(),
                trigger=trigger,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
            )

        # Read file payloads & hashes outside the publish lock.
        # For `commit_verified`, read committed HEAD blobs so unstaged working-tree edits are never published.
        payloads: dict[str, tuple[bytes | None, str, int]] = {}
        for rel_posix in rel_paths:
            if trigger == "commit_verified":
                try:
                    proc = subprocess.run(
                        ["git", "show", f"HEAD:{rel_posix}"],
                        cwd=str(root),
                        capture_output=True,
                        timeout=3.0,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    proc = None
                if proc is not None and proc.returncode == 0:
                    raw = proc.stdout
                    digest = hashlib.sha256(raw).hexdigest()
                    payloads[rel_posix] = (raw, digest, len(raw))
                elif proc is not None:
                    payloads[rel_posix] = (None, "", 0)
                continue
            src = root / rel_posix
            if src.is_symlink():
                try:
                    resolved = src.resolve(strict=True)
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
            if src.is_file():
                try:
                    raw = src.read_bytes()
                except OSError:
                    continue
                digest = hashlib.sha256(raw).hexdigest()
                payloads[rel_posix] = (raw, digest, len(raw))
            elif not src.exists():
                payloads[rel_posix] = (None, "", 0)

        if not payloads:
            pinned = self.pin_generation()
            return RCUPublishResult(
                published=False,
                generation=pinned.generation if pinned else 0,
                published_paths=(),
                trigger=trigger,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
            )

        self.rcu_dir.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                prev_latest = _read_json_safe(self.latest_path)
                prev_gen = int(prev_latest.get("generation") or 0) if prev_latest else 0
                prev_gdir = self.gen_dir(prev_gen) if prev_gen > 0 else None
                prev_manifest = (
                    _read_json_safe(prev_gdir / _RCU_GEN_MANIFEST_NAME) if prev_gdir is not None else None
                )
                prev_files: dict[str, dict[str, Any]] = (
                    dict(prev_manifest.get("files") or {}) if isinstance(prev_manifest, dict) else {}
                )

                eff_base_sha = (
                    (base_sha or "").strip()
                    or (str(prev_manifest.get("base_sha") or "").strip() if isinstance(prev_manifest, dict) else "")
                    or _resolve_episode_base_sha(root, trigger=trigger)
                )

                # Deduplicate identical re-publishes (e.g. test-green followed by commit of same bytes).
                changed = False
                for rel_posix, (raw, digest, _size) in payloads.items():
                    prev_entry = prev_files.get(rel_posix)
                    deleted = raw is None
                    prev_contribs = self._prev_contributors(prev_entry)
                    prev_by_agent = dict(prev_contribs)
                    if deleted:
                        if not isinstance(prev_entry, dict) or (
                            not bool(prev_entry.get("deleted", False))
                            and (
                                agent_id in prev_by_agent
                                or _base_file_exists(
                                    root, rel_posix, base_sha=eff_base_sha, trigger=trigger
                                )
                            )
                        ):
                            changed = True
                            break
                    else:
                        if (
                            not isinstance(prev_entry, dict)
                            or bool(prev_entry.get("deleted", False))
                            or prev_by_agent.get(agent_id) != digest
                        ):
                            changed = True
                            break
                if not changed:
                    return RCUPublishResult(
                        published=False,
                        generation=prev_gen,
                        published_paths=(),
                        trigger=trigger,
                        latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    )

                max_existing = 0
                try:
                    for entry in self.rcu_dir.iterdir():
                        if entry.is_dir() and entry.name.isdigit():
                            max_existing = max(max_existing, int(entry.name))
                except OSError:
                    pass
                next_gen = max(prev_gen, max_existing) + 1
                target_dir = self.gen_dir(next_gen)
                staging_dir = self.rcu_dir / f".tmp-{next_gen}-{secrets.token_hex(4)}"
                staging_dir.mkdir(parents=True, exist_ok=False)
                try:
                    merged_files: dict[str, dict[str, Any]] = {}
                    # Carry forward unchanged files from previous generation via O(1) hardlinks.
                    for rel_posix, meta in prev_files.items():
                        if rel_posix in payloads or not isinstance(meta, dict):
                            continue
                        merged_files[rel_posix] = dict(meta)
                        if not meta.get("deleted", False) and prev_gdir is not None:
                            prev_file = prev_gdir / rel_posix
                            if prev_file.is_file():
                                dst = staging_dir / rel_posix
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                try:
                                    os.link(prev_file, dst)
                                except OSError:
                                    shutil.copy2(prev_file, dst)
                                    os.chmod(dst, 0o444)

                    # Write newly published files read-only into staging_dir, 3-way merging
                    # multi-peer contributions to the same path against base_sha.
                    for rel_posix, (raw, digest, size) in payloads.items():
                        prev_entry = prev_files.get(rel_posix)
                        prev_contribs = self._prev_contributors(prev_entry)
                        deleted = raw is None

                        if (
                            not deleted
                            and isinstance(prev_entry, dict)
                            and not bool(prev_entry.get("deleted", False))
                            and dict(prev_contribs).get(agent_id) == digest
                        ):
                            merged_files[rel_posix] = dict(prev_entry)
                            if prev_gdir is not None:
                                prev_file = prev_gdir / rel_posix
                                if prev_file.is_file():
                                    dst = staging_dir / rel_posix
                                    dst.parent.mkdir(parents=True, exist_ok=True)
                                    try:
                                        os.link(prev_file, dst)
                                    except OSError:
                                        shutil.copy2(prev_file, dst)
                                        os.chmod(dst, 0o444)
                            continue

                        if deleted:
                            base_existed = _base_file_exists(
                                root, rel_posix, base_sha=eff_base_sha, trigger=trigger
                            )
                            if base_existed:
                                # Deleting a base-tracked file withdraws the overlay for all peers.
                                new_contribs = []
                            else:
                                # Deleting a newly-added file only removes this peer's own addition.
                                new_contribs = [(aid, sha) for aid, sha in prev_contribs if aid != agent_id]
                        else:
                            # Preserve first-publisher order so the incumbent owner wins on an
                            # unresolvable 3-way conflict (matching first-committed-wins merge-train
                            # semantics and preventing a late conflicting peer from clobbering
                            # already-verified RCU overlays and invalidating downstream callers).
                            replaced_existing = False
                            new_contribs = []
                            for aid, sha in prev_contribs:
                                if aid == agent_id:
                                    new_contribs.append((agent_id, digest))
                                    replaced_existing = True
                                else:
                                    new_contribs.append((aid, sha))
                            if not replaced_existing:
                                new_contribs.append((agent_id, digest))

                        if not new_contribs:
                            merged_files[rel_posix] = {
                                "agent_id": agent_id,
                                "sha256": "",
                                "size": 0,
                                "deleted": True,
                                "trigger": trigger,
                                "generation": next_gen,
                                "contributors": [],
                            }
                            continue

                        if len(new_contribs) == 1:
                            only_aid, only_sha = new_contribs[0]
                            if only_aid == agent_id and raw is not None:
                                final_bytes = raw
                            else:
                                loaded = self._load_blob(only_sha)
                                if loaded is None and prev_gdir is not None and (prev_gdir / rel_posix).is_file():
                                    try:
                                        loaded = (prev_gdir / rel_posix).read_bytes()
                                    except OSError:
                                        loaded = None
                                final_bytes = loaded if loaded is not None else (raw or b"")
                            final_digest = hashlib.sha256(final_bytes).hexdigest()
                            is_new_file = not _base_file_exists(
                                root, rel_posix, base_sha=eff_base_sha, trigger=trigger
                            )
                            dst = staging_dir / rel_posix
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            dst.write_bytes(final_bytes)
                            os.chmod(dst, 0o444)
                            merged_files[rel_posix] = {
                                "agent_id": only_aid,
                                "sha256": final_digest,
                                "size": len(final_bytes),
                                "deleted": False,
                                "trigger": trigger,
                                "generation": next_gen,
                                "contributors": [[only_aid, final_digest]],
                                "is_new_file": is_new_file,
                            }
                            continue

                        # Multiple peers contributed to rel_posix: persist peer blobs and 3-way merge.
                        if raw is not None:
                            self._store_blob(digest, raw)
                        if (
                            len(prev_contribs) == 1
                            and prev_gdir is not None
                            and (prev_gdir / rel_posix).is_file()
                        ):
                            prev_only_sha = prev_contribs[0][1]
                            if self._load_blob(prev_only_sha) is None:
                                try:
                                    self._store_blob(prev_only_sha, (prev_gdir / rel_posix).read_bytes())
                                except OSError:
                                    pass

                        peer_entries: list[tuple[str, bytes]] = []
                        dropped_peers: list[str] = []
                        for c_aid, c_sha in new_contribs:
                            if c_aid == agent_id and raw is not None:
                                peer_entries.append((c_aid, raw))
                            else:
                                blob = self._load_blob(c_sha)
                                if blob is not None:
                                    peer_entries.append((c_aid, blob))
                                else:
                                    dropped_peers.append(c_aid)
                        merge_conflict = False
                        owner_agent_id = new_contribs[-1][0]
                        base_blob_sha = (
                            str(prev_entry.get("base_sha256") or "") if isinstance(prev_entry, dict) else ""
                        )
                        if not peer_entries:
                            final_bytes = raw or b""
                            all_merged_cleanly = False
                        elif len(peer_entries) == 1:
                            final_bytes = peer_entries[0][1]
                            owner_agent_id = peer_entries[0][0]
                            all_merged_cleanly = False
                        else:
                            base_bytes = _read_base_file_bytes(
                                root,
                                rel_posix,
                                base_sha=eff_base_sha,
                                trigger=trigger,
                            )
                            if not base_bytes and base_blob_sha:
                                cached_base = self._load_blob(base_blob_sha)
                                if cached_base is not None:
                                    base_bytes = cached_base
                            base_blob_sha = hashlib.sha256(base_bytes).hexdigest()
                            self._store_blob(base_blob_sha, base_bytes)
                            active_peers = [peer_entries[0][0]]
                            cur_bytes = peer_entries[0][1]
                            all_merged_cleanly = not dropped_peers
                            for nxt_aid, nxt_bytes in peer_entries[1:]:
                                merged_bytes, merged_ok = merge_three_way_file_bytes(
                                    cur_bytes,
                                    base_bytes,
                                    nxt_bytes,
                                    rel_posix=rel_posix,
                                )
                                if merged_ok:
                                    cur_bytes = merged_bytes
                                    active_peers.append(nxt_aid)
                                else:
                                    merge_conflict = True
                                    all_merged_cleanly = False
                                    dropped_peers.append(nxt_aid)
                            final_bytes = cur_bytes
                            owner_agent_id = active_peers[-1]

                        final_digest = hashlib.sha256(final_bytes).hexdigest()
                        is_new_file = (
                            bool(prev_entry.get("is_new_file"))
                            if (isinstance(prev_entry, dict) and "is_new_file" in prev_entry and base_blob_sha and not _base_file_exists(root, rel_posix, base_sha=eff_base_sha, trigger=trigger))
                            else not _base_file_exists(
                                root, rel_posix, base_sha=eff_base_sha, trigger=trigger
                            )
                        )
                        dst = staging_dir / rel_posix
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(final_bytes)
                        os.chmod(dst, 0o444)
                        entry_meta: dict[str, Any] = {
                            "agent_id": owner_agent_id,
                            "sha256": final_digest,
                            "size": len(final_bytes),
                            "deleted": False,
                            "trigger": trigger,
                            "generation": next_gen,
                            "contributors": [[aid, bsha] for aid, bsha in new_contribs],
                            "merged_peers": all_merged_cleanly,
                            "merge_conflict": merge_conflict,
                            "is_new_file": is_new_file,
                        }
                        if base_blob_sha:
                            entry_meta["base_sha256"] = base_blob_sha
                        if dropped_peers:
                            entry_meta["dropped_peers"] = dropped_peers
                        merged_files[rel_posix] = entry_meta

                    published_at = time.time()
                    manifest_payload = {
                        "generation": next_gen,
                        "published_at": published_at,
                        "publisher_agent_id": agent_id,
                        "trigger": trigger,
                        "base_sha": eff_base_sha,
                        "files": merged_files,
                    }
                    manifest_file = staging_dir / _RCU_GEN_MANIFEST_NAME
                    manifest_file.write_text(
                        json.dumps(manifest_payload, sort_keys=True, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    os.chmod(manifest_file, 0o444)

                    os.rename(staging_dir, target_dir)
                    _atomic_write_json(
                        self.latest_path,
                        {
                            "generation": next_gen,
                            "published_at": published_at,
                            "publisher_agent_id": agent_id,
                            "trigger": trigger,
                        },
                    )
                except Exception:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    raise

                return RCUPublishResult(
                    published=True,
                    generation=next_gen,
                    published_paths=tuple(sorted(payloads.keys())),
                    trigger=trigger,
                    latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
                )
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def _resolve_base_bytes_for_retract(
        self,
        rel_posix: str,
        prev_entry: Mapping[str, Any],
        *,
        eff_base_sha: str,
        trigger: str,
        worktree: Path | str | None,
    ) -> tuple[bytes | None, str]:
        base_blob_sha = str(prev_entry.get("base_sha256") or "").strip()
        if base_blob_sha:
            loaded = self._load_blob(base_blob_sha)
            if loaded is not None:
                return loaded, base_blob_sha
        if bool(prev_entry.get("is_new_file", False)):
            empty_sha = hashlib.sha256(b"").hexdigest()
            self._store_blob(empty_sha, b"")
            return b"", empty_sha
        if worktree is not None:
            raw = _read_base_file_bytes(
                Path(worktree).resolve(),
                rel_posix,
                base_sha=eff_base_sha,
                trigger=trigger,
            )
            digest = hashlib.sha256(raw).hexdigest()
            self._store_blob(digest, raw)
            return raw, digest
        if eff_base_sha and self.rcu_dir.parent.name == "swarm-coordinator":
            common_dir = self.rcu_dir.parent.parent
            try:
                proc = subprocess.run(
                    ["git", f"--git-dir={common_dir}", "show", f"{eff_base_sha}:{rel_posix}"],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                proc = None
            if proc is not None and proc.returncode == 0:
                digest = hashlib.sha256(proc.stdout).hexdigest()
                self._store_blob(digest, proc.stdout)
                return proc.stdout, digest
            if proc is not None:
                try:
                    chk = subprocess.run(
                        ["git", f"--git-dir={common_dir}", "cat-file", "-e", f"{eff_base_sha}^{{commit}}"],
                        capture_output=True,
                        timeout=3.0,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    chk = None
                if chk is not None and chk.returncode == 0:
                    empty_sha = hashlib.sha256(b"").hexdigest()
                    self._store_blob(empty_sha, b"")
                    return b"", empty_sha
        return None, ""

    def retract(
        self,
        *,
        agent_id: str,
        paths: Sequence[str],
        trigger: Literal["test_green", "commit_verified"] = "test_green",
        worktree: Path | str | None = None,
    ) -> RCUPublishResult:
        """Atomically remove ``agent_id``'s contribution from RCU overlay paths under ``.publish.lock``.

        Sole-contributor rows are removed from the overlay; multi-contributor rows
        are recomputed/re-merged from the remaining contributors' stored blobs so
        reverting one worker removes its bytes while preserving other active peers'
        edits. Concurrent peer deletions are never overwritten.
        """
        t0 = time.monotonic()
        if trigger not in _VALID_TRIGGERS:
            raise ValueError(f"unsupported RCU publish trigger: {trigger!r}")
        rel_paths = sorted({p for raw in paths if _is_publishable_rel_path(p := _normalize_rel_path(raw))})
        if not rel_paths:
            pinned = self.pin_generation()
            return RCUPublishResult(
                published=False,
                generation=pinned.generation if pinned else 0,
                published_paths=(),
                trigger=trigger,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
            )
        self.rcu_dir.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                prev_latest = _read_json_safe(self.latest_path)
                prev_gen = int(prev_latest.get("generation") or 0) if prev_latest else 0
                prev_gdir = self.gen_dir(prev_gen) if prev_gen > 0 else None
                prev_manifest = (
                    _read_json_safe(prev_gdir / _RCU_GEN_MANIFEST_NAME) if prev_gdir is not None else None
                )
                prev_files: dict[str, dict[str, Any]] = (
                    dict(prev_manifest.get("files") or {}) if isinstance(prev_manifest, dict) else {}
                )
                eff_base_sha = (
                    str(prev_manifest.get("base_sha") or "").strip() if isinstance(prev_manifest, dict) else ""
                )
                retracted_removed: set[str] = set()
                recomputed: dict[str, tuple[bytes, dict[str, Any]]] = {}
                retracted_paths: list[str] = []
                for rel_posix in rel_paths:
                    prev_entry = prev_files.get(rel_posix)
                    if not isinstance(prev_entry, dict) or bool(prev_entry.get("deleted", False)):
                        continue
                    prev_contribs = self._prev_contributors(prev_entry)
                    if not any(aid == agent_id for aid, _ in prev_contribs):
                        continue
                    remaining = [(aid, sha) for aid, sha in prev_contribs if aid != agent_id]
                    if not remaining:
                        retracted_removed.add(rel_posix)
                        retracted_paths.append(rel_posix)
                        continue
                    is_new_file = bool(prev_entry.get("is_new_file", False))
                    if len(remaining) == 1:
                        only_aid, only_sha = remaining[0]
                        only_blob = self._load_blob(only_sha)
                        if only_blob is None:
                            continue
                        final_digest = hashlib.sha256(only_blob).hexdigest()
                        recomputed[rel_posix] = (
                            only_blob,
                            {
                                "agent_id": only_aid,
                                "sha256": final_digest,
                                "size": len(only_blob),
                                "deleted": False,
                                "trigger": trigger,
                                "contributors": [[only_aid, final_digest]],
                                "is_new_file": is_new_file,
                            },
                        )
                        retracted_paths.append(rel_posix)
                        continue

                    peer_entries: list[tuple[str, bytes]] = []
                    dropped_peers: list[str] = []
                    for c_aid, c_sha in remaining:
                        blob = self._load_blob(c_sha)
                        if blob is not None:
                            peer_entries.append((c_aid, blob))
                        else:
                            dropped_peers.append(c_aid)
                    if not peer_entries:
                        continue
                    merge_conflict = False
                    owner_agent_id = remaining[-1][0]
                    base_blob_sha = ""
                    if len(peer_entries) == 1:
                        final_bytes = peer_entries[0][1]
                        owner_agent_id = peer_entries[0][0]
                        all_merged_cleanly = False
                        base_blob_sha = str(prev_entry.get("base_sha256") or "")
                    else:
                        base_bytes, base_blob_sha = self._resolve_base_bytes_for_retract(
                            rel_posix,
                            prev_entry,
                            eff_base_sha=eff_base_sha,
                            trigger=trigger,
                            worktree=worktree,
                        )
                        if base_bytes is None:
                            continue
                        active_peers = [peer_entries[0][0]]
                        cur_bytes = peer_entries[0][1]
                        all_merged_cleanly = not dropped_peers
                        for nxt_aid, nxt_bytes in peer_entries[1:]:
                            merged_bytes, merged_ok = merge_three_way_file_bytes(
                                cur_bytes,
                                base_bytes,
                                nxt_bytes,
                                rel_posix=rel_posix,
                            )
                            if merged_ok:
                                cur_bytes = merged_bytes
                                active_peers.append(nxt_aid)
                            else:
                                merge_conflict = True
                                all_merged_cleanly = False
                                dropped_peers.append(nxt_aid)
                        final_bytes = cur_bytes
                        owner_agent_id = active_peers[-1]

                    final_digest = hashlib.sha256(final_bytes).hexdigest()
                    entry_meta: dict[str, Any] = {
                        "agent_id": owner_agent_id,
                        "sha256": final_digest,
                        "size": len(final_bytes),
                        "deleted": False,
                        "trigger": trigger,
                        "contributors": [[aid, bsha] for aid, bsha in remaining],
                        "merged_peers": all_merged_cleanly,
                        "merge_conflict": merge_conflict,
                        "is_new_file": is_new_file,
                    }
                    if base_blob_sha:
                        entry_meta["base_sha256"] = base_blob_sha
                    if dropped_peers:
                        entry_meta["dropped_peers"] = dropped_peers
                    recomputed[rel_posix] = (final_bytes, entry_meta)
                    retracted_paths.append(rel_posix)

                if not retracted_paths:
                    return RCUPublishResult(
                        published=False,
                        generation=prev_gen,
                        published_paths=(),
                        trigger=trigger,
                        latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    )
                max_existing = 0
                try:
                    for entry in self.rcu_dir.iterdir():
                        if entry.is_dir() and entry.name.isdigit():
                            max_existing = max(max_existing, int(entry.name))
                except OSError:
                    pass
                next_gen = max(prev_gen, max_existing) + 1
                target_dir = self.gen_dir(next_gen)
                staging_dir = self.rcu_dir / f".staging-{next_gen}-{os.getpid()}-{int(time.time() * 1e6)}"
                staging_dir.mkdir(parents=True, exist_ok=True)
                try:
                    merged_files: dict[str, dict[str, Any]] = {}
                    for rel_posix, prev_meta in prev_files.items():
                        if rel_posix in retracted_removed:
                            continue
                        if rel_posix in recomputed:
                            final_bytes, new_meta = recomputed[rel_posix]
                            new_meta = {**new_meta, "generation": next_gen}
                            dst = staging_dir / rel_posix
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            dst.write_bytes(final_bytes)
                            os.chmod(dst, 0o444)
                            merged_files[rel_posix] = new_meta
                            continue
                        merged_files[rel_posix] = prev_meta
                        if prev_gdir is not None and not bool(prev_meta.get("deleted", False)):
                            prev_file = prev_gdir / rel_posix
                            if prev_file.is_file():
                                dst = staging_dir / rel_posix
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                try:
                                    os.link(prev_file, dst)
                                except OSError:
                                    shutil.copy2(prev_file, dst)
                                    os.chmod(dst, 0o444)
                    published_at = time.time()
                    manifest_payload = {
                        "generation": next_gen,
                        "published_at": published_at,
                        "publisher_agent_id": agent_id,
                        "trigger": trigger,
                        "base_sha": eff_base_sha,
                        "files": merged_files,
                    }
                    manifest_file = staging_dir / _RCU_GEN_MANIFEST_NAME
                    manifest_file.write_text(
                        json.dumps(manifest_payload, sort_keys=True, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    os.chmod(manifest_file, 0o444)
                    os.rename(staging_dir, target_dir)
                    _atomic_write_json(
                        self.latest_path,
                        {
                            "generation": next_gen,
                            "published_at": published_at,
                            "publisher_agent_id": agent_id,
                            "trigger": trigger,
                        },
                    )
                except Exception:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    raise
                return RCUPublishResult(
                    published=True,
                    generation=next_gen,
                    published_paths=tuple(retracted_paths),
                    trigger=trigger,
                    latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
                )
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def remote_generation(self) -> int:
        """Return the last synced remote wire generation recorded in ``latest.json`` (0 if none)."""
        latest = _read_json_safe(self.latest_path)
        if not isinstance(latest, dict):
            return 0
        try:
            return max(0, int(latest.get("remote_generation") or 0))
        except (TypeError, ValueError):
            return 0

    def remote_store_epoch(self) -> str:
        """Return the last synced remote store epoch recorded in ``latest.json`` (empty string if none)."""
        latest = _read_json_safe(self.latest_path)
        if not isinstance(latest, dict):
            return ""
        return str(latest.get("remote_store_epoch") or "").strip()

    def apply_wire_delta(self, delta: Mapping[str, Any]) -> RCUPublishResult:
        """Atomically materialize a wire-pushed/pulled RCU delta into this local store.

        Decouples local read-through / test overlays from any shared ``<git-common-dir>``:
        a worker can keep a private local cache ``RCUOverlayStore(cache_dir)`` and sync
        incremental generations from a remote ``cloud_board_server`` or Cloudflare Durable
        Object (``swarm.keeno.dev``).
        """
        t0 = time.monotonic()
        if not isinstance(delta, Mapping):
            raise ValueError("delta payload must be a JSON object")
        try:
            remote_gen = int(delta.get("generation") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("delta generation must be an integer") from exc
        trigger = str(delta.get("trigger") or "test_green").strip() or "test_green"
        if trigger not in _VALID_TRIGGERS:
            trigger = "test_green"
        raw_files = delta.get("files")
        if raw_files is None:
            raw_files = []
        if not isinstance(raw_files, list):
            raise ValueError("delta files must be a list")
        raw_removed = delta.get("removed_paths")
        if raw_removed is None:
            raw_removed = []
        if not isinstance(raw_removed, list):
            raise ValueError("delta removed_paths must be a list")
        changed_flag = bool(delta.get("changed", True))
        full_sync = bool(delta.get("full_sync", False))
        filtered = bool(delta.get("filtered", False))
        remote_epoch = str(delta.get("store_epoch") or "").strip()

        if (remote_gen <= 0 and not full_sync) or (not changed_flag and not raw_files and not raw_removed):
            pinned = self.pin_generation()
            return RCUPublishResult(
                published=False,
                generation=pinned.generation if pinned else 0,
                published_paths=(),
                trigger=trigger,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
            )

        # Decode and verify all payloads outside the publish lock.
        decoded_updates: dict[str, tuple[bytes | None, dict[str, Any]]] = {}
        total_bytes = 0
        for item in raw_files:
            if not isinstance(item, Mapping):
                raise ValueError("each delta file entry must be an object")
            rel_posix = _normalize_rel_path(str(item.get("path") or ""))
            if not _is_publishable_rel_path(rel_posix):
                raise ValueError(f"unsafe or unpublishable RCU delta path: {rel_posix!r}")
            deleted = bool(item.get("deleted", False))
            if deleted:
                raw_bytes: bytes | None = None
                digest = ""
                size = 0
            else:
                b64 = item.get("content_b64")
                if not isinstance(b64, str):
                    raise ValueError(f"missing content_b64 for non-deleted RCU delta path: {rel_posix!r}")
                try:
                    raw_bytes = base64.b64decode(b64.encode("ascii"), validate=True)
                except Exception as exc:
                    raise ValueError(f"invalid base64 content for RCU delta path: {rel_posix!r}") from exc
                if len(raw_bytes) > RCU_WIRE_MAX_FILE_BYTES:
                    raise ValueError(f"RCU delta file exceeds max size ({RCU_WIRE_MAX_FILE_BYTES} bytes): {rel_posix!r}")
                total_bytes += len(raw_bytes)
                if total_bytes > RCU_WIRE_MAX_PULL_BYTES:
                    raise ValueError(f"RCU delta snapshot exceeds max pull size ({RCU_WIRE_MAX_PULL_BYTES} bytes)")
                digest = hashlib.sha256(raw_bytes).hexdigest()
                claimed_sha = str(item.get("sha256") or "").strip().lower()
                if claimed_sha and claimed_sha != digest:
                    raise ValueError(f"sha256 mismatch for RCU delta path {rel_posix!r}: {claimed_sha} != {digest}")
                size = len(raw_bytes)

            entry_agent = str(item.get("agent_id") or delta.get("publisher_agent_id") or "remote")
            entry_trigger = str(item.get("trigger") or trigger)
            if entry_trigger not in _VALID_TRIGGERS:
                entry_trigger = trigger
            raw_contribs = item.get("contributors")
            contribs: list[list[str]] = []
            if isinstance(raw_contribs, list):
                for c in raw_contribs:
                    if isinstance(c, (list, tuple)) and len(c) >= 2 and c[0] and c[1]:
                        contribs.append([str(c[0]), str(c[1])])
                    elif isinstance(c, str) and c and digest:
                        contribs.append([c, digest])
            if not contribs and not deleted and entry_agent and digest:
                contribs = [[entry_agent, digest]]
            raw_dropped = item.get("dropped_peers")
            dropped = [str(p) for p in raw_dropped if p] if isinstance(raw_dropped, list) else []
            meta: dict[str, Any] = {
                "agent_id": entry_agent,
                "sha256": digest,
                "size": size,
                "deleted": deleted,
                "trigger": entry_trigger,
                "generation": int(item.get("generation") or remote_gen),
                "contributors": contribs,
                "is_new_file": bool(item.get("is_new_file", False)),
                "merged_peers": bool(item.get("merged_peers", False)),
                "merge_conflict": bool(item.get("merge_conflict", False)),
            }
            if dropped:
                meta["dropped_peers"] = dropped
            if item.get("base_sha256"):
                meta["base_sha256"] = str(item["base_sha256"])
            decoded_updates[rel_posix] = (raw_bytes, meta)

        removed_set: set[str] = set()
        for raw_p in raw_removed:
            rel_posix = _normalize_rel_path(str(raw_p or ""))
            if not _is_publishable_rel_path(rel_posix):
                raise ValueError(f"unsafe removed_paths entry: {rel_posix!r}")
            removed_set.add(rel_posix)

        self.rcu_dir.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                prev_latest = _read_json_safe(self.latest_path)
                prev_gen = int(prev_latest.get("generation") or 0) if prev_latest else 0
                prev_remote_gen = int(prev_latest.get("remote_generation") or 0) if prev_latest else 0
                prev_remote_epoch = str(prev_latest.get("remote_store_epoch") or "").strip() if prev_latest else ""
                epoch_changed = bool(remote_epoch and prev_remote_epoch and remote_epoch != prev_remote_epoch)
                if remote_gen <= prev_remote_gen and not full_sync and not epoch_changed:
                    return RCUPublishResult(
                        published=False,
                        generation=prev_gen,
                        published_paths=(),
                        trigger=trigger,
                        latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    )
                prev_gdir = self.gen_dir(prev_gen) if prev_gen > 0 else None
                prev_manifest = (
                    _read_json_safe(prev_gdir / _RCU_GEN_MANIFEST_NAME) if prev_gdir is not None else None
                )
                prev_files: dict[str, dict[str, Any]] = (
                    dict(prev_manifest.get("files") or {}) if isinstance(prev_manifest, dict) else {}
                )
                eff_base_sha = str(delta.get("base_sha") or "").strip() or (
                    str(prev_manifest.get("base_sha") or "").strip() if isinstance(prev_manifest, dict) else ""
                )

                max_existing = 0
                try:
                    for entry in self.rcu_dir.iterdir():
                        if entry.is_dir() and entry.name.isdigit():
                            max_existing = max(max_existing, int(entry.name))
                except OSError:
                    pass
                next_gen = max(prev_gen, max_existing) + 1
                target_dir = self.gen_dir(next_gen)
                staging_dir = self.rcu_dir / f".tmp-{next_gen}-{secrets.token_hex(4)}"
                staging_dir.mkdir(parents=True, exist_ok=False)
                try:
                    merged_files: dict[str, dict[str, Any]] = {}
                    # Filtered pulls must never wipe cached files outside the requested path subset.
                    preserve_unmentioned = (not full_sync) or filtered
                    if preserve_unmentioned:
                        for rel_posix, prev_meta in prev_files.items():
                            if rel_posix in decoded_updates or rel_posix in removed_set or not isinstance(prev_meta, dict):
                                continue
                            merged_files[rel_posix] = dict(prev_meta)
                            if not prev_meta.get("deleted", False) and prev_gdir is not None:
                                prev_file = prev_gdir / rel_posix
                                if prev_file.is_file():
                                    dst = staging_dir / rel_posix
                                    dst.parent.mkdir(parents=True, exist_ok=True)
                                    try:
                                        os.link(prev_file, dst)
                                    except OSError:
                                        shutil.copy2(prev_file, dst)
                                        os.chmod(dst, 0o444)

                    for rel_posix, (raw_bytes, meta) in decoded_updates.items():
                        merged_files[rel_posix] = dict(meta)
                        if raw_bytes is not None:
                            self._store_blob(meta["sha256"], raw_bytes)
                            dst = staging_dir / rel_posix
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            dst.write_bytes(raw_bytes)
                            os.chmod(dst, 0o444)

                    published_at = float(delta.get("published_at") or time.time())
                    publisher_agent = str(delta.get("publisher_agent_id") or "remote")
                    # Filtered sync resets the whole-cache cursor to 0 so the next unfiltered sync
                    # reconciles the full board snapshot (including any files later retracted).
                    stored_remote_gen = 0 if filtered else remote_gen
                    stored_remote_epoch = prev_remote_epoch if filtered else (remote_epoch or prev_remote_epoch)
                    manifest_payload = {
                        "generation": next_gen,
                        "remote_generation": stored_remote_gen,
                        "remote_store_epoch": stored_remote_epoch,
                        "published_at": published_at,
                        "publisher_agent_id": publisher_agent,
                        "trigger": trigger,
                        "base_sha": eff_base_sha,
                        "files": merged_files,
                    }
                    manifest_file = staging_dir / _RCU_GEN_MANIFEST_NAME
                    manifest_file.write_text(
                        json.dumps(manifest_payload, sort_keys=True, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    os.chmod(manifest_file, 0o444)
                    os.rename(staging_dir, target_dir)
                    _atomic_write_json(
                        self.latest_path,
                        {
                            "generation": next_gen,
                            "remote_generation": stored_remote_gen,
                            "remote_store_epoch": stored_remote_epoch,
                            "published_at": published_at,
                            "publisher_agent_id": publisher_agent,
                            "trigger": trigger,
                            "base_sha": eff_base_sha,
                        },
                    )
                except Exception:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    raise
                touched = sorted(set(decoded_updates.keys()) | removed_set)
                return RCUPublishResult(
                    published=True,
                    generation=next_gen,
                    published_paths=tuple(touched),
                    trigger=trigger,
                    latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
                )
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


class _WorktreeTreeFiles:
    """Fast file-existence view combining live worktree disk layout with RCU paths."""

    def __init__(self, root: Path, extra_paths: Iterable[str]) -> None:
        self._root_str = str(root)
        self._extra = frozenset(p for p in extra_paths if _safe_path(p))
        self._exists_cache: dict[str, bool] = {}
        self._dir_cache: dict[str, tuple[str, ...]] = {}

    def __contains__(self, path: object) -> bool:
        if not isinstance(path, str):
            return False
        cached = self._exists_cache.get(path)
        if cached is not None:
            return cached
        if not _safe_path(path):
            self._exists_cache[path] = False
            return False
        res = (path in self._extra) or os.path.isfile(os.path.join(self._root_str, path))
        self._exists_cache[path] = res
        return res

    def in_directory(self, directory: str) -> tuple[str, ...]:
        norm_dir = directory.strip("/")
        cached = self._dir_cache.get(norm_dir)
        if cached is not None:
            return cached
        prefix = f"{norm_dir}/" if norm_dir else ""
        matches: set[str] = set()
        target_dir = os.path.join(self._root_str, norm_dir) if norm_dir else self._root_str
        try:
            with os.scandir(target_dir) as it:
                for entry in it:
                    if entry.is_file():
                        matches.add(f"{prefix}{entry.name}")
        except OSError:
            pass
        for p in self._extra:
            if p.startswith(prefix) and "/" not in p[len(prefix) :]:
                matches.add(p)
        result = tuple(sorted(matches))
        self._dir_cache[norm_dir] = result
        return result


def _parent_init_paths(rel_posix: str, files: _WorktreeTreeFiles) -> list[str]:
    if not rel_posix.endswith(".py"):
        return []
    parts = PurePosixPath(rel_posix).parts[:-1]
    inits: list[str] = []
    for idx in range(1, len(parts) + 1):
        candidate = "/".join((*parts[:idx], "__init__.py"))
        if candidate in files:
            inits.append(candidate)
    return inits


def _discover_test_files(root: Path, base_dir: Path, *, max_files: int = 256) -> list[str]:
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _EXCLUDED_PATH_PARTS and not d.startswith("."))
        for fname in sorted(filenames):
            if not fname.endswith(".py"):
                continue
            if not (fname.startswith("test_") or fname.endswith("_test.py") or fname == "conftest.py"):
                continue
            full = Path(dirpath) / fname
            try:
                rel = full.relative_to(root).as_posix()
            except ValueError:
                continue
            found.append(rel)
            if len(found) >= max_files:
                return found
    return found


def extract_pytest_seed_paths(worktree: Path | str, pytest_args: Sequence[str]) -> list[str]:
    """Extract repo-relative file paths from pytest CLI arguments (files, directories, or default discovery)."""
    root = Path(worktree).resolve()
    seeds: list[str] = []
    seen: set[str] = set()
    saw_path_arg = False
    skip_next = False
    _VALUE_FLAGS = frozenset({"-k", "-m", "-p", "-o", "-c", "-W", "--rootdir", "--confcutdir", "--ignore", "--deselect", "--junitxml", "-n"})
    for arg in pytest_args:
        if not isinstance(arg, str) or not arg:
            continue
        if skip_next:
            skip_next = False
            continue
        if arg in _VALUE_FLAGS:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        raw_path = arg.split("::", 1)[0].strip()
        if not raw_path:
            continue
        candidate = Path(raw_path)
        full = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
        try:
            rel = full.relative_to(root).as_posix()
        except ValueError:
            continue
        if full.is_file():
            saw_path_arg = True
            if rel not in seen:
                seen.add(rel)
                seeds.append(rel)
        elif full.is_dir():
            saw_path_arg = True
            for discovered in _discover_test_files(root, full):
                if discovered not in seen:
                    seen.add(discovered)
                    seeds.append(discovered)
    if not saw_path_arg:
        for discovered in _discover_test_files(root, root):
            if discovered not in seen:
                seen.add(discovered)
                seeds.append(discovered)
    return seeds


_JS_SPEC_CACHE_MAX = 4096
_JS_SPEC_CACHE: dict[tuple[str, int, int], tuple[str, ...]] = {}


def _cached_fast_js_import_specifiers(
    root: Path,
    rel_path: str,
    read_source: Any,
    *,
    from_disk: bool,
) -> tuple[str, ...]:
    if from_disk:
        try:
            st = os.stat(root / rel_path)
            key = (f"{root}/{rel_path}", int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            key = None
        if key is not None:
            cached = _JS_SPEC_CACHE.get(key)
            if cached is not None:
                return cached
            src = read_source(rel_path)
            specs = fast_js_import_specifiers(src) if src else ()
            if len(_JS_SPEC_CACHE) >= _JS_SPEC_CACHE_MAX:
                _JS_SPEC_CACHE.clear()
            _JS_SPEC_CACHE[key] = specs
            return specs
    src = read_source(rel_path)
    return fast_js_import_specifiers(src) if src else ()


def resolve_unowned_imported_dependencies(
    worktree: Path | str,
    *,
    pinned: RCUPinnedGeneration,
    agent_id: str,
    seed_paths: Iterable[str],
    owned_paths: frozenset[str] | None = None,
    import_graph: GitImportGraph | None = None,
    max_depth: int = 4,
) -> RCUOverlayPlan:
    """Resolve unowned imported dependencies at ``pinned`` generation via ``GitImportGraph``.

    - Strictly excludes any file in the caller's own ``owned_paths`` (``git diff --name-only``).
    - Strictly excludes any file published by ``agent_id`` itself.
    - Parses caller's dirty/untracked files from disk so newly added imports are
      immediately visible without mutating git state.
    """
    t0 = time.monotonic()
    root = Path(worktree).resolve()
    owned = owned_paths if owned_paths is not None else caller_owned_paths(root)
    seeds = frozenset(
        norm for p in seed_paths if (norm := _normalize_rel_path(p)) and _safe_path(norm)
    )
    candidate_rcu = {
        p: entry
        for p, entry in pinned.files.items()
        if not entry.deleted and entry.agent_id != agent_id and p not in owned
    }
    if not candidate_rcu or not seeds:
        return RCUOverlayPlan(
            generation=pinned.generation,
            overlaid_files={},
            owned_paths=owned,
            seed_paths=seeds,
            resolve_ms=round((time.monotonic() - t0) * 1000.0, 3),
        )

    extra_paths = set(owned) | set(seeds) | set(candidate_rcu.keys())
    tree_files = _WorktreeTreeFiles(root, extra_paths)
    source_cache: dict[str, str] = {}
    head_sha: str | None = None
    owns_graph = False
    graph = import_graph

    def _ensure_graph() -> tuple[GitImportGraph, str]:
        nonlocal graph, owns_graph, head_sha
        if head_sha is None:
            head_proc = _run_git(root, "rev-parse", "HEAD")
            head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
        if graph is None:
            graph = GitImportGraph(str(root))
            owns_graph = True
        return graph, head_sha

    try:
        def _read_source(path: str) -> str:
            cached = source_cache.get(path)
            if cached is not None:
                return cached
            text = ""
            if path in owned:
                disk = root / path
                if disk.is_file() and not disk.is_symlink():
                    try:
                        text = disk.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        text = ""
            elif path in candidate_rcu:
                rcu_file = pinned.file_path(path)
                if rcu_file is not None:
                    try:
                        text = rcu_file.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        text = ""
            if not text:
                disk = root / path
                if disk.is_file() and not disk.is_symlink():
                    try:
                        text = disk.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        text = ""
            if not text:
                g_inst, sha = _ensure_graph()
                if sha:
                    text = g_inst.source(sha, path)
            source_cache[path] = text
            return text

        go_mod = None
        tsconfig_cache: dict[str, dict[str, Any]] = {}
        disk_source_cache: dict[str, str] = {}

        def _read_disk_source(path: str) -> str:
            cached = disk_source_cache.get(path)
            if cached is not None:
                return cached
            disk = root / path
            text = ""
            if disk.is_file() and not disk.is_symlink():
                try:
                    text = disk.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
            disk_source_cache[path] = text
            return text

        def _resolve_py_mod(dotted_module: str) -> tuple[str | None, str | None]:
            parts = [p for p in dotted_module.split(".") if p]
            if not parts:
                return None, None
            rel_stem = "/".join(parts)
            for prefix in ("", "src"):
                base = f"{prefix}/{rel_stem}" if prefix else rel_stem
                py_cand = _normalize_rel_path(f"{base}.py")
                if py_cand in tree_files:
                    return py_cand, None
                init_cand = _normalize_rel_path(f"{base}/__init__.py")
                if init_cand in tree_files:
                    return None, init_cand
            return None, None

        def _resolve_py_barrel_defined_helpers(init_path: str, init_text: str, sym_name: str) -> set[str]:
            """Resolve helper modules imported by ``init_path`` that are referenced by ``sym_name``."""
            try:
                tree = ast.parse(init_text)
            except SyntaxError:
                return set()
            pkg_parts = list(Path(init_path).parent.parts)
            ref_names: set[str] = set()
            inline_imports: list[ast.AST] = []
            for stmt in tree.body:
                defines_sym = False
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    defines_sym = stmt.name == sym_name
                elif isinstance(stmt, ast.Assign):
                    defines_sym = any(
                        isinstance(t, ast.Name) and t.id == sym_name for t in stmt.targets
                    )
                elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    defines_sym = stmt.target.id == sym_name
                if not defines_sym:
                    continue
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Name):
                        ref_names.add(sub.id)
                    elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                        inline_imports.append(sub)
            helper_deps: set[str] = set()

            def _add_import_node(node: ast.AST, *, require_ref: bool) -> None:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        local = alias.asname or alias.name.split(".", 1)[0]
                        if require_ref and local not in ref_names:
                            continue
                        py_p, init_p = _resolve_py_mod(alias.name)
                        if py_p and py_p != init_path:
                            helper_deps.add(py_p)
                        elif init_p and init_p != init_path:
                            helper_deps.add(init_p)
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        up = node.level - 1
                        base_parts = pkg_parts[: len(pkg_parts) - up] if up > 0 else list(pkg_parts)
                        mod_name = ".".join([*base_parts, *([node.module] if node.module else [])])
                    else:
                        mod_name = node.module or ""
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        local = alias.asname or alias.name
                        if require_ref and local not in ref_names:
                            continue
                        sub_mod = f"{mod_name}.{alias.name}" if mod_name else alias.name
                        py_p, init_p = _resolve_py_mod(sub_mod)
                        if py_p and py_p != init_path:
                            helper_deps.add(py_p)
                            continue
                        if init_p and init_p != init_path:
                            helper_deps.add(init_p)
                            continue
                        if mod_name:
                            py_m, init_m = _resolve_py_mod(mod_name)
                            if py_m and py_m != init_path:
                                helper_deps.add(py_m)
                            elif init_m and init_m != init_path:
                                helper_deps.add(init_m)

            for stmt in tree.body:
                if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    _add_import_node(stmt, require_ref=True)
            for node in inline_imports:
                _add_import_node(node, require_ref=False)
            return helper_deps

        def _resolve_py_barrel_symbol(
            init_path: str,
            sym_name: str,
            depth: int = 0,
            visited_barrels: frozenset[str] = frozenset(),
        ) -> tuple[set[str], set[str]]:
            """Return ``(module_deps, barrel_deps)`` for ``sym_name`` imported from ``init_path``."""
            if depth > 4 or init_path in visited_barrels:
                return set(), set()
            init_text = _read_source(init_path)
            defined, reexports = _parse_init_barrel(init_text, init_path) if init_text else (set(), {})
            if sym_name in defined:
                helper_deps = _resolve_py_barrel_defined_helpers(init_path, init_text, sym_name)
                return helper_deps, {init_path}
            mod_deps: set[str] = set()
            barrel_deps: set[str] = set()
            if sym_name in reexports:
                if init_path in candidate_rcu:
                    disk_text = _read_disk_source(init_path)
                    disk_def, disk_reexp = _parse_init_barrel(disk_text, init_path) if disk_text else (set(), {})
                    if disk_reexp.get(sym_name) != reexports.get(sym_name) or sym_name in disk_def:
                        barrel_deps.add(init_path)
                target_mod, orig_name = reexports[sym_name]
                sub_py, sub_init = _resolve_py_mod(
                    f"{target_mod}.{orig_name}" if target_mod else orig_name
                )
                if sub_py:
                    mod_deps.add(sub_py)
                    return mod_deps, barrel_deps
                if sub_init and sub_init != init_path:
                    mod_deps.add(sub_init)
                    return mod_deps, barrel_deps
                mod_py, mod_init = _resolve_py_mod(target_mod)
                if mod_py:
                    mod_deps.add(mod_py)
                    return mod_deps, barrel_deps
                if mod_init and mod_init != init_path:
                    sub_m, sub_b = _resolve_py_barrel_symbol(
                        mod_init, orig_name, depth + 1, visited_barrels | {init_path}
                    )
                    mod_deps.update(sub_m)
                    barrel_deps.update(sub_b)
                    return mod_deps, barrel_deps
            pkg_dir = str(Path(init_path).parent.as_posix())
            sub_cand = _normalize_rel_path(f"{pkg_dir}/{sym_name}.py")
            if sub_cand in tree_files:
                mod_deps.add(sub_cand)
            else:
                sub_pkg_init = _normalize_rel_path(f"{pkg_dir}/{sym_name}/__init__.py")
                if sub_pkg_init in tree_files:
                    mod_deps.add(sub_pkg_init)
            return mod_deps, barrel_deps

        def _resolve_ts_barrel_symbol(
            barrel_path: str,
            sym_name: str,
            depth: int = 0,
            visited_barrels: frozenset[str] = frozenset(),
        ) -> tuple[set[str], set[str]]:
            """Return ``(module_deps, barrel_deps)`` for ``sym_name`` imported from TS barrel ``barrel_path``."""
            if depth > 6 or barrel_path in visited_barrels:
                return set(), set()
            barrel_text = _read_source(barrel_path)
            if not barrel_text:
                return set(), set()
            barrel = parse_ts_barrel(barrel_text)
            barrel_cfg = find_tsconfig_for_importer(tree_files, _read_source, barrel_path, cache=tsconfig_cache)
            if sym_name in barrel.defined_symbols:
                helper_deps: set[str] = set()
                for binding in extract_ts_import_bindings(barrel_text):
                    if binding.is_reexport:
                        continue
                    for tpath in resolve_ts_import_specifier(
                        binding.specifier, barrel_path, tree_files, tsconfig=barrel_cfg
                    ):
                        if tpath != barrel_path:
                            helper_deps.add(tpath)
                return helper_deps, {barrel_path}
            mod_deps: set[str] = set()
            barrel_deps: set[str] = set()
            next_visited = visited_barrels | {barrel_path}

            def _maybe_overlay_barrel_for_changed_reexport(star_spec: str | None = None) -> None:
                if barrel_path not in candidate_rcu:
                    return
                disk_text = _read_disk_source(barrel_path)
                if not disk_text:
                    barrel_deps.add(barrel_path)
                    return
                disk_barrel = parse_ts_barrel(disk_text)
                if (
                    sym_name in disk_barrel.defined_symbols
                    or disk_barrel.named_reexports.get(sym_name) != barrel.named_reexports.get(sym_name)
                    or disk_barrel.namespace_reexports.get(sym_name) != barrel.namespace_reexports.get(sym_name)
                    or (star_spec is not None and star_spec not in disk_barrel.star_reexports)
                ):
                    barrel_deps.add(barrel_path)

            if sym_name in barrel.named_reexports:
                target_spec, orig_name = barrel.named_reexports[sym_name]
                matched_any = False
                for tpath in resolve_ts_import_specifier(
                    target_spec, barrel_path, tree_files, tsconfig=barrel_cfg
                ):
                    if is_ts_barrel_path(tpath) and tpath != barrel_path:
                        sub_m, sub_b = _resolve_ts_barrel_symbol(tpath, orig_name, depth + 1, next_visited)
                        if sub_m or sub_b:
                            mod_deps.update(sub_m)
                            barrel_deps.update(sub_b)
                            matched_any = True
                    elif tpath != barrel_path:
                        mod_deps.add(tpath)
                        matched_any = True
                if matched_any:
                    _maybe_overlay_barrel_for_changed_reexport()
                return mod_deps, barrel_deps
            if sym_name in barrel.namespace_reexports:
                target_spec = barrel.namespace_reexports[sym_name]
                matched_any = False
                for tpath in resolve_ts_import_specifier(
                    target_spec, barrel_path, tree_files, tsconfig=barrel_cfg
                ):
                    if tpath != barrel_path:
                        mod_deps.add(tpath)
                        matched_any = True
                if matched_any:
                    _maybe_overlay_barrel_for_changed_reexport()
                return mod_deps, barrel_deps
            for star_spec in barrel.star_reexports:
                for tpath in resolve_ts_import_specifier(
                    star_spec, barrel_path, tree_files, tsconfig=barrel_cfg
                ):
                    if tpath == barrel_path:
                        continue
                    if is_ts_barrel_path(tpath):
                        sub_m, sub_b = _resolve_ts_barrel_symbol(tpath, sym_name, depth + 1, next_visited)
                        if sub_m or sub_b:
                            mod_deps.update(sub_m)
                            barrel_deps.update(sub_b)
                            _maybe_overlay_barrel_for_changed_reexport(star_spec=star_spec)
                            return mod_deps, barrel_deps
                    else:
                        ttext = _read_source(tpath)
                        if ttext:
                            tsurf = extract_ts_surface(tpath, ttext)
                            if any(s.name == sym_name and s.exported for s in tsurf.symbols):
                                mod_deps.add(tpath)
                                _maybe_overlay_barrel_for_changed_reexport(star_spec=star_spec)
                                return mod_deps, barrel_deps
            return mod_deps, barrel_deps

        def _attr_chain(node: ast.AST) -> str | None:
            parts: list[str] = []
            cur_n: ast.AST = node
            while isinstance(cur_n, ast.Attribute):
                parts.append(cur_n.attr)
                cur_n = cur_n.value
            if isinstance(cur_n, ast.Name):
                parts.append(cur_n.id)
                parts.reverse()
                return ".".join(parts)
            return None

        visited: set[str] = set()
        reachable_deps: set[str] = set()
        remaining_candidates = set(candidate_rcu.keys())
        queue: deque[tuple[str, int]] = deque()
        for s in sorted(seeds):
            visited.add(s)
            if s in candidate_rcu:
                reachable_deps.add(s)
                remaining_candidates.discard(s)
            queue.append((s, 0))

        while queue and remaining_candidates:
            cur, depth = queue.popleft()
            if depth >= max_depth:
                continue
            if PurePosixPath(cur).suffix not in _SOURCE_SUFFIXES:
                continue
            cur_is_js = is_ts_js_path(cur)
            deps: set[str] = set()
            barrel_only_deps: set[str] = set()
            if cur_is_js:
                cur_tsconfig = find_tsconfig_for_importer(tree_files, _read_source, cur, cache=tsconfig_cache)
                specs = _cached_fast_js_import_specifiers(
                    root, cur, _read_source, from_disk=(cur not in candidate_rcu)
                )
                direct = list(
                    js_targets(
                        specs,
                        tree_files,
                        cur,
                        tsconfig=cur_tsconfig,
                        read_source=_read_source,
                    )
                )
                if not any(is_ts_barrel_path(t) for t in direct):
                    deps = set(direct) - {cur}
                else:
                    src = _read_source(cur)
                    if not src:
                        continue
                    bindings = extract_ts_import_bindings(src)
                    ns_aliases = {
                        b.local_name
                        for b in bindings
                        if not b.is_reexport and b.is_namespace and b.local_name and b.local_name != "*"
                    }
                    ns_member_refs = extract_ts_member_accesses(src, ns_aliases) if ns_aliases else {}
                    for b in bindings:
                        targets = resolve_ts_import_specifier(
                            b.specifier, cur, tree_files, tsconfig=cur_tsconfig
                        )
                        for target_path in targets:
                            if target_path == cur:
                                continue
                            if not is_ts_barrel_path(target_path):
                                deps.add(target_path)
                                continue
                            if b.is_side_effect:
                                barrel_only_deps.add(target_path)
                            elif b.is_namespace:
                                if b.local_name == "*":
                                    barrel_text = _read_source(target_path)
                                    if barrel_text:
                                        barrel = parse_ts_barrel(barrel_text)
                                        if barrel.defined_symbols:
                                            barrel_only_deps.add(target_path)
                                        for sym in sorted(barrel.named_reexports):
                                            sub_m, sub_b = _resolve_ts_barrel_symbol(target_path, sym)
                                            deps.update(sub_m)
                                            barrel_only_deps.update(sub_b)
                                        b_cfg = find_tsconfig_for_importer(
                                            tree_files, _read_source, target_path, cache=tsconfig_cache
                                        )
                                        for star_spec in barrel.star_reexports:
                                            for st in resolve_ts_import_specifier(
                                                star_spec, target_path, tree_files, tsconfig=b_cfg
                                            ):
                                                if st != target_path:
                                                    deps.add(st)
                                else:
                                    for attr in sorted(ns_member_refs.get(b.local_name, ())):
                                        sub_m, sub_b = _resolve_ts_barrel_symbol(target_path, attr)
                                        deps.update(sub_m)
                                        barrel_only_deps.update(sub_b)
                            else:
                                sub_m, sub_b = _resolve_ts_barrel_symbol(target_path, b.imported_name)
                                deps.update(sub_m)
                                barrel_only_deps.update(sub_b)
                    deps.discard(cur)
                    barrel_only_deps.discard(cur)
            elif cur.endswith(".py"):
                src = _read_source(cur)
                if not src:
                    continue
                try:
                    tree = ast.parse(src)
                except SyntaxError:
                    tree = None
                if tree is not None:
                    file_pkg_parts = list(Path(cur).parent.parts)
                    if file_pkg_parts and file_pkg_parts[0] == "src":
                        file_pkg_parts = file_pkg_parts[1:]
                    attr_refs_by_alias: dict[str, set[str]] = {}
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Attribute):
                            base_chain = _attr_chain(node.value)
                            if base_chain:
                                attr_refs_by_alias.setdefault(base_chain, set()).add(node.attr)
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Import):
                            for alias in node.names:
                                dotted = alias.name
                                lookup_key = (alias.asname or dotted).strip()
                                mod_py, mod_init = _resolve_py_mod(dotted)
                                if mod_py:
                                    deps.add(mod_py)
                                elif mod_init:
                                    for attr in sorted(attr_refs_by_alias.get(lookup_key, ())):
                                        sub_m, sub_b = _resolve_py_barrel_symbol(mod_init, attr)
                                        deps.update(sub_m)
                                        barrel_only_deps.update(sub_b)
                        elif isinstance(node, ast.ImportFrom):
                            level = int(node.level or 0)
                            if level > 0:
                                base = (
                                    file_pkg_parts[: len(file_pkg_parts) - (level - 1)]
                                    if level - 1 <= len(file_pkg_parts)
                                    else []
                                )
                                mod_parts = base + [p for p in (node.module or "").split(".") if p]
                            else:
                                mod_parts = [p for p in (node.module or "").split(".") if p]
                            dotted = ".".join(mod_parts)
                            if not dotted:
                                continue
                            mod_py, mod_init = _resolve_py_mod(dotted)
                            if mod_py:
                                deps.add(mod_py)
                            elif mod_init:
                                for alias in node.names:
                                    if alias.name == "*":
                                        init_text = _read_source(mod_init)
                                        if init_text:
                                            defined, reexports = _parse_init_barrel(init_text, mod_init)
                                            if defined:
                                                barrel_only_deps.add(mod_init)
                                            for sym in sorted(reexports):
                                                sub_m, sub_b = _resolve_py_barrel_symbol(mod_init, sym)
                                                deps.update(sub_m)
                                                barrel_only_deps.update(sub_b)
                                    else:
                                        sub_m, sub_b = _resolve_py_barrel_symbol(mod_init, alias.name)
                                        deps.update(sub_m)
                                        barrel_only_deps.update(sub_b)
                    deps.discard(cur)
                    barrel_only_deps.discard(cur)
                else:
                    direct = _imports_for(
                        cur,
                        src,
                        tree_files,
                        None,
                        runtime_only=False,
                        files_in_directory=tree_files.in_directory,
                        read_source=_read_source,
                        tsconfig=None,
                    )
                    deps = {d for d in direct if d != cur and not d.endswith("/__init__.py") and d != "__init__.py"}
            else:
                src = _read_source(cur)
                if not src:
                    continue
                if cur.endswith(".go") and go_mod is None:
                    g_inst, sha = _ensure_graph()
                    if sha:
                        try:
                            go_mod = g_inst._go_module(sha)
                        except Exception:
                            go_mod = None
                direct = _imports_for(
                    cur,
                    src,
                    tree_files,
                    go_mod if cur.endswith(".go") else None,
                    runtime_only=False,
                    files_in_directory=tree_files.in_directory,
                    read_source=_read_source,
                    tsconfig=None,
                )
                reexports = reexport_imports_for(
                    cur,
                    src,
                    tree_files,
                    _read_source,
                    runtime_only=False,
                    tsconfig=None,
                )
                deps = (set(direct) | set(reexports)) - {cur}
            for bdep in sorted(barrel_only_deps):
                reachable_deps.add(bdep)
                remaining_candidates.discard(bdep)
            for dep in sorted(deps):
                reachable_deps.add(dep)
                remaining_candidates.discard(dep)
                if dep not in visited:
                    visited.add(dep)
                    queue.append((dep, depth + 1))

        overlaid: dict[str, Path] = {}
        for dep in sorted(reachable_deps):
            if dep in candidate_rcu:
                rcu_file = pinned.file_path(dep)
                if rcu_file is not None:
                    overlaid[dep] = rcu_file
        return RCUOverlayPlan(
            generation=pinned.generation,
            overlaid_files=overlaid,
            owned_paths=owned,
            seed_paths=seeds,
            resolve_ms=round((time.monotonic() - t0) * 1000.0, 3),
        )
    finally:
        if owns_graph and graph is not None:
            graph.close()


def resolve_read_through_file(
    worktree: Path | str,
    rel_posix: str,
    *,
    store: RCUOverlayStore,
    agent_id: str,
    owned_paths: frozenset[str] | None = None,
    seed_paths: Iterable[str] = (),
    import_graph: GitImportGraph | None = None,
    require_import_edge: bool = True,
) -> tuple[Path | None, int]:
    """Return ``(rcu_file_path, pinned_gen)`` if ``rel_posix`` should be shadowed on read.

    By default (``require_import_edge=True``), only unowned peer files that are
    transitively imported by ``seed_paths`` (or ``owned_paths`` when
    ``seed_paths`` is empty) are shadowed so unrelated peer-edited files remain
    at the caller's checkout.
    """
    norm = _normalize_rel_path(rel_posix)
    pinned = store.pin_generation()
    if pinned is None or not norm:
        return None, 0
    entry = pinned.files.get(norm)
    if entry is None or entry.deleted or entry.agent_id == agent_id:
        return None, pinned.generation
    if owned_paths is not None:
        owned = owned_paths
    elif not require_import_edge:
        owned = caller_owned_paths(worktree, pathspecs=(norm,))
    else:
        owned = caller_owned_paths(worktree)
    if norm in owned:
        return None, pinned.generation
    if require_import_edge:
        # Peer-created files absent from base_sha / worktree have no pre-existing import edge
        # until a worker reads and imports them; allow direct read-through.
        root_resolved = Path(worktree).resolve()
        if entry.is_new_file or not (root_resolved / norm).exists():
            return pinned.file_path(norm), pinned.generation
        eff_seeds = tuple(seed_paths) or tuple(sorted(owned))
        if not eff_seeds:
            # Exploration phase (no owned edits or seed paths yet): allow explicit read_file
            # read-through to unowned peer-published files. Disjoint clean controls never read
            # provider-edited files, preserving 0 FP.
            return pinned.file_path(norm), pinned.generation
        plan = resolve_unowned_imported_dependencies(
            worktree,
            pinned=pinned,
            agent_id=agent_id,
            seed_paths=eff_seeds,
            owned_paths=owned,
            import_graph=import_graph,
        )
        return plan.overlaid_files.get(norm), pinned.generation
    return pinned.file_path(norm), pinned.generation


def build_rcu_pytest_env(
    base_env: Mapping[str, str],
    plan: RCUOverlayPlan,
    worktree: Path | str,
) -> tuple[dict[str, str], Path | None]:
    """Return ``(env, temp_manifest_path)`` with ``sitecustomize.py`` prepended to ``PYTHONPATH``."""
    env = dict(base_env)
    if not plan.overlaid_files:
        return env, None
    root = Path(worktree).resolve()
    payload = {
        "generation": plan.generation,
        "worktree_root": str(root),
        "files": {rel: str(path) for rel, path in sorted(plan.overlaid_files.items())},
    }
    fd, tmp_name = tempfile.mkstemp(prefix=".swarm-rcu-manifest-", suffix=".json")
    os.close(fd)
    tmp_path = Path(tmp_name)
    tmp_path.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
    site_dir = str(RCU_SITE_DIR)
    existing_pp = env.get("PYTHONPATH", "").strip()
    env["PYTHONPATH"] = f"{site_dir}{os.pathsep}{existing_pp}" if existing_pp else site_dir
    env[RCU_MANIFEST_ENV] = str(tmp_path)
    return env, tmp_path


def _read_text_for_dep(
    root: Path,
    rel_posix: str,
    *,
    overlaid_contents: Mapping[str, str] | None = None,
    rcu_snapshot: RCUPinnedGeneration | None = None,
) -> str | None:
    norm = _normalize_rel_path(rel_posix)
    if overlaid_contents is not None and norm in overlaid_contents:
        return overlaid_contents[norm]
    if rcu_snapshot is not None:
        entry = rcu_snapshot.files.get(norm)
        if entry is not None and not entry.deleted:
            rcu_fp = rcu_snapshot.file_path(norm)
            if rcu_fp is not None:
                try:
                    return rcu_fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass
    disk_fp = root / norm
    if disk_fp.is_file():
        try:
            return disk_fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    return None


def _hash_for_dep(
    root: Path,
    rel_posix: str,
    *,
    overlaid_contents: Mapping[str, str] | None = None,
    rcu_snapshot: RCUPinnedGeneration | None = None,
) -> str | None:
    norm = _normalize_rel_path(rel_posix)
    if overlaid_contents is not None and norm in overlaid_contents:
        return hashlib.sha256(overlaid_contents[norm].encode("utf-8")).hexdigest()
    if rcu_snapshot is not None:
        entry = rcu_snapshot.files.get(norm)
        if entry is not None and not entry.deleted and entry.sha256:
            return str(entry.sha256)
    disk_fp = root / norm
    if disk_fp.is_file():
        try:
            return hashlib.sha256(disk_fp.read_bytes()).hexdigest()
        except OSError:
            return None
    return None


def _dep_file_exists(
    root: Path,
    rel_posix: str,
    *,
    overlaid_contents: Mapping[str, str] | None = None,
    rcu_snapshot: RCUPinnedGeneration | None = None,
) -> bool:
    norm = _normalize_rel_path(rel_posix)
    if overlaid_contents is not None and norm in overlaid_contents:
        return True
    if rcu_snapshot is not None:
        entry = rcu_snapshot.files.get(norm)
        if entry is not None and not entry.deleted:
            return True
    return (root / norm).is_file()


def _parse_init_barrel(
    source_text: str,
    init_rel_posix: str,
) -> tuple[set[str], dict[str, tuple[str, str]]]:
    """Return ``(defined_symbols, reexports)`` for a package ``__init__.py``.

    ``defined_symbols`` contains symbols defined directly in ``__init__.py`` (``def``,
    ``async def``, ``class``, top-level assignments). ``reexports`` maps an exported
    symbol name to ``(target_module_dotted, original_name)`` for ``from ... import ...``.
    """
    defined: set[str] = set()
    reexports: dict[str, tuple[str, str]] = {}
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return defined, reexports
    pkg_parts = list(Path(init_rel_posix).parent.parts)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    defined.add(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)
        elif isinstance(node, ast.ImportFrom):
            level = int(node.level or 0)
            if level > 0:
                base_parts = pkg_parts[: len(pkg_parts) - (level - 1)] if level - 1 <= len(pkg_parts) else []
                mod_parts = base_parts + ([p for p in (node.module or "").split(".") if p])
            else:
                mod_parts = [p for p in (node.module or "").split(".") if p]
            target_mod = ".".join(mod_parts)
            for alias in node.names:
                if alias.name == "*":
                    continue
                exported = alias.asname or alias.name
                reexports[exported] = (target_mod, alias.name)
    return defined, reexports


def _resolve_module_candidates(
    root: Path,
    dotted_module: str,
    *,
    src_prefixes: tuple[str, ...] = ("", "src"),
    overlaid_contents: Mapping[str, str] | None = None,
    rcu_snapshot: RCUPinnedGeneration | None = None,
) -> tuple[str | None, str | None]:
    """Resolve ``dotted_module`` to ``(module_py_path, package_init_path)`` relative to ``root``."""
    parts = [p for p in dotted_module.split(".") if p]
    if not parts:
        return None, None
    rel_stem = "/".join(parts)
    for prefix in src_prefixes:
        base = f"{prefix}/{rel_stem}" if prefix else rel_stem
        py_cand = f"{base}.py"
        if _dep_file_exists(root, py_cand, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot):
            return _normalize_rel_path(py_cand), None
        init_cand = f"{base}/__init__.py"
        if _dep_file_exists(root, init_cand, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot):
            return None, _normalize_rel_path(init_cand)
    return None, None


def compute_ast_dependency_hashes(
    worktree: Path | str,
    source_paths: Sequence[str],
    *,
    overlaid_contents: Mapping[str, str] | None = None,
    rcu_snapshot: RCUPinnedGeneration | None = None,
) -> dict[str, str]:
    """Return ``{dep_rel_path: sha256}`` for exact AST-imported dependency files of ``source_paths``.

    Supports Python (``__init__.py`` barrels) and TypeScript/TSX/JS (``index.ts`` / ``index.tsx``
    barrels + ``tsconfig.json`` ``baseUrl``/``paths`` aliases). Barrel files are excluded unless a
    symbol directly defined in the barrel is referenced by the caller; re-exported symbols are
    resolved through the barrel to their defining module files so pure additive barrel edits do not
    trigger redundant skew re-entry churn and stale barrels cannot mask provider changes.
    """
    root = Path(worktree).resolve()
    own_norm = {_normalize_rel_path(p) for p in source_paths if p}
    dep_paths: set[str] = set()

    class _DepFilesView:
        def __contains__(self, rel: object) -> bool:
            if not isinstance(rel, str):
                return False
            return _dep_file_exists(
                root, rel, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
            )

    dep_files_view = _DepFilesView()
    tsconfig_cache: dict[str, dict[str, Any]] = {}

    def _read_dep(rel: str) -> str:
        return (
            _read_text_for_dep(
                root, rel, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
            )
            or ""
        )

    def _resolve_ts_barrel_symbol(
        barrel_path: str,
        sym_name: str,
        depth: int = 0,
        visited_barrels: frozenset[str] = frozenset(),
    ) -> bool:
        if depth > 6 or barrel_path in visited_barrels:
            return False
        barrel_text = _read_dep(barrel_path)
        if not barrel_text:
            return False
        barrel = parse_ts_barrel(barrel_text)
        if sym_name in barrel.defined_symbols:
            dep_paths.add(barrel_path)
            return True
        next_visited = visited_barrels | {barrel_path}
        barrel_cfg = find_tsconfig_for_importer(dep_files_view, _read_dep, barrel_path, cache=tsconfig_cache)
        if sym_name in barrel.named_reexports:
            target_spec, orig_name = barrel.named_reexports[sym_name]
            matched_any = False
            for tpath in resolve_ts_import_specifier(
                target_spec, barrel_path, dep_files_view, tsconfig=barrel_cfg
            ):
                if is_ts_barrel_path(tpath) and tpath != barrel_path:
                    if _resolve_ts_barrel_symbol(tpath, orig_name, depth + 1, next_visited):
                        matched_any = True
                elif tpath != barrel_path:
                    dep_paths.add(tpath)
                    matched_any = True
            return matched_any
        if sym_name in barrel.namespace_reexports:
            target_spec = barrel.namespace_reexports[sym_name]
            matched_any = False
            for tpath in resolve_ts_import_specifier(
                target_spec, barrel_path, dep_files_view, tsconfig=barrel_cfg
            ):
                if tpath != barrel_path:
                    dep_paths.add(tpath)
                    matched_any = True
            return matched_any
        for star_spec in barrel.star_reexports:
            for tpath in resolve_ts_import_specifier(
                star_spec, barrel_path, dep_files_view, tsconfig=barrel_cfg
            ):
                if tpath == barrel_path:
                    continue
                if is_ts_barrel_path(tpath):
                    if _resolve_ts_barrel_symbol(tpath, sym_name, depth + 1, next_visited):
                        return True
                else:
                    ttext = _read_dep(tpath)
                    if ttext:
                        tsurf = extract_ts_surface(tpath, ttext)
                        if any(s.name == sym_name and s.exported for s in tsurf.symbols):
                            dep_paths.add(tpath)
                            return True
        return False

    def _resolve_barrel_symbol(
        init_path: str,
        sym_name: str,
        depth: int = 0,
    ) -> None:
        if depth > 4:
            return
        init_text = _read_text_for_dep(
            root, init_path, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
        )
        if init_text is None:
            return
        defined, reexports = _parse_init_barrel(init_text, init_path)
        if sym_name in defined:
            dep_paths.add(init_path)
            return
        if sym_name in reexports:
            target_mod, orig_name = reexports[sym_name]
            sub_py, sub_init = _resolve_module_candidates(
                root,
                f"{target_mod}.{orig_name}" if target_mod else orig_name,
                overlaid_contents=overlaid_contents,
                rcu_snapshot=rcu_snapshot,
            )
            if sub_py:
                dep_paths.add(sub_py)
                return
            mod_py, mod_init = _resolve_module_candidates(
                root, target_mod, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
            )
            if mod_py:
                dep_paths.add(mod_py)
                return
            if mod_init and mod_init != init_path:
                _resolve_barrel_symbol(mod_init, orig_name, depth + 1)
                return
        # Check if sym_name is a direct submodule under the package directory.
        pkg_dir = str(Path(init_path).parent.as_posix())
        sub_cand = _normalize_rel_path(f"{pkg_dir}/{sym_name}.py")
        if _dep_file_exists(root, sub_cand, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot):
            dep_paths.add(sub_cand)

    for rel in sorted(own_norm):
        if is_ts_js_path(rel):
            src_text = _read_text_for_dep(root, rel)
            if not src_text:
                continue
            caller_cfg = find_tsconfig_for_importer(dep_files_view, _read_dep, rel, cache=tsconfig_cache)
            bindings = extract_ts_import_bindings(src_text)
            ns_aliases = {
                b.local_name
                for b in bindings
                if not b.is_reexport and b.is_namespace and b.local_name and b.local_name != "*"
            }
            ns_member_refs = extract_ts_member_accesses(src_text, ns_aliases) if ns_aliases else {}
            for b in bindings:
                targets = resolve_ts_import_specifier(
                    b.specifier, rel, dep_files_view, tsconfig=caller_cfg
                )
                for target_path in targets:
                    if target_path == rel:
                        continue
                    if not is_ts_barrel_path(target_path):
                        dep_paths.add(target_path)
                        continue
                    if b.is_side_effect:
                        dep_paths.add(target_path)
                    elif b.is_namespace:
                        if b.local_name == "*":
                            barrel_text = _read_dep(target_path)
                            if barrel_text:
                                barrel = parse_ts_barrel(barrel_text)
                                if barrel.defined_symbols:
                                    dep_paths.add(target_path)
                                for sym in sorted(barrel.named_reexports):
                                    _resolve_ts_barrel_symbol(target_path, sym)
                                barrel_cfg = find_tsconfig_for_importer(
                                    dep_files_view, _read_dep, target_path, cache=tsconfig_cache
                                )
                                for star_spec in barrel.star_reexports:
                                    for st in resolve_ts_import_specifier(
                                        star_spec, target_path, dep_files_view, tsconfig=barrel_cfg
                                    ):
                                        if st != target_path:
                                            dep_paths.add(st)
                        else:
                            for attr in sorted(ns_member_refs.get(b.local_name, ())):
                                _resolve_ts_barrel_symbol(target_path, attr)
                    else:
                        _resolve_ts_barrel_symbol(target_path, b.imported_name)
            continue
        if not rel.endswith(".py"):
            continue
        src_text = _read_text_for_dep(root, rel)
        if not src_text:
            continue
        try:
            tree = ast.parse(src_text)
        except SyntaxError:
            continue
        file_pkg_parts = list(Path(rel).parent.parts)
        if file_pkg_parts and file_pkg_parts[0] == "src":
            file_pkg_parts = file_pkg_parts[1:]

        # Collect attribute accesses on imported module aliases (e.g. ``pkg.foo``).
        attr_refs_by_alias: dict[str, set[str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                attr_refs_by_alias.setdefault(node.value.id, set()).add(node.attr)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    dotted = alias.name
                    local_name = (alias.asname or dotted.split(".")[0]).strip()
                    mod_py, mod_init = _resolve_module_candidates(
                        root, dotted, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
                    )
                    if mod_py:
                        dep_paths.add(mod_py)
                    elif mod_init:
                        for attr in sorted(attr_refs_by_alias.get(local_name, ())):
                            _resolve_barrel_symbol(mod_init, attr)
            elif isinstance(node, ast.ImportFrom):
                level = int(node.level or 0)
                if level > 0:
                    base = (
                        file_pkg_parts[: len(file_pkg_parts) - (level - 1)]
                        if level - 1 <= len(file_pkg_parts)
                        else []
                    )
                    mod_parts = base + [p for p in (node.module or "").split(".") if p]
                else:
                    mod_parts = [p for p in (node.module or "").split(".") if p]
                dotted = ".".join(mod_parts)
                if not dotted:
                    continue
                mod_py, mod_init = _resolve_module_candidates(
                    root, dotted, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
                )
                if mod_py:
                    dep_paths.add(mod_py)
                elif mod_init:
                    for alias in node.names:
                        if alias.name == "*":
                            # Star-import from barrel: resolve all re-exports in the barrel.
                            init_text = _read_text_for_dep(
                                root, mod_init, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
                            )
                            if init_text:
                                defined, reexports = _parse_init_barrel(init_text, mod_init)
                                if defined:
                                    dep_paths.add(mod_init)
                                for sym in sorted(reexports):
                                    _resolve_barrel_symbol(mod_init, sym)
                        else:
                            _resolve_barrel_symbol(mod_init, alias.name)

    dep_paths.difference_update(own_norm)
    hashes: dict[str, str] = {}
    for dep in sorted(dep_paths):
        digest = _hash_for_dep(
            root, dep, overlaid_contents=overlaid_contents, rcu_snapshot=rcu_snapshot
        )
        if digest:
            hashes[dep] = digest
    return hashes


# ---------------------------------------------------------------------------
# TypeScript / JS RCU overlay materialization for tsc / vitest / bun test / jest
# ---------------------------------------------------------------------------

TS_JS_OVERLAY_EXTENSIONS: frozenset[str] = frozenset({
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
})
PY_OVERLAY_EXTENSIONS: frozenset[str] = frozenset({
    ".py",
    ".pyi",
})
VERIFY_OVERLAY_EXTENSIONS: frozenset[str] = TS_JS_OVERLAY_EXTENSIONS | PY_OVERLAY_EXTENSIONS


def _purge_pycache_for_py_file(target: Path) -> None:
    if target.suffix.lower() != ".py":
        return
    pycache_dir = target.parent / "__pycache__"
    if not pycache_dir.is_dir():
        return
    prefix = f"{target.stem}."
    try:
        for child in pycache_dir.iterdir():
            if child.name.startswith(prefix) and child.suffix == ".pyc":
                try:
                    child.unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            pycache_dir.rmdir()
        except OSError:
            pass
    except OSError:
        pass


@dataclass(frozen=True)
class TSRCUMaterializationResult:
    """Outcome of materializing unowned peer TS/JS RCU overlays into a worktree."""

    generation: int
    materialized_paths: tuple[str, ...]
    skipped_owned_paths: tuple[str, ...]
    receipt_path: Path | None


def _ts_materialization_dir(store: RCUOverlayStore, worktree: Path) -> Path:
    wt_hash = hashlib.sha256(str(worktree.resolve()).encode("utf-8")).hexdigest()[:24]
    return store.rcu_dir / "materialized" / wt_hash


def materialize_ts_rcu_overlays(
    worktree: Path | str,
    *,
    store: RCUOverlayStore,
    agent_id: str,
    owned_paths: Iterable[str] | None = None,
    trust_owned_paths: bool = False,
    seed_paths: Iterable[str] | None = None,
    scope_to_import_cone: bool = True,
    generation: int | None = None,
    extensions: frozenset[str] = TS_JS_OVERLAY_EXTENSIONS,
) -> TSRCUMaterializationResult:
    """Materialize unowned peer-published RCU overlays inside ``worktree``.

    When ``scope_to_import_cone=True`` (default), overlays are scoped strictly to the forward
    import closure of the worker's owned edits and explicit ``seed_paths`` so unrelated peer
    edits cannot contaminate test runs; if both are empty, no peer overlays are materialized.

    Backups and restoration receipts live under ``store.rcu_dir/materialized/<hash>/``
    so the worktree and its git metadata stay completely unpolluted. Call
    :func:`restore_ts_rcu_overlays` after ``tsc`` / ``vitest`` / ``bun test`` / ``jest`` / ``pytest``
    finishes to restore the worktree to its exact pre-verification state.
    """
    root = Path(worktree).resolve()
    # Always restore any stale materialization receipt first so backups capture true originals.
    restore_ts_rcu_overlays(root, store=store)

    pinned = store.pin_generation(generation)
    if pinned is None or not pinned.files:
        return TSRCUMaterializationResult(0, (), (), None)

    candidate_peer_paths = [
        rel
        for rel, entry in sorted(pinned.files.items())
        if not entry.deleted
        and entry.agent_id != agent_id
        and PurePosixPath(rel).suffix.lower() in extensions
    ]
    if not candidate_peer_paths:
        return TSRCUMaterializationResult(pinned.generation, (), (), None)

    if trust_owned_paths and owned_paths is not None:
        owned = set(caller_owned_paths(root, pathspecs=candidate_peer_paths))
    else:
        owned = set(caller_owned_paths(root))
    if owned_paths is not None:
        for p in owned_paths:
            norm = _normalize_rel_path(str(p))
            if norm:
                owned.add(norm)

    allowed_paths: set[str] | None = None
    if scope_to_import_cone:
        allowed_paths = set()
        eff_seeds: list[str] = []
        seen_seeds: set[str] = set()
        for raw_s in (*(seed_paths or ()), *sorted(owned)):
            norm_s = _normalize_rel_path(str(raw_s))
            if norm_s and norm_s not in seen_seeds:
                seen_seeds.add(norm_s)
                eff_seeds.append(norm_s)
        if eff_seeds:
            plan = resolve_unowned_imported_dependencies(
                root,
                pinned=pinned,
                agent_id=agent_id,
                seed_paths=eff_seeds,
                owned_paths=frozenset(owned),
            )
            allowed_paths = set(plan.overlaid_files.keys())
            # Also allow explicitly targeted unowned seed files (e.g. a peer-modified test file)
            # so pytest/vitest runs against the peer's updated assertions rather than a stale copy.
            for raw_s in seed_paths or ():
                norm_s = _normalize_rel_path(str(raw_s))
                if norm_s and norm_s not in owned:
                    allowed_paths.add(norm_s)

    mat_dir = _ts_materialization_dir(store, root)
    backup_dir = mat_dir / "backups"
    entries: list[dict[str, Any]] = []
    materialized: list[str] = []
    skipped_owned: list[str] = []
    created_dirs: list[str] = []
    seen_created_dirs: set[str] = set()

    def _rollback_partial() -> None:
        for ent in reversed(entries):
            rel_p = str(ent.get("rel") or "")
            if not rel_p:
                continue
            tgt = (root / rel_p).resolve()
            try:
                tgt.relative_to(root)
            except ValueError:
                continue
            if ent.get("existed"):
                bpath = backup_dir / str(ent.get("orig_sha") or "")
                if bpath.is_file():
                    try:
                        tgt.write_bytes(bpath.read_bytes())
                    except OSError:
                        pass
            else:
                try:
                    if tgt.is_file():
                        tgt.unlink()
                except OSError:
                    pass
        for rel_dir in reversed(created_dirs):
            dpath = (root / rel_dir).resolve()
            try:
                dpath.relative_to(root)
                if dpath.is_dir():
                    dpath.rmdir()
            except (OSError, ValueError):
                pass

    try:
        for rel, entry in sorted(pinned.files.items()):
            if entry.deleted or entry.agent_id == agent_id:
                continue
            suffix = PurePosixPath(rel).suffix.lower()
            if suffix not in extensions:
                continue
            if rel in owned:
                skipped_owned.append(rel)
                continue
            if allowed_paths is not None and rel not in allowed_paths:
                continue
            src_path = pinned.file_path(rel)
            if src_path is None or not src_path.is_file():
                continue
            target = (root / rel).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                continue
            if target.is_symlink():
                continue
            try:
                overlay_bytes = src_path.read_bytes()
            except OSError:
                continue
            overlay_sha = hashlib.sha256(overlay_bytes).hexdigest()

            existed = target.is_file()
            orig_sha = ""
            if existed:
                try:
                    orig_bytes = target.read_bytes()
                except OSError:
                    continue
                if orig_bytes == overlay_bytes:
                    continue
                orig_sha = hashlib.sha256(orig_bytes).hexdigest()
                backup_dir.mkdir(parents=True, exist_ok=True)
                bfile = backup_dir / orig_sha
                if not bfile.is_file():
                    bfile.write_bytes(orig_bytes)
            else:
                # Track any new parent directories we create so restore can prune empty dirs cleanly.
                missing_parents: list[Path] = []
                cur = target.parent
                while cur != root and not cur.exists():
                    missing_parents.append(cur)
                    cur = cur.parent
                for mp in reversed(missing_parents):
                    rel_dir = mp.relative_to(root).as_posix()
                    if rel_dir not in seen_created_dirs:
                        seen_created_dirs.add(rel_dir)
                        created_dirs.append(rel_dir)
                target.parent.mkdir(parents=True, exist_ok=True)

            target.write_bytes(overlay_bytes)
            _purge_pycache_for_py_file(target)
            entries.append({
                "rel": rel,
                "existed": existed,
                "orig_sha": orig_sha,
                "overlay_sha": overlay_sha,
            })
            materialized.append(rel)

        if not entries:
            return TSRCUMaterializationResult(
                pinned.generation,
                (),
                tuple(skipped_owned),
                None,
            )

        receipt_path = mat_dir / "receipt.json"
        _atomic_write_json(
            receipt_path,
            {
                "version": 1,
                "worktree": str(root),
                "agent_id": agent_id,
                "generation": pinned.generation,
                "entries": entries,
                "created_dirs": created_dirs,
            },
            mode=0o600,
        )
    except Exception:
        _rollback_partial()
        raise
    return TSRCUMaterializationResult(
        generation=pinned.generation,
        materialized_paths=tuple(materialized),
        skipped_owned_paths=tuple(skipped_owned),
        receipt_path=receipt_path,
    )


def restore_ts_rcu_overlays(
    worktree: Path | str,
    *,
    store: RCUOverlayStore,
) -> list[str]:
    """Restore any peer TS/JS RCU overlay files previously materialized into ``worktree``."""
    root = Path(worktree).resolve()
    mat_dir = _ts_materialization_dir(store, root)
    receipt_path = mat_dir / "receipt.json"
    data = _read_json_safe(receipt_path)
    if not data:
        return []

    backup_dir = mat_dir / "backups"
    restored: list[str] = []
    entries = data.get("entries") if isinstance(data.get("entries"), list) else []
    for item in entries:
        if not isinstance(item, dict):
            continue
        rel = _normalize_rel_path(str(item.get("rel") or ""))
        if not rel:
            continue
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            continue
        overlay_sha = str(item.get("overlay_sha") or "")
        if target.is_file() and not target.is_symlink():
            try:
                cur_sha = hashlib.sha256(target.read_bytes()).hexdigest()
            except OSError:
                continue
            # Never clobber a file if the worker itself edited it after materialization.
            if overlay_sha and cur_sha != overlay_sha:
                continue
        if item.get("existed"):
            orig_sha = str(item.get("orig_sha") or "")
            bfile = backup_dir / orig_sha if orig_sha else None
            if bfile is not None and bfile.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(bfile.read_bytes())
                _purge_pycache_for_py_file(target)
                restored.append(rel)
        else:
            try:
                if target.is_file() and not target.is_symlink():
                    target.unlink()
                    _purge_pycache_for_py_file(target)
                    restored.append(rel)
            except OSError:
                pass

    created_dirs = data.get("created_dirs") if isinstance(data.get("created_dirs"), list) else []
    for rel_dir in reversed(created_dirs):
        norm_dir = _normalize_rel_path(str(rel_dir))
        if not norm_dir:
            continue
        dpath = (root / norm_dir).resolve()
        try:
            dpath.relative_to(root)
        except ValueError:
            continue
        try:
            dpath.rmdir()
        except OSError:
            pass

    try:
        receipt_path.unlink(missing_ok=True)
    except OSError:
        pass
    shutil.rmtree(backup_dir, ignore_errors=True)
    try:
        mat_dir.rmdir()
    except OSError:
        pass
    return restored


@contextmanager
def ts_rcu_overlay_context(
    worktree: Path | str,
    *,
    store: RCUOverlayStore,
    agent_id: str,
    owned_paths: Iterable[str] | None = None,
    seed_paths: Iterable[str] | None = None,
    scope_to_import_cone: bool = True,
    generation: int | None = None,
    extensions: frozenset[str] = TS_JS_OVERLAY_EXTENSIONS,
) -> Iterator[TSRCUMaterializationResult]:
    """Context manager that materializes peer RCU overlays and always restores them on exit."""
    res = materialize_ts_rcu_overlays(
        worktree,
        store=store,
        agent_id=agent_id,
        owned_paths=owned_paths,
        seed_paths=seed_paths,
        scope_to_import_cone=scope_to_import_cone,
        generation=generation,
        extensions=extensions,
    )
    try:
        yield res
    finally:
        restore_ts_rcu_overlays(worktree, store=store)


# ---------------------------------------------------------------------------
# Wire-native diskless RCU overlay delta sync (Cloudflare DO / swarm.keeno.dev)
# ---------------------------------------------------------------------------


def build_rcu_delta_payload(
    worktree: Path | str,
    *,
    agent_id: str,
    trigger: Literal["test_green", "commit_verified"] = "test_green",
    paths: Sequence[str] | None = None,
    base_sha: str | None = None,
    board_id: str | None = None,
    include_base: bool = True,
) -> dict[str, Any]:
    """Build a JSON-serializable wire delta push payload from a local git worktree.

    Requires zero shared filesystem or ``<git-common-dir>`` on the server: file bytes
    and optional base-commit bytes are base64-encoded with SHA-256 checksums so a
    diskless remote coordinator (``cloud_board_server`` or Cloudflare Durable Object at
    ``swarm.keeno.dev``) can verify, 3-way merge, and serve incremental deltas over HTTP.
    """
    if trigger not in _VALID_TRIGGERS:
        raise ValueError(f"unsupported RCU publish trigger: {trigger!r}")
    eff_agent = str(agent_id or "").strip()
    if not eff_agent:
        raise ValueError("agent_id must be a non-empty string")
    root = Path(worktree).resolve()
    rel_paths = (
        sorted({p for raw in paths if _is_publishable_rel_path(p := _normalize_rel_path(raw))})
        if paths is not None
        else collect_worktree_modified_paths(root, trigger=trigger, base_sha=base_sha)
    )
    eff_base_sha = (base_sha or "").strip() or _resolve_episode_base_sha(root, trigger=trigger)

    files_out: list[dict[str, Any]] = []
    total_bytes = 0
    for rel_posix in rel_paths:
        if len(files_out) >= RCU_WIRE_MAX_FILES_PER_PUSH:
            raise ValueError(
                f"RCU delta push exceeds max files per push ({RCU_WIRE_MAX_FILES_PER_PUSH}); "
                "pass explicit paths=[...] chunks instead of truncating"
            )
        raw: bytes | None = None
        found = False
        if trigger == "commit_verified":
            try:
                proc = subprocess.run(
                    ["git", "show", f"HEAD:{rel_posix}"],
                    cwd=str(root),
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                proc = None
            if proc is not None and proc.returncode == 0:
                raw = proc.stdout
                found = True
            elif proc is not None:
                raw = None
                found = True
        else:
            src = root / rel_posix
            if src.is_symlink():
                try:
                    resolved = src.resolve(strict=True)
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
            if src.is_file():
                try:
                    raw = src.read_bytes()
                    found = True
                except OSError:
                    continue
            elif not src.exists():
                raw = None
                found = True
        if not found:
            continue

        entry: dict[str, Any] = {"path": rel_posix}
        if raw is None:
            entry["deleted"] = True
            entry["content_b64"] = None
            entry["sha256"] = ""
            entry["size"] = 0
        else:
            if len(raw) > RCU_WIRE_MAX_FILE_BYTES:
                raise ValueError(f"RCU delta file exceeds max size ({RCU_WIRE_MAX_FILE_BYTES} bytes): {rel_posix!r}")
            total_bytes += len(raw)
            if total_bytes > RCU_WIRE_MAX_BATCH_BYTES:
                raise ValueError(f"RCU delta batch exceeds max size ({RCU_WIRE_MAX_BATCH_BYTES} bytes)")
            digest = hashlib.sha256(raw).hexdigest()
            entry["deleted"] = False
            entry["content_b64"] = base64.b64encode(raw).decode("ascii")
            entry["sha256"] = digest
            entry["size"] = len(raw)

        if include_base:
            base_exists = _base_file_exists(root, rel_posix, base_sha=eff_base_sha, trigger=trigger)
            entry["base_exists"] = base_exists
            if base_exists:
                base_raw = _read_base_file_bytes(root, rel_posix, base_sha=eff_base_sha, trigger=trigger)
                if len(base_raw) > RCU_WIRE_MAX_FILE_BYTES:
                    raise ValueError(f"RCU delta base file exceeds max size ({RCU_WIRE_MAX_FILE_BYTES} bytes): {rel_posix!r}")
                total_bytes += len(base_raw)
                if total_bytes > RCU_WIRE_MAX_BATCH_BYTES:
                    raise ValueError(f"RCU delta batch (including base files) exceeds max size ({RCU_WIRE_MAX_BATCH_BYTES} bytes)")
                entry["base_content_b64"] = base64.b64encode(base_raw).decode("ascii")
                entry["base_sha256"] = hashlib.sha256(base_raw).hexdigest()
            else:
                entry["base_content_b64"] = ""
                entry["base_sha256"] = hashlib.sha256(b"").hexdigest()
        files_out.append(entry)

    payload: dict[str, Any] = {
        "agent_id": eff_agent,
        "trigger": trigger,
        "base_sha": eff_base_sha,
        "files": files_out,
    }
    if board_id:
        payload["board_id"] = str(board_id).strip()
    return payload


class DisklessRCUOverlayStore:
    """In-memory, zero-disk RCU overlay delta store for wire-native cloud boards.

    Decouples RCU overlay publication, multi-peer 3-way merge, retraction, and
    incremental ``since_generation`` delta sync from any shared local
    ``<git-common-dir>``. State is 100% JSON-serializable via ``export_state()`` /
    ``from_state()`` for Cloudflare Durable Object storage parity (``swarm.keeno.dev``).
    """

    def __init__(self, board_id: str = "default", *, max_history: int = 128) -> None:
        self.board_id = str(board_id or "default").strip() or "default"
        self._max_history = max(4, int(max_history))
        self._lock = threading.RLock()
        self._store_epoch: str = secrets.token_hex(8)
        self._generation: int = 0
        self._base_sha: str = ""
        self._published_at: float = 0.0
        self._publisher_agent_id: str = ""
        self._trigger: str = ""
        self._files: dict[str, dict[str, Any]] = {}
        self._history: dict[int, dict[str, dict[str, Any]]] = {}
        self._blobs: dict[str, bytes] = {}
        self._base_blobs: dict[str, bytes] = {}

    @property
    def store_epoch(self) -> str:
        with self._lock:
            return self._store_epoch

    @property
    def latest_generation(self) -> int:
        with self._lock:
            return self._generation

    @staticmethod
    def _prev_contributors(prev_entry: Mapping[str, Any] | None) -> list[tuple[str, str]]:
        return RCUOverlayStore._prev_contributors(prev_entry)

    def _gc_unreferenced_blobs(self) -> None:
        referenced_blobs: set[str] = set()
        referenced_base_blobs: set[str] = set()

        def _collect(files_map: Mapping[str, Mapping[str, Any]]) -> None:
            for meta in files_map.values():
                if not isinstance(meta, Mapping):
                    continue
                sha = str(meta.get("sha256") or "")
                if sha:
                    referenced_blobs.add(sha)
                bsha = str(meta.get("base_sha256") or "")
                if bsha:
                    referenced_base_blobs.add(bsha)
                contribs = meta.get("contributors")
                if isinstance(contribs, list):
                    for item in contribs:
                        if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1]:
                            referenced_blobs.add(str(item[1]))

        _collect(self._files)
        for snap in self._history.values():
            _collect(snap)
        for sha in list(self._blobs.keys()):
            if sha not in referenced_blobs:
                self._blobs.pop(sha, None)
        for bsha in list(self._base_blobs.keys()):
            if bsha not in referenced_base_blobs:
                self._base_blobs.pop(bsha, None)

    def _record_history(self, gen: int) -> None:
        self._history[gen] = {k: dict(v) for k, v in self._files.items()}
        if len(self._history) > self._max_history:
            for old_gen in sorted(self._history.keys())[: len(self._history) - self._max_history]:
                self._history.pop(old_gen, None)
        self._gc_unreferenced_blobs()

    def get_file_bytes(self, rel_posix: str, *, generation: int | None = None) -> bytes | None:
        norm = _normalize_rel_path(rel_posix)
        with self._lock:
            files_map = self._files if generation is None else self._history.get(int(generation))
            if not isinstance(files_map, Mapping):
                return None
            meta = files_map.get(norm)
            if not isinstance(meta, Mapping) or bool(meta.get("deleted", False)):
                return None
            sha = str(meta.get("sha256") or "")
            return self._blobs.get(sha)

    def push_delta(
        self,
        *,
        agent_id: str,
        files: Sequence[Mapping[str, Any]],
        trigger: Literal["test_green", "commit_verified"] = "test_green",
        base_sha: str = "",
    ) -> dict[str, Any]:
        """Ingest a client-pushed wire delta, 3-way merging multi-peer edits in memory."""
        t0 = time.monotonic()
        if trigger not in _VALID_TRIGGERS:
            raise ValueError(f"unsupported RCU publish trigger: {trigger!r}")
        eff_agent = str(agent_id or "").strip()
        if not eff_agent:
            raise ValueError("agent_id must be a non-empty string")
        if not isinstance(files, (list, tuple)):
            raise ValueError("files must be a list of delta file objects")
        if len(files) > RCU_WIRE_MAX_FILES_PER_PUSH:
            raise ValueError(f"too many files in one RCU delta push (max {RCU_WIRE_MAX_FILES_PER_PUSH})")

        # Decode and validate all payloads before acquiring the store lock.
        parsed: dict[str, dict[str, Any]] = {}
        total_bytes = 0
        for item in files:
            if not isinstance(item, Mapping):
                raise ValueError("each file entry must be an object")
            rel_posix = _normalize_rel_path(str(item.get("path") or ""))
            if not _is_publishable_rel_path(rel_posix):
                raise ValueError(f"unsafe or unpublishable RCU path: {rel_posix!r}")
            deleted = bool(item.get("deleted", False))
            if deleted:
                raw: bytes | None = None
                digest = ""
                size = 0
            else:
                b64 = item.get("content_b64")
                if not isinstance(b64, str):
                    raise ValueError(f"missing content_b64 for non-deleted path: {rel_posix!r}")
                try:
                    raw = base64.b64decode(b64.encode("ascii"), validate=True)
                except Exception as exc:
                    raise ValueError(f"invalid base64 content for path: {rel_posix!r}") from exc
                if len(raw) > RCU_WIRE_MAX_FILE_BYTES:
                    raise ValueError(f"file exceeds max size ({RCU_WIRE_MAX_FILE_BYTES} bytes): {rel_posix!r}")
                total_bytes += len(raw)
                if total_bytes > RCU_WIRE_MAX_BATCH_BYTES:
                    raise ValueError(f"delta batch exceeds max size ({RCU_WIRE_MAX_BATCH_BYTES} bytes)")
                digest = hashlib.sha256(raw).hexdigest()
                claimed_sha = str(item.get("sha256") or "").strip().lower()
                if claimed_sha and claimed_sha != digest:
                    raise ValueError(f"sha256 mismatch for path {rel_posix!r}: {claimed_sha} != {digest}")
                size = len(raw)

            base_raw: bytes | None = None
            base_sha256 = str(item.get("base_sha256") or "").strip().lower()
            base_exists_raw = item.get("base_exists")
            base_exists: bool | None = bool(base_exists_raw) if base_exists_raw is not None else None
            if "base_content_b64" in item and item.get("base_content_b64") is not None:
                bb64 = item.get("base_content_b64")
                if not isinstance(bb64, str):
                    raise ValueError(f"invalid base_content_b64 for path: {rel_posix!r}")
                try:
                    base_raw = base64.b64decode(bb64.encode("ascii"), validate=True) if bb64 else b""
                except Exception as exc:
                    raise ValueError(f"invalid base64 base_content_b64 for path: {rel_posix!r}") from exc
                if len(base_raw) > RCU_WIRE_MAX_FILE_BYTES:
                    raise ValueError(f"base file exceeds max size: {rel_posix!r}")
                total_bytes += len(base_raw)
                if total_bytes > RCU_WIRE_MAX_BATCH_BYTES:
                    raise ValueError(f"delta batch (including base files) exceeds max size ({RCU_WIRE_MAX_BATCH_BYTES} bytes)")
                calc_base_sha = hashlib.sha256(base_raw).hexdigest()
                if base_sha256 and base_sha256 != calc_base_sha:
                    raise ValueError(f"base_sha256 mismatch for path {rel_posix!r}")
                base_sha256 = calc_base_sha
                if base_exists is None:
                    base_exists = len(base_raw) > 0

            parsed[rel_posix] = {
                "raw": raw,
                "digest": digest,
                "size": size,
                "deleted": deleted,
                "base_raw": base_raw,
                "base_sha256": base_sha256,
                "base_exists": base_exists,
            }

        if not parsed:
            with self._lock:
                cur_gen = self._generation
                cur_base = self._base_sha
            return {
                "ok": True,
                "board_id": self.board_id,
                "published": False,
                "generation": cur_gen,
                "published_paths": [],
                "trigger": trigger,
                "base_sha": cur_base,
                "latency_ms": round((time.monotonic() - t0) * 1000.0, 3),
            }

        with self._lock:
            eff_base_sha = str(base_sha or "").strip() or self._base_sha
            if eff_base_sha and not self._base_sha:
                self._base_sha = eff_base_sha

            # Deduplicate identical re-pushes from the same agent.
            changed = False
            for rel_posix, pdata in parsed.items():
                prev_entry = self._files.get(rel_posix)
                prev_contribs = self._prev_contributors(prev_entry)
                prev_by_agent = dict(prev_contribs)
                if pdata["deleted"]:
                    base_existed = (
                        pdata["base_exists"]
                        if pdata["base_exists"] is not None
                        else (not bool(prev_entry.get("is_new_file", False)) if isinstance(prev_entry, dict) else True)
                    )
                    if not isinstance(prev_entry, dict) or (
                        not bool(prev_entry.get("deleted", False))
                        and (eff_agent in prev_by_agent or base_existed)
                    ):
                        changed = True
                        break
                else:
                    if (
                        not isinstance(prev_entry, dict)
                        or bool(prev_entry.get("deleted", False))
                        or prev_by_agent.get(eff_agent) != pdata["digest"]
                    ):
                        changed = True
                        break

            if not changed:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "published": False,
                    "generation": self._generation,
                    "published_paths": [],
                    "trigger": trigger,
                    "base_sha": self._base_sha,
                    "latency_ms": round((time.monotonic() - t0) * 1000.0, 3),
                }

            next_gen = self._generation + 1
            for rel_posix, pdata in parsed.items():
                prev_entry = self._files.get(rel_posix)
                prev_contribs = self._prev_contributors(prev_entry)
                raw = pdata["raw"]
                digest = pdata["digest"]
                deleted = pdata["deleted"]

                if pdata["base_raw"] is not None and pdata["base_sha256"]:
                    self._base_blobs[pdata["base_sha256"]] = pdata["base_raw"]

                if (
                    not deleted
                    and isinstance(prev_entry, dict)
                    and not bool(prev_entry.get("deleted", False))
                    and dict(prev_contribs).get(eff_agent) == digest
                ):
                    continue

                if deleted:
                    base_existed = (
                        pdata["base_exists"]
                        if pdata["base_exists"] is not None
                        else (not bool(prev_entry.get("is_new_file", False)) if isinstance(prev_entry, dict) else True)
                    )
                    if base_existed:
                        new_contribs: list[tuple[str, str]] = []
                    else:
                        new_contribs = [(aid, sha) for aid, sha in prev_contribs if aid != eff_agent]
                else:
                    assert raw is not None
                    self._blobs[digest] = raw
                    replaced = False
                    new_contribs = []
                    for aid, sha in prev_contribs:
                        if aid == eff_agent:
                            new_contribs.append((eff_agent, digest))
                            replaced = True
                        else:
                            new_contribs.append((aid, sha))
                    if not replaced:
                        new_contribs.append((eff_agent, digest))

                if not new_contribs:
                    self._files[rel_posix] = {
                        "agent_id": eff_agent,
                        "sha256": "",
                        "size": 0,
                        "deleted": True,
                        "trigger": trigger,
                        "generation": next_gen,
                        "contributors": [],
                    }
                    continue

                prev_base_sha256 = str(prev_entry.get("base_sha256") or "") if isinstance(prev_entry, dict) else ""
                eff_base_blob_sha = pdata["base_sha256"] or prev_base_sha256
                base_bytes = (
                    pdata["base_raw"]
                    if pdata["base_raw"] is not None
                    else self._base_blobs.get(eff_base_blob_sha, b"")
                )
                if pdata["base_exists"] is not None:
                    is_new_file = not pdata["base_exists"]
                elif isinstance(prev_entry, dict) and "is_new_file" in prev_entry:
                    is_new_file = bool(prev_entry.get("is_new_file", False))
                else:
                    is_new_file = False

                if len(new_contribs) == 1:
                    only_aid, only_sha = new_contribs[0]
                    final_bytes = raw if (only_aid == eff_agent and raw is not None) else self._blobs.get(only_sha, b"")
                    final_digest = hashlib.sha256(final_bytes).hexdigest()
                    self._blobs[final_digest] = final_bytes
                    entry_meta: dict[str, Any] = {
                        "agent_id": only_aid,
                        "sha256": final_digest,
                        "size": len(final_bytes),
                        "deleted": False,
                        "trigger": trigger,
                        "generation": next_gen,
                        "contributors": [[only_aid, final_digest]],
                        "is_new_file": is_new_file,
                        "merged_peers": False,
                        "merge_conflict": False,
                    }
                    if eff_base_blob_sha:
                        entry_meta["base_sha256"] = eff_base_blob_sha
                    self._files[rel_posix] = entry_meta
                else:
                    peer_entries: list[tuple[str, bytes]] = []
                    dropped_peers: list[str] = []
                    for c_aid, c_sha in new_contribs:
                        blob = self._blobs.get(c_sha)
                        if blob is not None:
                            peer_entries.append((c_aid, blob))
                        else:
                            dropped_peers.append(c_aid)
                    if not peer_entries:
                        final_bytes = raw or b""
                        active_peers = [eff_agent]
                        all_merged_cleanly = False
                        merge_conflict = True
                    else:
                        cur_bytes = peer_entries[0][1]
                        active_peers = [peer_entries[0][0]]
                        all_merged_cleanly = not dropped_peers
                        merge_conflict = False
                        for nxt_aid, nxt_bytes in peer_entries[1:]:
                            merged_bytes, merged_ok = _merge_three_way_in_memory(
                                cur_bytes,
                                base_bytes,
                                nxt_bytes,
                                rel_posix=rel_posix,
                            )
                            if merged_ok:
                                cur_bytes = merged_bytes
                                active_peers.append(nxt_aid)
                            else:
                                merge_conflict = True
                                all_merged_cleanly = False
                                dropped_peers.append(nxt_aid)
                        final_bytes = cur_bytes
                    final_digest = hashlib.sha256(final_bytes).hexdigest()
                    self._blobs[final_digest] = final_bytes
                    owner_aid = active_peers[-1] if active_peers else eff_agent
                    entry_meta = {
                        "agent_id": owner_aid,
                        "sha256": final_digest,
                        "size": len(final_bytes),
                        "deleted": False,
                        "trigger": trigger,
                        "generation": next_gen,
                        "contributors": [[aid, sha] for aid, sha in new_contribs],
                        "is_new_file": is_new_file,
                        "merged_peers": len(active_peers) > 1 and all_merged_cleanly,
                        "merge_conflict": merge_conflict,
                    }
                    if dropped_peers:
                        entry_meta["dropped_peers"] = dropped_peers
                    if eff_base_blob_sha:
                        entry_meta["base_sha256"] = eff_base_blob_sha
                    self._files[rel_posix] = entry_meta

            self._generation = next_gen
            self._published_at = time.time()
            self._publisher_agent_id = eff_agent
            self._trigger = trigger
            self._record_history(next_gen)
            return {
                "ok": True,
                "board_id": self.board_id,
                "published": True,
                "generation": next_gen,
                "published_paths": sorted(parsed.keys()),
                "trigger": trigger,
                "base_sha": self._base_sha,
                "latency_ms": round((time.monotonic() - t0) * 1000.0, 3),
            }

    def retract_delta(
        self,
        *,
        agent_id: str,
        paths: Sequence[str] | None = None,
        trigger: Literal["test_green", "commit_verified"] = "test_green",
    ) -> dict[str, Any]:
        """Remove ``agent_id``'s contribution from diskless RCU paths, re-merging surviving peers."""
        t0 = time.monotonic()
        if trigger not in _VALID_TRIGGERS:
            raise ValueError(f"unsupported RCU publish trigger: {trigger!r}")
        eff_agent = str(agent_id or "").strip()
        if not eff_agent:
            raise ValueError("agent_id must be a non-empty string")
        with self._lock:
            if paths is None:
                rel_paths = sorted(self._files.keys())
            else:
                rel_paths = sorted({p for raw in paths if _is_publishable_rel_path(p := _normalize_rel_path(raw))})
            if not rel_paths or self._generation <= 0:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "published": False,
                    "generation": self._generation,
                    "published_paths": [],
                    "trigger": trigger,
                    "base_sha": self._base_sha,
                    "latency_ms": round((time.monotonic() - t0) * 1000.0, 3),
                }
            retracted_paths: list[str] = []
            removed: set[str] = set()
            recomputed: dict[str, dict[str, Any]] = {}
            next_gen = self._generation + 1

            for rel_posix in rel_paths:
                prev_entry = self._files.get(rel_posix)
                if not isinstance(prev_entry, dict) or bool(prev_entry.get("deleted", False)):
                    continue
                prev_contribs = self._prev_contributors(prev_entry)
                if not any(aid == eff_agent for aid, _ in prev_contribs):
                    continue
                remaining = [(aid, sha) for aid, sha in prev_contribs if aid != eff_agent]
                if not remaining:
                    removed.add(rel_posix)
                    retracted_paths.append(rel_posix)
                    continue
                is_new_file = bool(prev_entry.get("is_new_file", False))
                prev_base_sha256 = str(prev_entry.get("base_sha256") or "")
                if len(remaining) == 1:
                    only_aid, only_sha = remaining[0]
                    only_blob = self._blobs.get(only_sha)
                    if only_blob is None:
                        continue
                    final_digest = hashlib.sha256(only_blob).hexdigest()
                    self._blobs[final_digest] = only_blob
                    meta: dict[str, Any] = {
                        "agent_id": only_aid,
                        "sha256": final_digest,
                        "size": len(only_blob),
                        "deleted": False,
                        "trigger": trigger,
                        "generation": next_gen,
                        "contributors": [[only_aid, final_digest]],
                        "is_new_file": is_new_file,
                        "merged_peers": False,
                        "merge_conflict": False,
                    }
                    if prev_base_sha256:
                        meta["base_sha256"] = prev_base_sha256
                    recomputed[rel_posix] = meta
                    retracted_paths.append(rel_posix)
                    continue

                peer_entries: list[tuple[str, bytes]] = []
                dropped_peers: list[str] = []
                for c_aid, c_sha in remaining:
                    blob = self._blobs.get(c_sha)
                    if blob is not None:
                        peer_entries.append((c_aid, blob))
                    else:
                        dropped_peers.append(c_aid)
                if not peer_entries:
                    continue
                base_bytes = self._base_blobs.get(prev_base_sha256, b"")
                cur_bytes = peer_entries[0][1]
                active_peers = [peer_entries[0][0]]
                all_merged_cleanly = not dropped_peers
                merge_conflict = False
                for nxt_aid, nxt_bytes in peer_entries[1:]:
                    merged_bytes, merged_ok = _merge_three_way_in_memory(
                        cur_bytes,
                        base_bytes,
                        nxt_bytes,
                        rel_posix=rel_posix,
                    )
                    if merged_ok:
                        cur_bytes = merged_bytes
                        active_peers.append(nxt_aid)
                    else:
                        merge_conflict = True
                        all_merged_cleanly = False
                        dropped_peers.append(nxt_aid)
                final_digest = hashlib.sha256(cur_bytes).hexdigest()
                self._blobs[final_digest] = cur_bytes
                meta = {
                    "agent_id": active_peers[-1] if active_peers else remaining[-1][0],
                    "sha256": final_digest,
                    "size": len(cur_bytes),
                    "deleted": False,
                    "trigger": trigger,
                    "generation": next_gen,
                    "contributors": [[aid, sha] for aid, sha in remaining],
                    "is_new_file": is_new_file,
                    "merged_peers": len(active_peers) > 1 and all_merged_cleanly,
                    "merge_conflict": merge_conflict,
                }
                if dropped_peers:
                    meta["dropped_peers"] = dropped_peers
                if prev_base_sha256:
                    meta["base_sha256"] = prev_base_sha256
                recomputed[rel_posix] = meta
                retracted_paths.append(rel_posix)

            if not retracted_paths:
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "published": False,
                    "generation": self._generation,
                    "published_paths": [],
                    "trigger": trigger,
                    "base_sha": self._base_sha,
                    "latency_ms": round((time.monotonic() - t0) * 1000.0, 3),
                }

            for rel_posix in removed:
                self._files.pop(rel_posix, None)
            for rel_posix, meta in recomputed.items():
                self._files[rel_posix] = meta
            self._generation = next_gen
            self._published_at = time.time()
            self._publisher_agent_id = eff_agent
            self._trigger = trigger
            self._record_history(next_gen)
            return {
                "ok": True,
                "board_id": self.board_id,
                "published": True,
                "generation": next_gen,
                "published_paths": sorted(retracted_paths),
                "trigger": trigger,
                "base_sha": self._base_sha,
                "latency_ms": round((time.monotonic() - t0) * 1000.0, 3),
            }

    def pull_delta(
        self,
        *,
        since_generation: int = 0,
        since_epoch: str | None = None,
        include_content: bool = True,
        paths: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Return an incremental wire delta from ``since_generation`` to ``latest_generation``."""
        since_gen = max(0, int(since_generation or 0))
        req_epoch = str(since_epoch or "").strip()
        path_filter: set[str] | None = None
        if paths is not None:
            path_filter = {_normalize_rel_path(p) for p in paths if _normalize_rel_path(p)}
        filtered = path_filter is not None

        with self._lock:
            cur_gen = self._generation
            epoch_mismatch = bool(req_epoch and req_epoch != self._store_epoch)
            server_reset = epoch_mismatch or (since_gen > cur_gen)

            if not server_reset and (cur_gen <= 0 or since_gen >= cur_gen):
                return {
                    "ok": True,
                    "board_id": self.board_id,
                    "store_epoch": self._store_epoch,
                    "generation": cur_gen,
                    "since_generation": since_gen,
                    "base_sha": self._base_sha,
                    "published_at": self._published_at,
                    "publisher_agent_id": self._publisher_agent_id,
                    "trigger": self._trigger,
                    "changed": False,
                    "full_sync": False,
                    "filtered": filtered,
                    "files": [],
                    "removed_paths": [],
                }

            prev_snapshot = None if server_reset else (self._history.get(since_gen) if since_gen > 0 else None)
            full_sync = server_reset or prev_snapshot is None

            files_out: list[dict[str, Any]] = []
            for rel_posix in sorted(self._files.keys()):
                if path_filter is not None and rel_posix not in path_filter:
                    continue
                meta = self._files[rel_posix]
                if not full_sync and prev_snapshot is not None:
                    old_meta = prev_snapshot.get(rel_posix)
                    if old_meta == meta:
                        continue
                entry = dict(meta)
                entry["path"] = rel_posix
                if not bool(meta.get("deleted", False)) and include_content:
                    raw = self._blobs.get(str(meta.get("sha256") or ""), b"")
                    entry["content_b64"] = base64.b64encode(raw).decode("ascii")
                else:
                    entry["content_b64"] = None
                files_out.append(entry)

            removed_paths: list[str] = []
            if not full_sync and prev_snapshot is not None:
                for rel_posix in sorted(prev_snapshot.keys()):
                    if path_filter is not None and rel_posix not in path_filter:
                        continue
                    if rel_posix not in self._files:
                        removed_paths.append(rel_posix)

            return {
                "ok": True,
                "board_id": self.board_id,
                "store_epoch": self._store_epoch,
                "generation": cur_gen,
                "since_generation": since_gen,
                "base_sha": self._base_sha,
                "published_at": self._published_at,
                "publisher_agent_id": self._publisher_agent_id,
                "trigger": self._trigger,
                "changed": bool(files_out or removed_paths or full_sync),
                "full_sync": full_sync,
                "filtered": filtered,
                "files": files_out,
                "removed_paths": removed_paths,
            }

    def export_state(self) -> dict[str, Any]:
        """Serialize complete store state to pure JSON for Durable Object persistence."""
        with self._lock:
            return {
                "version": 1,
                "board_id": self.board_id,
                "store_epoch": self._store_epoch,
                "generation": self._generation,
                "base_sha": self._base_sha,
                "published_at": self._published_at,
                "publisher_agent_id": self._publisher_agent_id,
                "trigger": self._trigger,
                "files": {k: dict(v) for k, v in self._files.items()},
                "history": {str(g): {k: dict(v) for k, v in snap.items()} for g, snap in self._history.items()},
                "blobs": {sha: base64.b64encode(raw).decode("ascii") for sha, raw in self._blobs.items()},
                "base_blobs": {sha: base64.b64encode(raw).decode("ascii") for sha, raw in self._base_blobs.items()},
            }

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> DisklessRCUOverlayStore:
        """Restore a ``DisklessRCUOverlayStore`` from a JSON snapshot produced by ``export_state()``."""
        store = cls(board_id=str(state.get("board_id") or "default"))
        raw_epoch = str(state.get("store_epoch") or "").strip()
        if raw_epoch:
            store._store_epoch = raw_epoch
        store._generation = max(0, int(state.get("generation") or 0))
        store._base_sha = str(state.get("base_sha") or "")
        store._published_at = float(state.get("published_at") or 0.0)
        store._publisher_agent_id = str(state.get("publisher_agent_id") or "")
        store._trigger = str(state.get("trigger") or "")
        raw_files = state.get("files")
        if isinstance(raw_files, Mapping):
            store._files = {str(k): dict(v) for k, v in raw_files.items() if isinstance(v, Mapping)}
        raw_hist = state.get("history")
        if isinstance(raw_hist, Mapping):
            for g_str, snap in raw_hist.items():
                if str(g_str).isdigit() and isinstance(snap, Mapping):
                    store._history[int(g_str)] = {str(k): dict(v) for k, v in snap.items() if isinstance(v, Mapping)}
        raw_blobs = state.get("blobs")
        if isinstance(raw_blobs, Mapping):
            for sha, b64 in raw_blobs.items():
                if isinstance(b64, str):
                    store._blobs[str(sha)] = base64.b64decode(b64.encode("ascii"), validate=True)
        raw_base_blobs = state.get("base_blobs")
        if isinstance(raw_base_blobs, Mapping):
            for sha, b64 in raw_base_blobs.items():
                if isinstance(b64, str):
                    store._base_blobs[str(sha)] = base64.b64decode(b64.encode("ascii"), validate=True)
        return store


class RemoteRCUOverlayClient:
    """Stdlib-only HTTP client for wire-native RCU delta sync with ``cloud_board_server`` or ``swarm.keeno.dev``."""

    def __init__(
        self,
        base_url: str,
        *,
        board_id: str = "default",
        token: str | None = None,
        timeout_s: float = 15.0,
        allow_insecure_http: bool = False,
    ) -> None:
        cleaned = str(base_url or "").strip().rstrip("/")
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"invalid RCU server base_url: {base_url!r}")
        if parsed.scheme == "http" and parsed.hostname not in _WIRE_LOOPBACK_HOSTS and not allow_insecure_http:
            raise ValueError(
                f"Refusing non-loopback plain HTTP RCU delta sync ({cleaned}); use https:// or allow_insecure_http=True"
            )
        self.base_url = cleaned
        self.board_id = str(board_id or "default").strip() or "default"
        self.token = token.strip() if isinstance(token, str) and token.strip() else None
        self.timeout_s = max(0.5, float(timeout_s))

    def _headers(self, *, has_body: bool) -> dict[str, str]:
        hdrs = {
            "Accept": "application/json",
            "X-Swarm-Board-Id": self.board_id,
        }
        if has_body:
            hdrs["Content-Type"] = "application/json"
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        return hdrs

    def _request_json(self, method: str, path: str, *, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=self._headers(has_body=data is not None),
            method=method,
        )
        opener = _build_no_redirect_opener()
        with opener.open(req, timeout=self.timeout_s) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            if not isinstance(parsed, dict):
                raise ValueError("expected JSON object response from RCU delta server")
            return parsed

    def push_delta(self, delta_payload: Mapping[str, Any]) -> dict[str, Any]:
        body = dict(delta_payload)
        body.setdefault("board_id", self.board_id)
        return self._request_json("POST", "/rcu/delta/push", body=body)

    def push_worktree(
        self,
        worktree: Path | str,
        *,
        agent_id: str,
        trigger: Literal["test_green", "commit_verified"] = "test_green",
        paths: Sequence[str] | None = None,
        base_sha: str | None = None,
        include_base: bool = True,
    ) -> dict[str, Any]:
        payload = build_rcu_delta_payload(
            worktree,
            agent_id=agent_id,
            trigger=trigger,
            paths=paths,
            base_sha=base_sha,
            board_id=self.board_id,
            include_base=include_base,
        )
        return self.push_delta(payload)

    def retract(
        self,
        *,
        agent_id: str,
        paths: Sequence[str],
        trigger: Literal["test_green", "commit_verified"] = "test_green",
    ) -> dict[str, Any]:
        return self._request_json(
            "POST",
            "/rcu/delta/retract",
            body={
                "board_id": self.board_id,
                "agent_id": str(agent_id).strip(),
                "paths": list(paths),
                "trigger": trigger,
            },
        )

    def pull_delta(
        self,
        *,
        since_generation: int = 0,
        since_epoch: str | None = None,
        include_content: bool = True,
        paths: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        qs: dict[str, str] = {
            "board_id": self.board_id,
            "since_generation": str(max(0, int(since_generation))),
            "include_content": "true" if include_content else "false",
        }
        if since_epoch:
            qs["since_epoch"] = str(since_epoch).strip()
        if paths is not None:
            qs["paths"] = ",".join(_normalize_rel_path(p) for p in paths if _normalize_rel_path(p))
        return self._request_json("GET", f"/rcu/delta?{urllib.parse.urlencode(qs)}")

    def sync_to_local(
        self,
        local_store: RCUOverlayStore,
        *,
        paths: Sequence[str] | None = None,
    ) -> RCUPublishResult:
        """Pull incremental wire delta since ``local_store.remote_generation()`` and materialize it locally."""
        since_gen = local_store.remote_generation()
        since_epoch = local_store.remote_store_epoch()
        delta = self.pull_delta(
            since_generation=since_gen,
            since_epoch=since_epoch or None,
            include_content=True,
            paths=paths,
        )
        return local_store.apply_wire_delta(delta)


