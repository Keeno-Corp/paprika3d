"""Dedicated post-commit diff3 merge preparation, per-hunk AST folding, and Hunk-ID resolution.

Separates parallel feature coding from conflict integration:
1. Coding workers focus purely on implementing, testing, and committing their own branch.
2. `start_diff3_merge` integrates branches onto the target branch using
   `git -c merge.conflictStyle=diff3 merge --no-edit` so any conflict exposes
   all three sides (`HEAD`, `base`, and incoming peer branch).
3. `try_ast_disjoint_merge` deterministically folds pure-additive hunks, commutative
   `from mod import ...` unions, and string-list export (`__all__`) unions per-hunk
   (even inside mixed-conflict files), verified by `ast.parse` and `verify_merged_tree`.
4. Any residual semantic hunks are tagged `[HUNK H1..Hn]` for a single-pass resolver
   equipped with `ResolveHunks` (patching by hunk ID without echoing `old_string`).
"""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import re
import shlex
import subprocess
import textwrap
from typing import Any

from swarm_coordinator.board import DeterministicBoard

_MARKER_START_RE = re.compile(r"^<{7}\s")
_MARKER_BASE_RE = re.compile(r"^\|{7}\s")
_MARKER_SEP_RE = re.compile(r"^={7}$")
_MARKER_END_RE = re.compile(r"^>{7}\s")
_ANY_MARKER_RE = re.compile(r"^(?:<{7}\s|\|{7}\s|>{7}\s)", re.MULTILINE)
_GENERIC_STEMS = frozenset({"__init__", "init", "utils", "util", "base", "types", "main", "core", "common", "helpers", "compat"})
_DOC_EXTS = frozenset({".md", ".rst", ".txt"})
_JS_TS_EXTS = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"})
_RUST_EXTS = frozenset({".rs"})

_JS_EXPORT_STAR_RE = re.compile(
    r"^\s*export\s+(?P<is_type>type\s+)?\*(?:\s+as\s+(?P<alias>[A-Za-z_$][A-Za-z0-9_$]*))?\s+from\s+(?P<q>['\"])(?P<mod>[^'\"]+)(?P=q)\s*;?\s*$"
)
_JS_EXPORT_FROM_LINE_RE = re.compile(
    r"^\s*export\s+(?P<is_type>type\s+)?\{(?P<body>[^{}]+)\}\s+from\s+(?P<q>['\"])(?P<mod>[^'\"]+)(?P=q)\s*;?\s*$"
)
_JS_EXPORT_BRACE_BLOCK_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<prefix>export\s+(?:type\s+)?)\{(?P<body>[^{}]*)\}(?P<suffix>(?:\s+from\s+['\"][^'\"]+['\"])?\s*;?)\s*$",
    re.DOTALL,
)
_JS_EXPORT_SPEC_RE = re.compile(
    r"^(?P<is_type>type\s+)?(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)(?:\s+as\s+(?P<alias>[A-Za-z_$][A-Za-z0-9_$]*))?$"
)
_RUST_PUB_MOD_RE = re.compile(
    r"^\s*(?P<vis>pub(?:\([^)]+\))?)\s+mod\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*;\s*$"
)


@dataclass(frozen=True)
class ConflictHunk:
    path: str
    start_line: int
    end_line: int
    hunk_id: str = ""
    fingerprint: str = ""


def _hunk_fingerprint(ours: list[str], base: list[str], theirs: list[str], occ: int = 0) -> str:
    payload = "\x00".join(("\n".join(ours), "\n".join(base), "\n".join(theirs), str(occ)))
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:12]


def _git(repo_dir: Path, *args: str, check: bool = False, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
    )


def find_conflict_hunks(
    repo_dir: Path,
    paths: list[str] | None = None,
    *,
    id_by_key: dict[tuple[str, str], str] | None = None,
) -> list[ConflictHunk]:
    """Return 1-indexed `(path, start_line, end_line, hunk_id, fingerprint)` spans for every conflict marker block.

    When `id_by_key` (`{(path, fingerprint): hunk_id}`) is supplied, existing hunks retain their original
    stable `hunk_id` across partial `ResolveHunks` / `Edit` mutations instead of being renumbered.
    """
    if paths is None:
        raw = _git(repo_dir, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
        target_paths = sorted({p.strip() for p in raw if p.strip()})
        # Also catch any modified working-tree files with conflict markers (e.g., after git add)
        for line in _git(repo_dir, "status", "--porcelain").stdout.splitlines():
            if len(line) >= 4:
                rel = line[3:].strip().strip('"')
                if rel and rel not in target_paths:
                    fp_s = repo_dir / rel
                    if fp_s.is_file() and fp_s.stat().st_size <= 1_000_000:
                        if _ANY_MARKER_RE.search(fp_s.read_text(encoding="utf-8", errors="replace")):
                            target_paths.append(rel)
        target_paths = sorted(set(target_paths))
    else:
        target_paths = sorted({p.strip() for p in paths if p and p.strip()})

    hunks: list[ConflictHunk] = []
    used_nums: set[int] = set()
    if id_by_key:
        for existing_id in id_by_key.values():
            m = re.match(r"^H(\d+)$", str(existing_id))
            if m:
                used_nums.add(int(m.group(1)))
    next_hid = (max(used_nums) + 1) if used_nums else 1

    for rel in target_paths:
        fp = repo_dir / rel
        if not fp.is_file() or fp.stat().st_size > 1_000_000:
            continue
        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        occ_counts: dict[str, int] = {}
        cur_start: int | None = None
        for idx, line in enumerate(lines, 1):
            if _MARKER_START_RE.match(line):
                cur_start = idx
            elif _MARKER_END_RE.match(line) and cur_start is not None:
                block_txt = "\n".join(lines[cur_start - 1 : idx])
                parsed = _parse_diff3_blocks(block_txt)
                if parsed and len(parsed) == 1 and parsed[0]["kind"] == "conflict":
                    seg = parsed[0]
                    raw_fp = _hunk_fingerprint(seg["ours"], seg["base"], seg["theirs"], 0)
                    occ = occ_counts.get(raw_fp, 0)
                    occ_counts[raw_fp] = occ + 1
                    fp_hash = _hunk_fingerprint(seg["ours"], seg["base"], seg["theirs"], occ)
                else:
                    fp_hash = hashlib.sha256(block_txt.encode("utf-8", errors="replace")).hexdigest()[:12]
                hid = id_by_key.get((rel, fp_hash)) if id_by_key else None
                if not hid:
                    hid = f"H{next_hid}"
                    next_hid += 1
                hunks.append(ConflictHunk(path=rel, start_line=cur_start, end_line=idx, hunk_id=hid, fingerprint=fp_hash))
                cur_start = None
        if cur_start is not None:
            block_txt = "\n".join(lines[cur_start - 1 :])
            fp_hash = hashlib.sha256(block_txt.encode("utf-8", errors="replace")).hexdigest()[:12]
            hid = id_by_key.get((rel, fp_hash)) if id_by_key else None
            if not hid:
                hid = f"H{next_hid}"
                next_hid += 1
            hunks.append(ConflictHunk(path=rel, start_line=cur_start, end_line=len(lines), hunk_id=hid, fingerprint=fp_hash))
    return hunks


def _git_diff_py_paths(repo_dir: Path, rev_range: str) -> set[str] | None:
    proc = subprocess.run(
        ["git", "diff", "--name-only", "-z", rev_range],
        cwd=str(repo_dir),
        capture_output=True,
        check=False,
        timeout=120.0,
    )
    if proc.returncode != 0:
        return None
    paths: set[str] = set()
    for raw in proc.stdout.split(b"\0"):
        if not raw or not raw.endswith(b".py"):
            continue
        try:
            paths.add(raw.decode("utf-8"))
        except UnicodeDecodeError:
            continue
    return paths


def _find_in_progress_duplicate_symbol_conflicts(
    repo_dir: Path,
    already_bad: set[str],
) -> list[str]:
    """During an active ``git merge --no-commit`` (when ``MERGE_HEAD`` exists), detect Python
    files touched by both ``HEAD`` and ``MERGE_HEAD`` whose merged worktree content silently
    introduces a duplicate function/method/class definition in the same module or class scope."""
    mh_proc = _git(repo_dir, "rev-parse", "--verify", "-q", "MERGE_HEAD")
    if mh_proc.returncode != 0:
        return []
    merge_head = mh_proc.stdout.strip()
    ours_head = _git(repo_dir, "rev-parse", "--verify", "-q", "HEAD").stdout.strip()
    if not merge_head or not ours_head:
        return []
    merge_base = _git(repo_dir, "merge-base", ours_head, merge_head).stdout.strip()
    if not merge_base:
        return []
    ours_delta = _git_diff_py_paths(repo_dir, f"{merge_base}..{ours_head}")
    if not ours_delta:
        return []
    theirs_delta = _git_diff_py_paths(repo_dir, f"{merge_base}..{merge_head}")
    if not theirs_delta:
        return []
    both_touched = sorted(p for p in (ours_delta & theirs_delta) if p not in already_bad)
    if not both_touched:
        return []

    from swarm_coordinator.rcu_overlay import _py_introduces_duplicate_scope_symbol

    dup_paths: list[str] = []
    for rel in both_touched:
        fp = repo_dir / rel
        if not fp.is_file() or fp.stat().st_size > 1_000_000:
            continue
        try:
            merged_src = fp.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        ours_proc = _git(repo_dir, "show", f"{ours_head}:{rel}")
        theirs_proc = _git(repo_dir, "show", f"{merge_head}:{rel}")
        if ours_proc.returncode != 0 or theirs_proc.returncode != 0:
            continue
        ours_src = ours_proc.stdout
        theirs_src = theirs_proc.stdout
        if merged_src == ours_src or merged_src == theirs_src:
            continue
        if _py_introduces_duplicate_scope_symbol(merged_src, ours_src, theirs_src):
            dup_paths.append(rel)
    return dup_paths


def list_conflict_marker_paths(repo_dir: Path, base_commit: str | None = None) -> list[str]:
    """Return paths containing unresolved Git conflict markers (on-disk or committed vs `base_commit`)."""
    bad: list[str] = []
    unmerged = [
        p.strip()
        for p in _git(repo_dir, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
        if p.strip()
    ]
    for rel in unmerged:
        fp = repo_dir / rel
        if not fp.is_file() or fp.stat().st_size > 1_000_000:
            if rel not in bad:
                bad.append(rel)
        elif _ANY_MARKER_RE.search(fp.read_text(encoding="utf-8", errors="replace")) and rel not in bad:
            bad.append(rel)

    st = _git(repo_dir, "status", "--porcelain").stdout.splitlines()
    for line in st:
        if len(line) < 4:
            continue
        rel = line[3:].strip().strip('"')
        fp = repo_dir / rel
        if fp.is_file() and fp.stat().st_size <= 1_000_000:
            if _ANY_MARKER_RE.search(fp.read_text(encoding="utf-8", errors="replace")) and rel not in bad:
                bad.append(rel)

    if base_commit:
        diff = _git(repo_dir, "diff", base_commit, "HEAD")
        if diff.returncode == 0 and diff.stdout:
            cur_path = ""
            for line in diff.stdout.splitlines():
                if line.startswith("+++ b/"):
                    cur_path = line[6:].strip()
                elif line.startswith("+") and not line.startswith("+++"):
                    if _ANY_MARKER_RE.match(line[1:]) and cur_path and cur_path not in bad:
                        bad.append(cur_path)
    for rel in _find_in_progress_duplicate_symbol_conflicts(repo_dir, set(bad)):
        if rel not in bad:
            bad.append(rel)
    return bad


def start_diff3_merge(repo_dir: Path, branches: list[str], *, base_commit: str | None = None) -> dict[str, Any]:
    """Merge `branches` sequentially onto current HEAD using `diff3` conflict markers.

    Stops at the first conflicting branch and leaves `repo_dir` in the live
    conflicted `MERGE_HEAD` state so pre-merge folding and/or a resolver can resolve
    all conflicts cleanly.
    """
    merged: list[str] = []
    for br in branches:
        res = _git(repo_dir, "-c", "merge.conflictStyle=zdiff3", "-c", "merge.diffAlgorithm=histogram", "merge", "--no-edit", br)
        if res.returncode != 0 and "zdiff3" in (res.stderr or "") and not _git(repo_dir, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
            res = _git(repo_dir, "-c", "merge.conflictStyle=diff3", "-c", "merge.diffAlgorithm=histogram", "merge", "--no-edit", br)
        if res.returncode != 0:
            unmerged = [
                p.strip()
                for p in _git(repo_dir, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
                if p.strip()
            ]
            hunks = find_conflict_hunks(repo_dir, unmerged)
            return {
                "clean": False,
                "merged_branches": merged,
                "conflicted_branch": br,
                "conflicting_paths": sorted(set(unmerged)),
                "hunks": [asdict(h) for h in hunks],
                "merge_output": ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[:1200],
            }
        merged.append(br)

    marker_paths = list_conflict_marker_paths(repo_dir, base_commit=base_commit)
    return {
        "clean": len(marker_paths) == 0,
        "merged_branches": merged,
        "conflicted_branch": None,
        "conflicting_paths": marker_paths,
        "hunks": [asdict(h) for h in find_conflict_hunks(repo_dir, marker_paths)] if marker_paths else [],
        "merge_output": "",
    }


def _ast_defined_symbols(source: str) -> set[str] | None:
    """Return top-level and class-scoped def/class names, or None if source does not parse."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            if isinstance(node, ast.ClassDef):
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        names.add(f"{node.name}.{child.name}")
    return names


def _merge_empty_base_hunk(ours: list[str], theirs: list[str]) -> list[str]:
    """Combine two pure-additive sides (empty base), handling duplicate lines and list trailing commas."""
    if not ours:
        return list(theirs)
    if not theirs:
        return list(ours)
    if ours == theirs:
        return list(ours)

    combined = list(ours)
    last_nonblank = next((i for i in range(len(combined) - 1, -1, -1) if combined[i].strip()), None)
    first_theirs = next((ln for ln in theirs if ln.strip()), "")
    if last_nonblank is not None and first_theirs:
        last_s = combined[last_nonblank].rstrip()
        t_strip = first_theirs.strip()
        if (
            last_s
            and not last_s.endswith((",", ":", "(", "[", "{", "\\"))
            and (
                (last_s.endswith(("'", '"')) and t_strip.startswith(("'", '"')))
                or (
                    re.match(r"^[A-Za-z_][A-Za-z0-9_.]*$", last_s.strip())
                    and re.match(r"^[A-Za-z_][A-Za-z0-9_.]*,?$", t_strip)
                )
            )
        ):
            combined[last_nonblank] = last_s + ","

    ours_set = {ln.strip() for ln in combined if ln.strip()}
    ours_norm_set = {ln.strip().rstrip(",") for ln in combined if ln.strip()}
    for ln in theirs:
        s = ln.strip()
        if s and s in ours_set and (s.startswith(("import ", "from ")) or s.startswith(("'", '"'))):
            continue
        if s and s.rstrip(",") in ours_norm_set and re.match(r"^[A-Za-z_][A-Za-z0-9_.]*,?$", s):
            continue
        combined.append(ln)
    return combined


def _leading_indent(lines: list[str]) -> str:
    for ln in lines:
        if ln.strip():
            return ln[: len(ln) - len(ln.lstrip())]
    return ""


def _try_merge_import_from(ours: list[str], base: list[str], theirs: list[str]) -> list[str] | None:
    """Merge 3-way conflicting `from mod import ...` statements when both sides add names to the same module."""
    try:
        t_base = ast.parse(textwrap.dedent("\n".join(base)))
        t_ours = ast.parse(textwrap.dedent("\n".join(ours)))
        t_theirs = ast.parse(textwrap.dedent("\n".join(theirs)))
    except SyntaxError:
        return None
    if len(t_base.body) != 1 or len(t_ours.body) != 1 or len(t_theirs.body) != 1:
        return None
    nb, no, nt = t_base.body[0], t_ours.body[0], t_theirs.body[0]
    if not (isinstance(nb, ast.ImportFrom) and isinstance(no, ast.ImportFrom) and isinstance(nt, ast.ImportFrom)):
        return None
    if (nb.module, nb.level) != (no.module, no.level) or (nb.module, nb.level) != (nt.module, nt.level):
        return None

    def _aliases(node: ast.ImportFrom) -> list[tuple[str, str | None]] | None:
        items: list[tuple[str, str | None]] = []
        for a in node.names:
            if a.name == "*":
                return None
            items.append((a.name, a.asname))
        return items

    ab, ao, at = _aliases(nb), _aliases(no), _aliases(nt)
    if ab is None or ao is None or at is None:
        return None
    # Require strictly additive (or preserved) wrt base so intentional deletions aren't silently resurrected
    if not set(ab).issubset(set(ao)) or not set(ab).issubset(set(at)):
        return None

    merged: list[tuple[str, str | None]] = []
    seen: set[tuple[str, str | None]] = set()
    for pair in ao + at:
        if pair not in seen:
            seen.add(pair)
            merged.append(pair)

    indent = _leading_indent(ours) or _leading_indent(base)
    dots = "." * (nb.level or 0)
    mod_part = f"{dots}{nb.module or ''}"
    formatted = [f"{name} as {alias}" if alias else name for name, alias in merged]
    one_line = f"{indent}from {mod_part} import {', '.join(formatted)}"
    was_multiline = any("(" in ln for ln in (ours + theirs))
    if not was_multiline and len(one_line) <= 100:
        return [one_line]
    inner_indent = indent + "    "
    out = [f"{indent}from {mod_part} import ("]
    for item in formatted:
        out.append(f"{inner_indent}{item},")
    out.append(f"{indent})")
    return out


def _attr_chain(node: ast.AST) -> str | None:
    """Return dotted identifier string for a Name or pure Attribute chain rooted at Name."""
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _merge_keyed_sequence(
    base_items: list[tuple[Any, Any]],
    ours_items: list[tuple[Any, Any]],
    theirs_items: list[tuple[Any, Any]],
    *,
    allow_cross_gap_duplicates: bool = False,
) -> list[tuple[Any, Any]] | None:
    """3-way additive sequence merge preserving exact base order and each branch's relative insertion gaps."""
    base_keys = [k for k, _ in base_items]
    base_set = set(base_keys)
    if len(base_set) != len(base_keys):
        return None
    if [k for k, _ in ours_items if k in base_set] != base_keys:
        return None
    if [k for k, _ in theirs_items if k in base_set] != base_keys:
        return None

    def _split_into_gaps(
        items: list[tuple[Any, Any]],
    ) -> tuple[list[list[tuple[Any, Any]]], dict[Any, Any]]:
        gaps: list[list[tuple[Any, Any]]] = [[] for _ in range(len(base_items) + 1)]
        base_vals: dict[Any, Any] = {}
        gap_idx = 0
        for k, v in items:
            if gap_idx < len(base_keys) and k == base_keys[gap_idx]:
                base_vals[k] = v
                gap_idx += 1
            else:
                gaps[gap_idx].append((k, v))
        return gaps, base_vals

    o_gaps, o_base_vals = _split_into_gaps(ours_items)
    t_gaps, _ = _split_into_gaps(theirs_items)

    if not allow_cross_gap_duplicates:
        o_added_gap: dict[Any, int] = {}
        for gi, g in enumerate(o_gaps):
            for k, _ in g:
                if k in o_added_gap and o_added_gap[k] != gi:
                    return None
                o_added_gap[k] = gi
        t_added_gap: dict[Any, int] = {}
        for gi, g in enumerate(t_gaps):
            for k, _ in g:
                if k in t_added_gap and t_added_gap[k] != gi:
                    return None
                if k in o_added_gap and o_added_gap[k] != gi:
                    return None
                t_added_gap[k] = gi

    merged: list[tuple[Any, Any]] = []
    seen: set[Any] = set()
    for gi in range(len(base_items) + 1):
        for k, v in o_gaps[gi] + t_gaps[gi]:
            if k not in seen:
                seen.add(k)
                merged.append((k, v))
        if gi < len(base_items):
            bk, bv = base_items[gi]
            seen.add(bk)
            merged.append((bk, o_base_vals.get(bk, bv)))
    return merged


def _try_merge_additive_sequence(ours: list[str], base: list[str], theirs: list[str]) -> list[str] | None:
    """Merge 3-way additive sequence statements (`Assign`, `AnnAssign`, `AugAssign`, `Return`).

    Supports `list`, `tuple`, and `set` values whose elements are string literals, `ast.Name`,
    or pure `ast.Attribute` chains. Computes deterministic order-preserving set union
    `(base + added_ours + added_theirs)` only when neither side deletes, mutates, duplicates,
    or reorders any base element.
    """
    try:
        t_base = ast.parse(textwrap.dedent("\n".join(base)))
        t_ours = ast.parse(textwrap.dedent("\n".join(ours)))
        t_theirs = ast.parse(textwrap.dedent("\n".join(theirs)))
    except SyntaxError:
        return None
    if len(t_base.body) != 1 or len(t_ours.body) != 1 or len(t_theirs.body) != 1:
        return None
    nb, no, nt = t_base.body[0], t_ours.body[0], t_theirs.body[0]
    if type(nb) is not type(no) or type(nb) is not type(nt):
        return None

    header_prefix: str
    vb: ast.AST
    vo: ast.AST
    vt: ast.AST
    allowed_kinds: frozenset[str] = frozenset({"list", "tuple", "set"})

    if isinstance(nb, ast.Assign):
        assert isinstance(no, ast.Assign) and isinstance(nt, ast.Assign)
        if len(nb.targets) != 1 or len(no.targets) != 1 or len(nt.targets) != 1:
            return None
        tb_name = _attr_chain(nb.targets[0])
        to_name = _attr_chain(no.targets[0])
        tt_name = _attr_chain(nt.targets[0])
        if tb_name is None or to_name != tb_name or tt_name != tb_name:
            return None
        header_prefix = f"{tb_name} = "
        vb, vo, vt = nb.value, no.value, nt.value
    elif isinstance(nb, ast.AnnAssign):
        assert isinstance(no, ast.AnnAssign) and isinstance(nt, ast.AnnAssign)
        if nb.value is None or no.value is None or nt.value is None:
            return None
        tb_name = _attr_chain(nb.target)
        to_name = _attr_chain(no.target)
        tt_name = _attr_chain(nt.target)
        if tb_name is None or to_name != tb_name or tt_name != tb_name:
            return None
        if ast.dump(nb.annotation) != ast.dump(no.annotation) or ast.dump(nb.annotation) != ast.dump(nt.annotation):
            return None
        header_prefix = f"{tb_name}: {ast.unparse(nb.annotation)} = "
        vb, vo, vt = nb.value, no.value, nt.value
    elif isinstance(nb, ast.AugAssign):
        assert isinstance(no, ast.AugAssign) and isinstance(nt, ast.AugAssign)
        tb_name = _attr_chain(nb.target)
        to_name = _attr_chain(no.target)
        tt_name = _attr_chain(nt.target)
        if tb_name is None or to_name != tb_name or tt_name != tb_name:
            return None
        if type(nb.op) is not type(no.op) or type(nb.op) is not type(nt.op):
            return None
        if isinstance(nb.op, ast.Add):
            op_sym = "+"
            allowed_kinds = frozenset({"list", "tuple"})
        elif isinstance(nb.op, ast.BitOr):
            op_sym = "|"
            allowed_kinds = frozenset({"set"})
        else:
            return None
        header_prefix = f"{tb_name} {op_sym}= "
        vb, vo, vt = nb.value, no.value, nt.value
    elif isinstance(nb, ast.Return):
        assert isinstance(no, ast.Return) and isinstance(nt, ast.Return)
        if nb.value is None or no.value is None or nt.value is None:
            return None
        header_prefix = "return "
        vb, vo, vt = nb.value, no.value, nt.value
    else:
        return None

    def _seq_items(val: ast.AST) -> tuple[str, list[tuple[tuple[str, str], str]]] | None:
        if isinstance(val, ast.List):
            kind = "list"
            elts = val.elts
        elif isinstance(val, ast.Tuple):
            kind = "tuple"
            elts = val.elts
        elif isinstance(val, ast.Set):
            kind = "set"
            elts = val.elts
        else:
            return None
        if kind not in allowed_kinds:
            return None
        items: list[tuple[tuple[str, str], str]] = []
        for el in elts:
            if isinstance(el, ast.Constant) and isinstance(el.value, str):
                items.append((("str", el.value), repr(el.value)))
            elif isinstance(el, ast.Name):
                items.append((("name", el.id), el.id))
            elif isinstance(el, ast.Attribute):
                chain = _attr_chain(el)
                if chain is None:
                    return None
                items.append((("attr", chain), chain))
            else:
                return None
        return kind, items

    sb, so, st = _seq_items(vb), _seq_items(vo), _seq_items(vt)
    if sb is None or so is None or st is None:
        return None
    if sb[0] != so[0] or sb[0] != st[0]:
        return None

    merged = _merge_keyed_sequence(sb[1], so[1], st[1], allow_cross_gap_duplicates=(sb[0] == "set"))
    if merged is None:
        return None
    if not merged and sb[0] == "set":
        return None

    indent = _leading_indent(ours) or _leading_indent(base)
    brackets = {"list": ("[", "]"), "tuple": ("(", ")"), "set": ("{", "}")}
    open_b, close_b = brackets[sb[0]]
    inner_indent = indent + "    "
    out = [f"{indent}{header_prefix}{open_b}"]
    for _, rendered in merged:
        out.append(f"{inner_indent}{rendered},")
    out.append(f"{indent}{close_b}")
    try:
        ast.parse(textwrap.dedent("\n".join(out)))
    except SyntaxError:
        return None
    return out


_try_merge_string_list_assign = _try_merge_additive_sequence


def _stmt_start_line(node: ast.stmt) -> int:
    decs = getattr(node, "decorator_list", None) or []
    return min([node.lineno] + [d.lineno for d in decs])


def _stmt_slice_lines(
    stmts: list[ast.stmt],
    idx: int,
    src_lines: list[str],
    *,
    block_start_line: int,
) -> list[str]:
    """Return exact source lines for `stmts[idx]` including decorators and preceding comments/blanks."""
    node = stmts[idx]
    s_ln = _stmt_start_line(node)
    e_ln = getattr(node, "end_lineno", None) or s_ln
    if idx == 0:
        lead_start = block_start_line
    else:
        prev_end = getattr(stmts[idx - 1], "end_lineno", None) or stmts[idx - 1].lineno
        lead_start = prev_end + 1
    actual_start = max(1, min(lead_start, s_ln))
    return src_lines[actual_start - 1 : e_ln]


def _stmt_key(node: ast.stmt, counts: dict[tuple[Any, ...], int], *, in_function: bool = False) -> tuple[Any, ...]:
    if isinstance(node, ast.ImportFrom) and not any(a.name == "*" for a in node.names):
        k: tuple[Any, ...] = ("from", node.level or 0, node.module or "")
        if counts.get(k, 0) == 1:
            return k
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        k = ("def", node.name)
        if counts.get(k, 0) == 1:
            return k
    elif isinstance(node, ast.ClassDef):
        k = ("class", node.name)
        if counts.get(k, 0) == 1:
            return k
    elif isinstance(node, ast.Assign) and len(node.targets) == 1:
        t_name = _attr_chain(node.targets[0])
        if t_name is not None:
            k = ("assign", t_name)
            if counts.get(k, 0) == 1:
                return k
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        t_name = _attr_chain(node.target)
        if t_name is not None:
            k = ("annassign", t_name)
            if counts.get(k, 0) == 1:
                return k
    elif isinstance(node, ast.AugAssign):
        t_name = _attr_chain(node.target)
        if t_name is not None:
            k = ("augassign", t_name, type(node.op).__name__)
            if counts.get(k, 0) == 1:
                return k
    if in_function:
        if isinstance(node, ast.Return) and isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
            k = ("return_seq", type(node.value).__name__)
            if counts.get(k, 0) == 1:
                return k
        c = _extract_call_from_stmt(node)
        if c is not None:
            k = ("call", type(node).__name__, ast.dump(c.func))
            if counts.get(k, 0) == 1:
                return k
    return ("dump", ast.dump(node))


def _raw_key_counts(stmts: list[ast.stmt], *, in_function: bool = False) -> dict[tuple[Any, ...], int]:
    counts: dict[tuple[Any, ...], int] = {}
    for node in stmts:
        k: tuple[Any, ...] | None = None
        if isinstance(node, ast.ImportFrom) and not any(a.name == "*" for a in node.names):
            k = ("from", node.level or 0, node.module or "")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            k = ("def", node.name)
        elif isinstance(node, ast.ClassDef):
            k = ("class", node.name)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            t_name = _attr_chain(node.targets[0])
            if t_name is not None:
                k = ("assign", t_name)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            t_name = _attr_chain(node.target)
            if t_name is not None:
                k = ("annassign", t_name)
        elif isinstance(node, ast.AugAssign):
            t_name = _attr_chain(node.target)
            if t_name is not None:
                k = ("augassign", t_name, type(node.op).__name__)
        elif in_function:
            if isinstance(node, ast.Return) and isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
                k = ("return_seq", type(node.value).__name__)
            else:
                c = _extract_call_from_stmt(node)
                if c is not None:
                    k = ("call", type(node).__name__, ast.dump(c.func))
        if k is not None:
            counts[k] = counts.get(k, 0) + 1
    return counts


def _stmt_defined_names(node: ast.stmt) -> set[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Import):
        return {a.asname or a.name.split(".")[0] for a in node.names}
    if isinstance(node, ast.ImportFrom):
        return {a.asname or a.name for a in node.names if a.name != "*"}
    if isinstance(node, ast.Assign):
        out: set[str] = set()
        for t in node.targets:
            if isinstance(t, ast.Name):
                out.add(t.id)
            elif isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name):
                out.add(f"{t.value.id}.{t.attr}")
        return out
    if isinstance(node, ast.AnnAssign):
        if isinstance(node.target, ast.Name):
            return {node.target.id}
        if isinstance(node.target, ast.Attribute) and isinstance(node.target.value, ast.Name):
            return {f"{node.target.value.id}.{node.target.attr}"}
    return set()


def _try_merge_const_dict_assign(
    ours: list[str],
    base: list[str],
    theirs: list[str],
) -> list[str] | None:
    """Merge 3-way additive constant-key dict literal assignments (e.g., registry dicts)."""
    try:
        tb = ast.parse(textwrap.dedent("\n".join(base)))
        to = ast.parse(textwrap.dedent("\n".join(ours)))
        tt = ast.parse(textwrap.dedent("\n".join(theirs)))
    except SyntaxError:
        return None
    if len(tb.body) != 1 or len(to.body) != 1 or len(tt.body) != 1:
        return None
    nb, no, nt = tb.body[0], to.body[0], tt.body[0]
    if not (isinstance(nb, ast.Assign) and isinstance(no, ast.Assign) and isinstance(nt, ast.Assign)):
        return None
    if len(nb.targets) != 1 or len(no.targets) != 1 or len(nt.targets) != 1:
        return None
    if not (isinstance(nb.targets[0], ast.Name) and isinstance(no.targets[0], ast.Name) and isinstance(nt.targets[0], ast.Name)):
        return None
    target_name = nb.targets[0].id
    if no.targets[0].id != target_name or nt.targets[0].id != target_name:
        return None
    if not (isinstance(nb.value, ast.Dict) and isinstance(no.value, ast.Dict) and isinstance(nt.value, ast.Dict)):
        return None

    def _const_entries(d: ast.Dict) -> dict[Any, tuple[ast.AST, ast.AST]] | None:
        out: dict[Any, tuple[ast.AST, ast.AST]] = {}
        for k, v in zip(d.keys, d.values):
            if k is None or not isinstance(k, ast.Constant) or not isinstance(k.value, (str, int)):
                return None
            if k.value in out:
                return None
            out[k.value] = (k, v)
        return out

    eb, eo, et = _const_entries(nb.value), _const_entries(no.value), _const_entries(nt.value)
    if eb is None or eo is None or et is None:
        return None
    # Require all base keys preserved unchanged on both sides (strictly additive)
    for k, (_, bv) in eb.items():
        if k not in eo or k not in et:
            return None
        if ast.dump(eo[k][1]) != ast.dump(bv) or ast.dump(et[k][1]) != ast.dump(bv):
            return None
    added_o = [k for k in eo if k not in eb]
    added_t = [k for k in et if k not in eb]
    if not added_o and not added_t:
        return list(ours)
    # Disjoint added keys (or identical value if same key)
    for k in added_t:
        if k in eo and ast.dump(eo[k][1]) != ast.dump(et[k][1]):
            return None

    # Splice `added_t` entries right before the closing `}` of `ours` to preserve all comments & formatting
    close_idx = None
    for idx in range(len(ours) - 1, -1, -1):
        if "}" in ours[idx]:
            close_idx = idx
            break
    if close_idx is None:
        return None

    # Extract exact lines for each newly added key in `theirs`
    theirs_offset = nt.lineno - 1
    new_entry_lines: list[str] = []
    for k in added_t:
        if k in eo:
            continue
        k_node, v_node = et[k]
        ks = (k_node.lineno - 1) - theirs_offset
        ve = ((getattr(v_node, "end_lineno", None) or v_node.lineno) - 1) - theirs_offset
        if ks < 0 or ve >= len(theirs) or ks > ve:
            return None
        entry = list(theirs[ks : ve + 1])
        if entry and not entry[-1].rstrip().endswith(","):
            entry[-1] = entry[-1].rstrip() + ","
        new_entry_lines.extend(entry)

    if not new_entry_lines:
        return list(ours)

    prefix = list(ours[:close_idx])
    # Ensure previous non-blank, non-comment line before `}` has a trailing comma
    for j in range(len(prefix) - 1, -1, -1):
        st = prefix[j].strip()
        if st and not st.startswith("#") and not st.endswith("{"):
            code_part = prefix[j].split("#", 1)[0].rstrip()
            if not code_part.endswith(","):
                if "#" in prefix[j]:
                    idx_hash = prefix[j].index("#")
                    prefix[j] = prefix[j][:idx_hash].rstrip() + ",  " + prefix[j][idx_hash:]
                else:
                    prefix[j] = prefix[j].rstrip() + ","
            break
    merged = prefix + new_entry_lines + list(ours[close_idx:])
    try:
        ast.parse(textwrap.dedent("\n".join(merged)))
    except SyntaxError:
        return None
    return merged


def _extract_call_from_stmt(node: ast.stmt) -> ast.Call | None:
    if isinstance(node, ast.Return) and isinstance(node.value, ast.Call):
        return node.value
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        return node.value
    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
        return node.value
    return None


def _try_merge_call_kwargs_stmt(
    o_node: ast.stmt,
    b_node: ast.stmt,
    t_node: ast.stmt,
    o_code: list[str],
    b_code: list[str],
    t_code: list[str],
) -> list[str] | None:
    """Merge single-anchor Return/Assign/Expr Call statements when both sides append disjoint keyword args."""
    if type(o_node) is not type(b_node) or type(t_node) is not type(b_node):
        return None
    if isinstance(b_node, ast.Assign):
        if [ast.dump(x) for x in b_node.targets] != [ast.dump(x) for x in o_node.targets]:
            return None
        if [ast.dump(x) for x in b_node.targets] != [ast.dump(x) for x in t_node.targets]:
            return None
    cb, co, ct = _extract_call_from_stmt(b_node), _extract_call_from_stmt(o_node), _extract_call_from_stmt(t_node)
    if cb is None or co is None or ct is None:
        return None
    if ast.dump(cb.func) != ast.dump(co.func) or ast.dump(cb.func) != ast.dump(ct.func):
        return None
    if [ast.dump(a) for a in cb.args] != [ast.dump(a) for a in co.args] or [ast.dump(a) for a in cb.args] != [ast.dump(a) for a in ct.args]:
        return None

    def _kw_map(call: ast.Call) -> dict[str, ast.keyword] | None:
        out_m: dict[str, ast.keyword] = {}
        for kw in call.keywords:
            if kw.arg is None or kw.arg in out_m:
                return None
            out_m[kw.arg] = kw
        return out_m

    kb, ko, kt = _kw_map(cb), _kw_map(co), _kw_map(ct)
    if kb is None or ko is None or kt is None:
        return None
    for k, bv in kb.items():
        if k not in ko or k not in kt:
            return None
        if ast.dump(ko[k].value) != ast.dump(bv.value) or ast.dump(kt[k].value) != ast.dump(bv.value):
            return None
    added_t = [k for k in kt if k not in kb and k not in ko]
    for k in kt:
        if k not in kb and k in ko and ast.dump(ko[k].value) != ast.dump(kt[k].value):
            return None
    if not added_t:
        return list(o_code)

    o_txt = "\n".join(o_code)
    close_pos = o_txt.rfind(")")
    if close_pos < 0:
        return None
    add_parts = [f"{k}={ast.unparse(kt[k].value)}" for k in added_t]
    multiline = "\n" in o_txt
    before = o_txt[:close_pos]
    after = o_txt[close_pos:]
    if multiline:
        # Match inner indentation of existing kwargs in multiline call
        o_lines = before.splitlines()
        kw_indent = _leading_indent(o_code) + "    "
        for ln in reversed(o_lines):
            if ln.strip() and not ln.strip().endswith("("):
                kw_indent = ln[: len(ln) - len(ln.lstrip())]
                break
        if before.rstrip() and not before.rstrip().endswith((",", "(")):
            before = before.rstrip() + ","
        spliced = before + "\n" + "\n".join(f"{kw_indent}{p}," for p in add_parts) + "\n" + _leading_indent(o_code) + after.lstrip()
    else:
        sep = "" if before.rstrip().endswith("(") else ", "
        spliced = before.rstrip() + sep + ", ".join(add_parts) + after
    try:
        ast.parse(textwrap.dedent(spliced))
    except SyntaxError:
        return None
    return spliced.splitlines(keepends=False)


def _try_merge_function_header(
    b_node: ast.FunctionDef | ast.AsyncFunctionDef,
    o_node: ast.FunctionDef | ast.AsyncFunctionDef,
    t_node: ast.FunctionDef | ast.AsyncFunctionDef,
    base_lines: list[str],
    ours_lines: list[str],
    theirs_lines: list[str],
) -> list[str] | None:
    """Merge FunctionDef/AsyncFunctionDef header when both sides append disjoint defaulted args/kwonlyargs."""
    if type(b_node) is not type(o_node) or type(b_node) is not type(t_node):
        return None
    if [ast.dump(x) for x in b_node.decorator_list] != [ast.dump(x) for x in o_node.decorator_list]:
        return None
    if [ast.dump(x) for x in b_node.decorator_list] != [ast.dump(x) for x in t_node.decorator_list]:
        return None
    b_ret = ast.dump(b_node.returns) if b_node.returns else None
    o_ret = ast.dump(o_node.returns) if o_node.returns else None
    t_ret = ast.dump(t_node.returns) if t_node.returns else None
    if b_ret != o_ret or b_ret != t_ret:
        return None

    o_hdr = ours_lines[_stmt_start_line(o_node) - 1 : _stmt_start_line(o_node.body[0]) - 1]
    t_hdr = theirs_lines[_stmt_start_line(t_node) - 1 : _stmt_start_line(t_node.body[0]) - 1]
    ab, ao, at = b_node.args, o_node.args, t_node.args
    if ast.dump(ab) == ast.dump(ao):
        return list(t_hdr)
    if ast.dump(ab) == ast.dump(at) or ast.dump(ao) == ast.dump(at):
        return list(o_hdr)

    # Require identical posonlyargs, vararg, kwarg
    if [ast.dump(x) for x in ab.posonlyargs] != [ast.dump(x) for x in ao.posonlyargs] or [ast.dump(x) for x in ab.posonlyargs] != [ast.dump(x) for x in at.posonlyargs]:
        return None
    if (ast.dump(ab.vararg) if ab.vararg else None) != (ast.dump(ao.vararg) if ao.vararg else None):
        return None
    if (ast.dump(ab.vararg) if ab.vararg else None) != (ast.dump(at.vararg) if at.vararg else None):
        return None
    if (ast.dump(ab.kwarg) if ab.kwarg else None) != (ast.dump(ao.kwarg) if ao.kwarg else None):
        return None
    if (ast.dump(ab.kwarg) if ab.kwarg else None) != (ast.dump(at.kwarg) if at.kwarg else None):
        return None

    def _split_pos(args_obj: ast.arguments) -> tuple[list[tuple[ast.arg, ast.AST | None]], list[tuple[ast.arg, ast.AST | None]]]:
        n_pos = len(args_obj.args)
        n_def = len(args_obj.defaults)
        defs = [None] * (n_pos - n_def) + list(args_obj.defaults)
        pos_pairs = list(zip(args_obj.args, defs))
        kw_pairs = list(zip(args_obj.kwonlyargs, args_obj.kw_defaults))
        return pos_pairs, kw_pairs

    bp, bkw = _split_pos(ab)
    op, okw = _split_pos(ao)
    tp, tkw = _split_pos(at)

    def _pair_dump(p: tuple[ast.arg, ast.AST | None]) -> tuple[str, str | None]:
        return ast.dump(p[0]), (ast.dump(p[1]) if p[1] is not None else None)

    # Base positional and kwonly args must be unchanged prefixes
    if len(op) < len(bp) or len(tp) < len(bp):
        return None
    if [_pair_dump(x) for x in op[: len(bp)]] != [_pair_dump(x) for x in bp]:
        return None
    if [_pair_dump(x) for x in tp[: len(bp)]] != [_pair_dump(x) for x in bp]:
        return None
    if len(okw) < len(bkw) or len(tkw) < len(bkw):
        return None
    if [_pair_dump(x) for x in okw[: len(bkw)]] != [_pair_dump(x) for x in bkw]:
        return None
    if [_pair_dump(x) for x in tkw[: len(bkw)]] != [_pair_dump(x) for x in bkw]:
        return None

    add_op = op[len(bp) :]
    add_tp = tp[len(bp) :]
    add_okw = okw[len(bkw) :]
    add_tkw = tkw[len(bkw) :]

    # Every appended param MUST have a default value (soundness guard)
    if any(d is None for _, d in add_op + add_tp + add_okw + add_tkw):
        return None
    # If both sides added positional args, bail when base has *args (would shift position) or names collide
    o_names = {a.arg for a, _ in op + okw}
    t_new_names = {a.arg for a, _ in add_tp + add_tkw}
    if not o_names.isdisjoint(t_new_names):
        return None

    def _fmt_param(a: ast.arg, d: ast.AST | None) -> str:
        s = a.arg
        if a.annotation is not None:
            s += f": {ast.unparse(a.annotation)}"
            if d is not None:
                s += f" = {ast.unparse(d)}"
        elif d is not None:
            s += f"={ast.unparse(d)}"
        return s

    # Reconstruct clean signature preserving exact decorators & indentation
    dec_lines = ours_lines[_stmt_start_line(o_node) - 1 : o_node.lineno - 1]
    indent = _leading_indent([ours_lines[o_node.lineno - 1]])
    prefix_kw = "async def" if isinstance(o_node, ast.AsyncFunctionDef) else "def"
    ret_part = f" -> {ast.unparse(o_node.returns)}" if o_node.returns is not None else ""

    params: list[str] = []
    for a in ab.posonlyargs:
        params.append(_fmt_param(a, None))
    if ab.posonlyargs:
        params.append("/")
    for a, d in op + add_tp:
        params.append(_fmt_param(a, d))
    if ab.vararg is not None:
        v = f"*{ab.vararg.arg}"
        if ab.vararg.annotation is not None:
            v += f": {ast.unparse(ab.vararg.annotation)}"
        params.append(v)
    elif okw or add_tkw:
        params.append("*")
    for a, d in okw + add_tkw:
        params.append(_fmt_param(a, d))
    if ab.kwarg is not None:
        k = f"**{ab.kwarg.arg}"
        if ab.kwarg.annotation is not None:
            k += f": {ast.unparse(ab.kwarg.annotation)}"
        params.append(k)

    one_line = f"{indent}{prefix_kw} {o_node.name}({', '.join(params)}){ret_part}:"
    if len(one_line) <= 100 and len(o_hdr) - len(dec_lines) == 1:
        return dec_lines + [one_line]
    inner = indent + "    "
    out_h = list(dec_lines) + [f"{indent}{prefix_kw} {o_node.name}("]
    for p in params:
        out_h.append(f"{inner}{p},")
    out_h.append(f"{indent}){ret_part}:")
    return out_h


def _has_unsafe_local_imports(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True if a local import shadows an earlier load (`UnboundLocalError`) or conflicts with another."""
    loaded_before: set[str] = set()
    bound_so_far: set[str] = set()
    import_bindings: dict[str, tuple[Any, ...]] = {}
    for stmt in fn_node.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                bound = alias.asname or alias.name.split(".")[0]
                target: tuple[Any, ...] = (
                    ("import_alias", alias.name) if alias.asname else ("import_root", alias.name.split(".")[0])
                )
                if bound in loaded_before and bound not in bound_so_far:
                    return True
                if bound in import_bindings and import_bindings[bound] != target:
                    return True
                import_bindings[bound] = target
                bound_so_far.add(bound)
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                bound = alias.asname or alias.name
                target = ("from", stmt.level or 0, stmt.module or "", alias.name)
                if bound in loaded_before and bound not in bound_so_far:
                    return True
                if bound in import_bindings and import_bindings[bound] != target:
                    return True
                import_bindings[bound] = target
                bound_so_far.add(bound)
        for sub in ast.walk(stmt):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                loaded_before.add(sub.id)
    return False


def _try_merge_function_def(
    b_node: ast.FunctionDef | ast.AsyncFunctionDef,
    o_node: ast.FunctionDef | ast.AsyncFunctionDef,
    t_node: ast.FunctionDef | ast.AsyncFunctionDef,
    base_lines: list[str],
    ours_lines: list[str],
    theirs_lines: list[str],
) -> list[str] | None:
    if not (b_node.body and o_node.body and t_node.body):
        return None
    if (
        _stmt_start_line(b_node.body[0]) <= b_node.lineno
        or _stmt_start_line(o_node.body[0]) <= o_node.lineno
        or _stmt_start_line(t_node.body[0]) <= t_node.lineno
    ):
        return None
    hdr = _try_merge_function_header(b_node, o_node, t_node, base_lines, ours_lines, theirs_lines)
    if hdr is None:
        return None
    merged_body = _merge_statement_block(
        b_node.body,
        base_lines,
        o_node.body,
        ours_lines,
        t_node.body,
        theirs_lines,
        base_block_start=_stmt_start_line(b_node.body[0]),
        ours_block_start=_stmt_start_line(o_node.body[0]),
        theirs_block_start=_stmt_start_line(t_node.body[0]),
        in_function=True,
    )
    if merged_body is None:
        return None
    out = hdr + merged_body
    first_nb = next((ln for ln in out if ln.strip()), "")
    parse_src = ("if True:\n" + "\n".join(out)) if (first_nb and first_nb[0].isspace()) else "\n".join(out)
    try:
        parsed = ast.parse(parse_src)
    except SyntaxError:
        return None
    fn_nodes = parsed.body[0].body if (len(parsed.body) == 1 and isinstance(parsed.body[0], ast.If)) else parsed.body
    if len(fn_nodes) != 1 or not isinstance(fn_nodes[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    if _has_unsafe_local_imports(fn_nodes[0]):
        return None
    return out


def _is_self_attr_assign(node: ast.stmt) -> bool:
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        t = node.targets[0]
        return isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"
    if isinstance(node, ast.AnnAssign):
        t = node.target
        return isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"
    return False


def _is_function_gap_insert_safe(node: ast.stmt) -> bool:
    if _is_self_attr_assign(node):
        return True
    if isinstance(node, ast.Import):
        return True
    if isinstance(node, ast.ImportFrom) and not any(a.name == "*" for a in node.names):
        return True
    return False


def _merge_statement_block(
    base_stmts: list[ast.stmt],
    base_lines: list[str],
    ours_stmts: list[ast.stmt],
    ours_lines: list[str],
    theirs_stmts: list[ast.stmt],
    theirs_lines: list[str],
    *,
    base_block_start: int,
    ours_block_start: int,
    theirs_block_start: int,
    in_function: bool = False,
) -> list[str] | None:
    """3-way structural statement-block merge for Module.body, ClassDef.body, and FunctionDef.body."""
    bc = _raw_key_counts(base_stmts, in_function=in_function)
    oc = _raw_key_counts(ours_stmts, in_function=in_function)
    tc = _raw_key_counts(theirs_stmts, in_function=in_function)
    b_keys = [_stmt_key(s, bc, in_function=in_function) for s in base_stmts]
    if len(set(b_keys)) != len(b_keys):
        return None
    o_keys = [_stmt_key(s, oc, in_function=in_function) for s in ours_stmts]
    t_keys = [_stmt_key(s, tc, in_function=in_function) for s in theirs_stmts]
    o_idx_map = {k: i for i, k in enumerate(o_keys)}
    t_idx_map = {k: i for i, k in enumerate(t_keys)}

    # Align present base anchors and require monotonic ordering in both ours and theirs
    anchors: list[tuple[int, int | None, int | None]] = []
    last_o = -1
    last_t = -1
    for bi, bk in enumerate(b_keys):
        oi = o_idx_map.get(bk)
        ti = t_idx_map.get(bk)
        if oi is not None:
            if oi <= last_o:
                return None
            last_o = oi
        if ti is not None:
            if ti <= last_t:
                return None
            last_t = ti
        anchors.append((bi, oi, ti))

    def _emit_gap(o_lo: int, o_hi: int, t_lo: int, t_hi: int) -> list[str] | None:
        ins_o = list(range(o_lo, o_hi))
        ins_t = list(range(t_lo, t_hi))
        if not ins_o and not ins_t:
            return []
        if ins_o and not ins_t:
            out_g: list[str] = []
            for idx in ins_o:
                out_g.extend(_stmt_slice_lines(ours_stmts, idx, ours_lines, block_start_line=ours_block_start))
            return out_g
        if ins_t and not ins_o:
            out_g = []
            for idx in ins_t:
                out_g.extend(_stmt_slice_lines(theirs_stmts, idx, theirs_lines, block_start_line=theirs_block_start))
            return out_g

        # Inside a function body, concurrent same-gap inserts are allowed ONLY for disjoint
        # `self.<attr> = <rhs>` assignments or non-wildcard local imports.
        if in_function:
            if not all(_is_function_gap_insert_safe(ours_stmts[i]) for i in ins_o) or not all(
                _is_function_gap_insert_safe(theirs_stmts[j]) for j in ins_t
            ):
                return None

        # Both sides inserted in the same gap: dedup exact dumps, union matching new ImportFroms, check disjoint names
        o_dumps = {ast.dump(ours_stmts[i]) for i in ins_o}
        o_names: set[str] = set()
        for i in ins_o:
            o_names |= _stmt_defined_names(ours_stmts[i])

        o_from_idx: dict[tuple[int, str], int] = {}
        for i in ins_o:
            st = ours_stmts[i]
            if isinstance(st, ast.ImportFrom) and not any(a.name == "*" for a in st.names):
                o_from_idx[(st.level or 0, st.module or "")] = i

        merged_o_override: dict[int, list[str]] = {}
        kept_t: list[int] = []
        for j in ins_t:
            st = theirs_stmts[j]
            if ast.dump(st) in o_dumps:
                continue
            if isinstance(st, ast.ImportFrom) and not any(a.name == "*" for a in st.names):
                fkey = (st.level or 0, st.module or "")
                if fkey in o_from_idx:
                    oi_match = o_from_idx[fkey]
                    o_sl = merged_o_override.get(oi_match) or _stmt_slice_lines(
                        ours_stmts, oi_match, ours_lines, block_start_line=ours_block_start
                    )
                    t_sl = _stmt_slice_lines(theirs_stmts, j, theirs_lines, block_start_line=theirs_block_start)
                    empty_base_imp = [f"from {'.' * fkey[0]}{fkey[1]} import ()"]
                    m_imp = _try_merge_import_from(o_sl, empty_base_imp, t_sl)
                    if m_imp is None:
                        return None
                    merged_o_override[oi_match] = m_imp
                    continue
            t_names = _stmt_defined_names(st)
            if not o_names.isdisjoint(t_names):
                return None
            kept_t.append(j)

        out_g = []
        for i in ins_o:
            out_g.extend(
                merged_o_override.get(i)
                or _stmt_slice_lines(ours_stmts, i, ours_lines, block_start_line=ours_block_start)
            )
        for j in kept_t:
            t_sl = _stmt_slice_lines(theirs_stmts, j, theirs_lines, block_start_line=theirs_block_start)
            if out_g and t_sl and out_g[-1].strip() and t_sl[0].strip():
                if isinstance(theirs_stmts[j], (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    out_g.append("")
            out_g.extend(t_sl)
        return out_g

    out: list[str] = []
    cur_o = 0
    cur_t = 0
    for bi, oi, ti in anchors:
        b_node = base_stmts[bi]
        # Advance gaps up to this anchor (only for sides where the anchor is present)
        gap_o_hi = oi if oi is not None else cur_o
        gap_t_hi = ti if ti is not None else cur_t
        gap_lines = _emit_gap(cur_o, gap_o_hi, cur_t, gap_t_hi)
        if gap_lines is None:
            return None
        out.extend(gap_lines)

        if oi is None and ti is None:
            # Both sides deleted or rewrote this base statement — bail cleanly so modified-base conflicts stay untouched
            return None
        if oi is None and ti is not None:
            # Deleted by ours: allow only if theirs left base unchanged
            if ast.dump(theirs_stmts[ti]) != ast.dump(b_node):
                return None
            cur_t = ti + 1
            continue
        if ti is None and oi is not None:
            if ast.dump(ours_stmts[oi]) != ast.dump(b_node):
                return None
            cur_o = oi + 1
            continue

        assert oi is not None and ti is not None
        o_node = ours_stmts[oi]
        t_node = theirs_stmts[ti]
        b_dump = ast.dump(b_node)
        o_dump = ast.dump(o_node)
        t_dump = ast.dump(t_node)

        if o_dump == b_dump and t_dump == b_dump:
            out.extend(_stmt_slice_lines(base_stmts, bi, base_lines, block_start_line=base_block_start))
        elif o_dump == b_dump:
            out.extend(_stmt_slice_lines(theirs_stmts, ti, theirs_lines, block_start_line=theirs_block_start))
        elif t_dump == b_dump or o_dump == t_dump:
            out.extend(_stmt_slice_lines(ours_stmts, oi, ours_lines, block_start_line=ours_block_start))
        else:
            # Both modified the same top-level/class statement: try commutative structural joins
            b_sl = _stmt_slice_lines(base_stmts, bi, base_lines, block_start_line=base_block_start)
            o_sl = _stmt_slice_lines(ours_stmts, oi, ours_lines, block_start_line=ours_block_start)
            t_sl = _stmt_slice_lines(theirs_stmts, ti, theirs_lines, block_start_line=theirs_block_start)

            # Separate leading comments/blank lines above statement from statement code
            b_code = base_lines[_stmt_start_line(b_node) - 1 : (getattr(b_node, "end_lineno", None) or b_node.lineno)]
            o_code = ours_lines[_stmt_start_line(o_node) - 1 : (getattr(o_node, "end_lineno", None) or o_node.lineno)]
            t_code = theirs_lines[_stmt_start_line(t_node) - 1 : (getattr(t_node, "end_lineno", None) or t_node.lineno)]
            lead_len = len(o_sl) - len(o_code)
            lead_lines = o_sl[: max(0, lead_len)]

            merged_stmt = (
                _try_merge_import_from(o_code, b_code, t_code)
                or _try_merge_additive_sequence(o_code, b_code, t_code)
                or _try_merge_const_dict_assign(o_code, b_code, t_code)
                or _try_merge_call_kwargs_stmt(o_node, b_node, t_node, o_code, b_code, t_code)
            )
            if merged_stmt is not None:
                out.extend(lead_lines)
                out.extend(merged_stmt)
            elif (
                isinstance(b_node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and isinstance(o_node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and isinstance(t_node, (ast.FunctionDef, ast.AsyncFunctionDef))
            ):
                merged_fn = _try_merge_function_def(b_node, o_node, t_node, base_lines, ours_lines, theirs_lines)
                if merged_fn is None:
                    return None
                out.extend(lead_lines)
                out.extend(merged_fn)
            elif (
                isinstance(b_node, ast.ClassDef)
                and isinstance(o_node, ast.ClassDef)
                and isinstance(t_node, ast.ClassDef)
                and b_node.body
                and o_node.body
                and t_node.body
                and [ast.dump(x) for x in b_node.bases] == [ast.dump(x) for x in o_node.bases] == [ast.dump(x) for x in t_node.bases]
                and [ast.dump(x) for x in b_node.keywords] == [ast.dump(x) for x in o_node.keywords] == [ast.dump(x) for x in t_node.keywords]
                and [ast.dump(x) for x in b_node.decorator_list] == [ast.dump(x) for x in o_node.decorator_list] == [ast.dump(x) for x in t_node.decorator_list]
            ):
                header_end = _stmt_start_line(o_node.body[0]) - 1
                cls_header = ours_lines[_stmt_start_line(o_node) - 1 : header_end]
                merged_body = _merge_statement_block(
                    b_node.body,
                    base_lines,
                    o_node.body,
                    ours_lines,
                    t_node.body,
                    theirs_lines,
                    base_block_start=_stmt_start_line(b_node.body[0]),
                    ours_block_start=_stmt_start_line(o_node.body[0]),
                    theirs_block_start=_stmt_start_line(t_node.body[0]),
                )
                if merged_body is None:
                    return None
                out.extend(lead_lines)
                out.extend(cls_header)
                out.extend(merged_body)
            else:
                return None

        cur_o = oi + 1
        cur_t = ti + 1

    # Emit trailing gap after last anchor
    tail_gap = _emit_gap(cur_o, len(ours_stmts), cur_t, len(theirs_stmts))
    if tail_gap is None:
        return None
    out.extend(tail_gap)
    return out


def _try_whole_file_ast_merge(base_src: str, ours_src: str, theirs_src: str) -> str | None:
    """Whole-file 3-way Python AST merge handling multiline imports, `__all__`, const dicts, and disjoint defs/methods."""
    try:
        tb = ast.parse(base_src)
        to = ast.parse(ours_src)
        tt = ast.parse(theirs_src)
    except SyntaxError:
        return None
    if not tb.body:
        return None
    b_lines = base_src.splitlines(keepends=False)
    o_lines = ours_src.splitlines(keepends=False)
    t_lines = theirs_src.splitlines(keepends=False)
    merged_lines = _merge_statement_block(
        tb.body,
        b_lines,
        to.body,
        o_lines,
        tt.body,
        t_lines,
        base_block_start=1,
        ours_block_start=1,
        theirs_block_start=1,
    )
    if merged_lines is None:
        return None
    trailing_nl = ours_src.endswith("\n") or theirs_src.endswith("\n") or base_src.endswith("\n")
    candidate = "\n".join(merged_lines) + ("\n" if trailing_nl else "")
    if _ANY_MARKER_RE.search(candidate):
        return None
    cand_syms = _ast_defined_symbols(candidate)
    s_base = _ast_defined_symbols(base_src)
    s_ours = _ast_defined_symbols(ours_src)
    s_theirs = _ast_defined_symbols(theirs_src)
    if cand_syms is None or s_base is None or s_ours is None or s_theirs is None:
        return None
    added_o = s_ours - s_base
    added_t = s_theirs - s_base
    if not added_o.isdisjoint(added_t) or not (added_o | added_t).issubset(cand_syms):
        return None
    return candidate


def _merge_trailing_comma_tails(ours_tail: list[str], theirs_tail: list[str]) -> list[str]:
    """Deterministic order-preserving union of appended list/tuple/set lines with trailing-comma normalization."""
    combined: list[str] = list(ours_tail)
    seen_norm: set[str] = {ln.strip().rstrip(",") for ln in combined if ln.strip()}
    distinct_theirs: list[str] = []
    for ln in theirs_tail:
        s = ln.strip()
        if not s:
            distinct_theirs.append(ln)
            continue
        norm = s.rstrip(",")
        if norm in seen_norm:
            continue
        seen_norm.add(norm)
        distinct_theirs.append(ln)

    if any(ln.strip() for ln in distinct_theirs):
        last_nonblank = next((i for i in range(len(combined) - 1, -1, -1) if combined[i].strip()), None)
        if last_nonblank is not None:
            last_s = combined[last_nonblank].rstrip()
            if last_s and not last_s.endswith((",", ":", "(", "[", "{", "\\")):
                combined[last_nonblank] = last_s + ","
        combined.extend(distinct_theirs)
    return combined


def _has_duplicate_dict_keys_in_lines(lines: list[str]) -> bool:
    """Return True if `lines` parse as Python dict entries containing duplicate keys or `**` unpacking."""
    src = "{\n" + "\n".join(lines) + "\n}"
    try:
        mod = ast.parse(src)
    except SyntaxError:
        return False
    if len(mod.body) != 1 or not isinstance(mod.body[0], ast.Expr):
        return False
    val = mod.body[0].value
    if not isinstance(val, ast.Dict):
        return False
    seen_keys: set[str] = set()
    for k in val.keys:
        if k is None:
            return True
        kd = ast.dump(k)
        if kd in seen_keys:
            return True
        seen_keys.add(kd)
    return False


def _try_merge_trailing_comma_hunk(
    ours: list[str],
    base: list[str],
    theirs: list[str],
    *,
    prev_line: str | None = None,
) -> list[str] | None:
    """Fold a trailing-comma additive hunk where `base` is a single non-empty line `X` and both sides append after `X,`.

    Handles both classic `diff3` (both `ours` and `theirs` start with `X,`) and `zdiff3` (git hoists
    the common `X,` line immediately above the conflict marker as `prev_line`).
    """
    if len(base) != 1:
        return None
    x_raw = base[0].rstrip()
    if not x_raw.strip() or x_raw.endswith(","):
        return None
    x_comma = x_raw + ","
    if not ours or not theirs:
        return None
    if ours[0].rstrip() == x_comma and theirs[0].rstrip() == x_comma:
        ours_tail = list(ours[1:])
        theirs_tail = list(theirs[1:])
        if not any(ln.strip() for ln in ours_tail) and not any(ln.strip() for ln in theirs_tail):
            return [x_comma]
        merged_tails = _merge_trailing_comma_tails(ours_tail, theirs_tail)
        out = [x_comma] + merged_tails
        if _has_duplicate_dict_keys_in_lines(out):
            return None
        return out
    if prev_line is not None and prev_line.rstrip() == x_comma:
        if any(ln.strip() for ln in ours) and any(ln.strip() for ln in theirs):
            merged_tails = _merge_trailing_comma_tails(list(ours), list(theirs))
            if _has_duplicate_dict_keys_in_lines([x_comma] + merged_tails):
                return None
            return merged_tails
    return None


def _try_fold_py_hunk(
    ours: list[str],
    base: list[str],
    theirs: list[str],
    *,
    prev_line: str | None = None,
) -> list[str] | None:
    """Fold a single Python diff3 hunk if it is pure-additive or a commutative import/export/sequence/dict union."""
    if not any(ln.strip() for ln in base):
        return _merge_empty_base_hunk(ours, theirs)
    tc = _try_merge_trailing_comma_hunk(ours, base, theirs, prev_line=prev_line)
    if tc is not None:
        return tc
    imp = _try_merge_import_from(ours, base, theirs)
    if imp is not None:
        return imp
    seq = _try_merge_additive_sequence(ours, base, theirs)
    if seq is not None:
        return seq
    dct = _try_merge_const_dict_assign(ours, base, theirs)
    if dct is not None:
        return dct
    return None


def _try_merge_ordered_line_union(
    ours: list[str],
    base: list[str],
    theirs: list[str],
    *,
    key_fn: Any,
    ensure_trailing_commas: bool = False,
) -> list[str] | None:
    """Merge 3-way additive line hunks with strict base-order preservation (no deletions, mutations, or reorders)."""

    def _parse_side(lines: list[str]) -> list[tuple[Any, str]] | None:
        out_items: list[tuple[Any, str]] = []
        for ln in lines:
            if not ln.strip():
                continue
            k = key_fn(ln)
            if k is None:
                return None
            out_items.append((k, ln))
        return out_items

    b_items = _parse_side(base)
    o_items = _parse_side(ours)
    t_items = _parse_side(theirs)
    if b_items is None or o_items is None or t_items is None:
        return None
    if not o_items and not t_items:
        return list(base)

    merged_pairs = _merge_keyed_sequence(b_items, o_items, t_items)
    if merged_pairs is None:
        return None
    merged = [ln for _, ln in merged_pairs]

    if ensure_trailing_commas and len(merged) >= 2:
        for idx in range(len(merged) - 1):
            stripped = merged[idx].rstrip()
            if stripped and not stripped.endswith(","):
                merged[idx] = stripped + ","
    return merged


def _js_export_spec_key(spec: str) -> tuple[bool, str, str | None] | None:
    s = spec.strip().rstrip(",").strip()
    m = _JS_EXPORT_SPEC_RE.match(s)
    if not m:
        return None
    return (bool(m.group("is_type")), m.group("name"), m.group("alias"))


def _js_barrel_line_key(line: str) -> tuple[Any, ...] | None:
    m_star = _JS_EXPORT_STAR_RE.match(line)
    if m_star:
        return ("export_star", bool(m_star.group("is_type")), m_star.group("alias") or "", m_star.group("mod"))
    m_from = _JS_EXPORT_FROM_LINE_RE.match(line)
    if m_from:
        raw_specs = [p.strip() for p in m_from.group("body").split(",") if p.strip()]
        if not raw_specs:
            return None
        parsed_specs: list[tuple[bool, str, str | None]] = []
        for sp in raw_specs:
            sk = _js_export_spec_key(sp)
            if sk is None:
                return None
            parsed_specs.append(sk)
        return ("export_from", bool(m_from.group("is_type")), m_from.group("mod"), tuple(parsed_specs))
    return None


def _try_merge_js_export_brace_block(ours: list[str], base: list[str], theirs: list[str]) -> list[str] | None:
    """Merge 3-way `export [type] { ... } [from '...'];` blocks (single-line or multi-line)."""
    b_txt = "\n".join(base)
    o_txt = "\n".join(ours)
    t_txt = "\n".join(theirs)
    mb = _JS_EXPORT_BRACE_BLOCK_RE.match(b_txt)
    mo = _JS_EXPORT_BRACE_BLOCK_RE.match(o_txt)
    mt = _JS_EXPORT_BRACE_BLOCK_RE.match(t_txt)
    if not (mb and mo and mt):
        return None

    def _norm_ws(s: str) -> str:
        return " ".join(s.split())

    if _norm_ws(mb.group("prefix")) != _norm_ws(mo.group("prefix")) or _norm_ws(mb.group("prefix")) != _norm_ws(mt.group("prefix")):
        return None
    if _norm_ws(mb.group("suffix")) != _norm_ws(mo.group("suffix")) or _norm_ws(mb.group("suffix")) != _norm_ws(mt.group("suffix")):
        return None

    def _parse_specs(body: str) -> list[tuple[tuple[bool, str, str | None], str]] | None:
        parts = [p.strip() for p in body.split(",") if p.strip()]
        items: list[tuple[tuple[bool, str, str | None], str]] = []
        for p in parts:
            sk = _js_export_spec_key(p)
            if sk is None:
                return None
            is_type, name, alias = sk
            rendered = f"{'type ' if is_type else ''}{name}{f' as {alias}' if alias else ''}"
            items.append((sk, rendered))
        return items

    sb = _parse_specs(mb.group("body"))
    so = _parse_specs(mo.group("body"))
    st = _parse_specs(mt.group("body"))
    if sb is None or so is None or st is None:
        return None

    merged_pairs = _merge_keyed_sequence(sb, so, st)
    if merged_pairs is None:
        return None
    merged = [rendered for _, rendered in merged_pairs]

    indent = mo.group("indent") or mb.group("indent")
    prefix = _norm_ws(mo.group("prefix"))
    suffix = mo.group("suffix").strip()
    suffix_part = f" {suffix}" if suffix and not suffix.startswith(";") else suffix
    was_multiline = ("\n" in b_txt) or ("\n" in o_txt) or ("\n" in t_txt)
    one_line = f"{indent}{prefix} {{ {', '.join(merged)} }}{suffix_part}"
    if not was_multiline and len(one_line) <= 100:
        return [one_line]
    inner_indent = indent + "  "
    for ln in ours[1:]:
        if ln.strip() and not ln.strip().startswith("}"):
            inner_indent = ln[: len(ln) - len(ln.lstrip())]
            break
    out = [f"{indent}{prefix} {{"]
    for item in merged:
        out.append(f"{inner_indent}{item},")
    out.append(f"{indent}}}{suffix_part}")
    return out


def _is_inside_js_export_brace(preceding_lines: list[str]) -> bool:
    """Return True if the nearest unmatched `{` in `preceding_lines` opens an `export [type] {` block."""
    depth = 0
    for idx in range(len(preceding_lines) - 1, -1, -1):
        ln = preceding_lines[idx]
        code = ln.split("//", 1)[0]
        for ch in reversed(code):
            if ch == "}":
                depth += 1
            elif ch == "{":
                if depth == 0:
                    prefix_text = ln
                    if not re.match(r"^\s*export\b", ln) and idx > 0:
                        prefix_text = preceding_lines[idx - 1] + " " + ln
                    return bool(re.match(r"^\s*export\s+(?:type\s+)?\{", prefix_text))
                depth -= 1
    return False


def _try_fold_js_ts_hunk(
    ours: list[str],
    base: list[str],
    theirs: list[str],
    *,
    inside_export_brace: bool = False,
    prev_line: str | None = None,
) -> list[str] | None:
    """Fold a JS/TS barrel hunk (`export { ... }`, `export * from ...`, or specifiers inside `export { ... }`)."""
    brace_merged = _try_merge_js_export_brace_block(ours, base, theirs)
    if brace_merged is not None:
        return brace_merged
    if inside_export_brace:
        eff_base = base
        if (
            len(base) == 1
            and base[0].strip()
            and not base[0].rstrip().endswith(",")
            and prev_line is not None
            and prev_line.rstrip() == base[0].rstrip() + ","
            and any(ln.strip() for ln in ours)
            and any(ln.strip() for ln in theirs)
        ):
            eff_base = []
        spec_merged = _try_merge_ordered_line_union(
            ours,
            eff_base,
            theirs,
            key_fn=_js_export_spec_key,
            ensure_trailing_commas=True,
        )
        if spec_merged is not None:
            return spec_merged
    return _try_merge_ordered_line_union(ours, base, theirs, key_fn=_js_barrel_line_key)


def _rust_pub_mod_key(line: str) -> tuple[str, str] | None:
    m = _RUST_PUB_MOD_RE.match(line)
    if not m:
        return None
    return (m.group("vis"), m.group("name"))


def _try_fold_rust_hunk(
    ours: list[str],
    base: list[str],
    theirs: list[str],
    *,
    prev_line: str | None = None,
) -> list[str] | None:
    """Fold a Rust `pub mod ...;` barrel hunk with deterministic order-preserving union.

    Refuses to fold when immediately preceded by a Rust outer attribute (e.g. `#[cfg(test)]`),
    because an outer attribute hoisted above a conflict hunk applies only to the first item below it.
    """
    if prev_line is not None:
        prev_code = prev_line.split("//", 1)[0].strip()
        if prev_code.startswith("#[") and prev_code.endswith("]"):
            return None
    return _try_merge_ordered_line_union(ours, base, theirs, key_fn=_rust_pub_mod_key)


def _has_balanced_braces(text: str) -> bool:
    """Lightweight brace-balance sanity check ignoring quoted strings and `//` comments."""
    depth = 0
    for ln in text.splitlines():
        in_quote: str | None = None
        escaped = False
        i = 0
        n = len(ln)
        while i < n:
            ch = ln[i]
            if in_quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
            else:
                if ch == "/" and i + 1 < n and ln[i + 1] == "/":
                    break
                if ch in ("'", '"', "`"):
                    in_quote = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth < 0:
                        return False
            i += 1
    return depth == 0


def _parse_diff3_blocks(text: str) -> list[dict[str, Any]] | None:
    """Split text into ordered plain-text and diff3-conflict segments; returns None on malformed markers."""
    lines = text.splitlines(keepends=False)
    segments: list[dict[str, Any]] = []
    plain: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if _MARKER_START_RE.match(lines[i]):
            if plain:
                segments.append({"kind": "plain", "lines": plain})
                plain = []
            start_marker = lines[i]
            base_marker = ""
            end_marker = ""
            i += 1
            ours: list[str] = []
            base: list[str] = []
            theirs: list[str] = []
            state = "ours"
            closed = False
            while i < n:
                ln = lines[i]
                if state == "ours" and _MARKER_BASE_RE.match(ln):
                    base_marker = ln
                    state = "base"
                elif state in ("ours", "base") and _MARKER_SEP_RE.match(ln):
                    if state == "ours":
                        return None
                    state = "theirs"
                elif state == "theirs" and _MARKER_END_RE.match(ln):
                    end_marker = ln
                    closed = True
                    i += 1
                    break
                else:
                    if state == "ours":
                        ours.append(ln)
                    elif state == "base":
                        base.append(ln)
                    else:
                        theirs.append(ln)
                i += 1
            if not closed:
                return None
            segments.append(
                {
                    "kind": "conflict",
                    "start_marker": start_marker,
                    "base_marker": base_marker,
                    "end_marker": end_marker,
                    "ours": ours,
                    "base": base,
                    "theirs": theirs,
                }
            )
        else:
            plain.append(lines[i])
            i += 1
    if plain:
        segments.append({"kind": "plain", "lines": plain})
    return segments


def _render_segments(segments: list[dict[str, Any]], *, trailing_nl: bool, pick_remaining: str | None = None) -> str:
    out: list[str] = []
    for seg in segments:
        if seg["kind"] == "plain":
            out.extend(seg["lines"])
        elif pick_remaining == "ours":
            out.extend(seg["ours"])
        elif pick_remaining == "theirs":
            out.extend(seg["theirs"])
        else:
            out.append(seg["start_marker"])
            out.extend(seg["ours"])
            out.append(seg["base_marker"])
            out.extend(seg["base"])
            out.append("=======")
            out.extend(seg["theirs"])
            out.append(seg["end_marker"])
    return "\n".join(out) + ("\n" if trailing_nl else "")


def try_ast_disjoint_merge(repo_dir: Path, conflict_paths: list[str]) -> dict[str, Any]:
    """Per-hunk deterministic folding for Python (additive + commutative imports/exports) and additive docs.

    - Resolves eligible hunks in-place even inside mixed-conflict files (partial folding).
    - Full-file `.py` resolutions require `ast.parse` + disjoint added definitions across `:1:`/`:2:`/`:3:`.
    - Partial `.py` folds require BOTH `ours`-substituted and `theirs`-substituted trees to parse cleanly.
    - Never touches modified-base function/class body hunks.
    """
    resolved: list[str] = []
    partially_folded: list[str] = []
    remaining: list[str] = []
    hunks_folded = 0

    for rel in conflict_paths:
        fp = repo_dir / rel
        if not fp.is_file() or fp.stat().st_size > 1_000_000:
            remaining.append(rel)
            continue
        raw = fp.read_text(encoding="utf-8", errors="replace")
        trailing_nl = raw.endswith("\n")
        segments = _parse_diff3_blocks(raw)
        if segments is None:
            remaining.append(rel)
            continue
        conflict_count = sum(1 for s in segments if s["kind"] == "conflict")
        if conflict_count == 0:
            resolved.append(rel)
            continue

        ext = Path(rel).suffix.lower()
        if ext in _DOC_EXTS:
            # For plain-text/Markdown docs, only auto-fold when EVERY hunk has empty base (pure additive)
            if all(not any(ln.strip() for ln in s["base"]) for s in segments if s["kind"] == "conflict"):
                new_segs: list[dict[str, Any]] = []
                for s in segments:
                    if s["kind"] == "conflict":
                        merged = list(s["ours"])
                        if merged and s["theirs"] and merged[-1].strip() and s["theirs"][0].strip():
                            merged.append("")
                        merged.extend(s["theirs"])
                        new_segs.append({"kind": "plain", "lines": merged})
                    else:
                        new_segs.append(s)
                candidate = _render_segments(new_segs, trailing_nl=trailing_nl)
                if not _ANY_MARKER_RE.search(candidate):
                    fp.write_text(candidate, encoding="utf-8")
                    _git(repo_dir, "add", "--", rel)
                    resolved.append(rel)
                    hunks_folded += conflict_count
                    continue
            remaining.append(rel)
            continue

        if ext in _JS_TS_EXTS or ext in _RUST_EXTS:
            new_segs = []
            folded_here = 0
            left_here = 0
            preceding_lines: list[str] = []
            for s in segments:
                if s["kind"] == "conflict":
                    prev_nb = next((ln for ln in reversed(preceding_lines) if ln.strip()), None)
                    if ext in _JS_TS_EXTS:
                        inside_brace = _is_inside_js_export_brace(preceding_lines)
                        folded_lines = _try_fold_js_ts_hunk(
                            s["ours"],
                            s["base"],
                            s["theirs"],
                            inside_export_brace=inside_brace,
                            prev_line=prev_nb,
                        )
                    else:
                        folded_lines = _try_fold_rust_hunk(
                            s["ours"], s["base"], s["theirs"], prev_line=prev_nb
                        )
                    if folded_lines is not None:
                        new_segs.append({"kind": "plain", "lines": folded_lines})
                        preceding_lines.extend(folded_lines)
                        folded_here += 1
                    else:
                        new_segs.append(s)
                        preceding_lines.extend(s["ours"])
                        left_here += 1
                else:
                    new_segs.append(s)
                    preceding_lines.extend(s["lines"])

            if folded_here == 0:
                remaining.append(rel)
                continue
            if left_here == 0:
                candidate = _render_segments(new_segs, trailing_nl=trailing_nl)
                if not _ANY_MARKER_RE.search(candidate) and _has_balanced_braces(candidate):
                    fp.write_text(candidate, encoding="utf-8")
                    _git(repo_dir, "add", "--", rel)
                    resolved.append(rel)
                    hunks_folded += folded_here
                    continue
                remaining.append(rel)
                continue
            cand_ours = _render_segments(new_segs, trailing_nl=trailing_nl, pick_remaining="ours")
            cand_theirs = _render_segments(new_segs, trailing_nl=trailing_nl, pick_remaining="theirs")
            if _has_balanced_braces(cand_ours) and _has_balanced_braces(cand_theirs):
                fp.write_text(_render_segments(new_segs, trailing_nl=trailing_nl), encoding="utf-8")
                partially_folded.append(rel)
                hunks_folded += folded_here
            remaining.append(rel)
            continue

        if ext != ".py":
            remaining.append(rel)
            continue

        # Python Step 1: Try whole-file `:1:`/`:2:`/`:3:` enclosing-node AST merge first
        # (resolves partial-slice multiline imports, `__all__`, const dicts, and disjoint ClassDef/Module defs)
        r_base = _git(repo_dir, "show", f":1:{rel}")
        r_ours = _git(repo_dir, "show", f":2:{rel}")
        r_theirs = _git(repo_dir, "show", f":3:{rel}")
        if r_base.returncode == 0 and r_ours.returncode == 0 and r_theirs.returncode == 0:
            whole_cand = _try_whole_file_ast_merge(r_base.stdout, r_ours.stdout, r_theirs.stdout)
            if whole_cand is not None:
                fp.write_text(whole_cand, encoding="utf-8")
                _git(repo_dir, "add", "--", rel)
                resolved.append(rel)
                hunks_folded += conflict_count
                continue

        # Python Step 2: Per-hunk partial folding fallback
        new_segs = []
        folded_here = 0
        left_here = 0
        py_preceding: list[str] = []
        for s in segments:
            if s["kind"] == "conflict":
                prev_nb = next((ln for ln in reversed(py_preceding) if ln.strip()), None)
                folded_lines = _try_fold_py_hunk(s["ours"], s["base"], s["theirs"], prev_line=prev_nb)
                if folded_lines is not None:
                    new_segs.append({"kind": "plain", "lines": folded_lines})
                    py_preceding.extend(folded_lines)
                    folded_here += 1
                else:
                    new_segs.append(s)
                    py_preceding.extend(s["ours"])
                    left_here += 1
            else:
                new_segs.append(s)
                py_preceding.extend(s["lines"])

        if folded_here == 0:
            remaining.append(rel)
            continue

        if left_here == 0:
            candidate = _render_segments(new_segs, trailing_nl=trailing_nl)
            if _ANY_MARKER_RE.search(candidate):
                remaining.append(rel)
                continue
            cand_syms = _ast_defined_symbols(candidate)
            if cand_syms is None:
                remaining.append(rel)
                continue
            r_base = _git(repo_dir, "show", f":1:{rel}")
            r_ours = _git(repo_dir, "show", f":2:{rel}")
            r_theirs = _git(repo_dir, "show", f":3:{rel}")
            if r_base.returncode == 0 and r_ours.returncode == 0 and r_theirs.returncode == 0:
                s_base = _ast_defined_symbols(r_base.stdout)
                s_ours = _ast_defined_symbols(r_ours.stdout)
                s_theirs = _ast_defined_symbols(r_theirs.stdout)
                if s_base is None or s_ours is None or s_theirs is None:
                    remaining.append(rel)
                    continue
                added_ours = s_ours - s_base
                added_theirs = s_theirs - s_base
                if not added_ours.isdisjoint(added_theirs) or not (added_ours | added_theirs).issubset(cand_syms):
                    remaining.append(rel)
                    continue
            fp.write_text(candidate, encoding="utf-8")
            _git(repo_dir, "add", "--", rel)
            resolved.append(rel)
            hunks_folded += folded_here
        else:
            # Partial fold: verify both ours- and theirs-substituted versions parse cleanly
            cand_ours = _render_segments(new_segs, trailing_nl=trailing_nl, pick_remaining="ours")
            cand_theirs = _render_segments(new_segs, trailing_nl=trailing_nl, pick_remaining="theirs")
            if _ast_defined_symbols(cand_ours) is not None and _ast_defined_symbols(cand_theirs) is not None:
                fp.write_text(_render_segments(new_segs, trailing_nl=trailing_nl), encoding="utf-8")
                partially_folded.append(rel)
                hunks_folded += folded_here
            remaining.append(rel)

    return {
        "resolved_paths": resolved,
        "partially_folded_paths": partially_folded,
        "remaining_paths": remaining,
        "hunks_folded": hunks_folded,
        "all_resolved": len(remaining) == 0,
    }


def apply_hunk_resolutions(
    repo_dir: Path,
    hunks: list[ConflictHunk],
    resolutions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Splice conflict hunks by stable ID (`H1..Hn`) without requiring verbatim `old_string` repetition.

    Each resolution item accepts:
      - `id`: stable hunk ID (e.g. `"H1"`)
      - `mode`: `"ours"` | `"theirs"` | `"ours+theirs"` | `"patch_ours"` | `"patch_theirs"` | `"replace"`
      - `text`: replacement code (required when `mode == "replace"`)
      - `edits`: list of `{old, new}` targeted edits applied to `ours`/`theirs` (for `patch_ours`/`patch_theirs`)
    """
    by_id = {h.hunk_id: h for h in hunks if h.hunk_id}
    id_by_key = {(h.path, h.fingerprint): h.hunk_id for h in hunks if h.hunk_id and h.fingerprint}
    by_path: dict[str, list[tuple[ConflictHunk, dict[str, Any]]]] = {}
    errors: list[str] = []
    applied: list[str] = []

    for item in resolutions:
        hid = str(item.get("id") or "").strip().upper()
        if hid not in by_id:
            errors.append(f"Unknown hunk id: {hid!r} (valid: {', '.join(sorted(by_id))})")
            continue
        h = by_id[hid]
        by_path.setdefault(h.path, []).append((h, item))

    for rel, pairs in by_path.items():
        fp = repo_dir / rel
        if not fp.is_file():
            errors.append(f"File not found: {rel}")
            continue
        raw = fp.read_text(encoding="utf-8", errors="replace")
        trailing_nl = raw.endswith("\n")
        lines = raw.splitlines(keepends=False)

        # Re-scan live marker blocks so line shifts from earlier Edit/ResolveHunks never break stable IDs
        live_spans: list[tuple[int, int, str, dict[str, Any]]] = []
        occ_counts: dict[str, int] = {}
        cur_start: int | None = None
        for idx0, ln in enumerate(lines):
            if _MARKER_START_RE.match(ln):
                cur_start = idx0
            elif _MARKER_END_RE.match(ln) and cur_start is not None:
                block_txt = "\n".join(lines[cur_start : idx0 + 1])
                parsed = _parse_diff3_blocks(block_txt)
                if parsed and len(parsed) == 1 and parsed[0]["kind"] == "conflict":
                    seg = parsed[0]
                    raw_fp = _hunk_fingerprint(seg["ours"], seg["base"], seg["theirs"], 0)
                    occ = occ_counts.get(raw_fp, 0)
                    occ_counts[raw_fp] = occ + 1
                    fp_hash = _hunk_fingerprint(seg["ours"], seg["base"], seg["theirs"], occ)
                    live_spans.append((cur_start, idx0, fp_hash, seg))
                cur_start = None

        span_by_fp = {fp_hash: (s0, e0, seg) for s0, e0, fp_hash, seg in live_spans}
        span_by_lines = {(s0 + 1, e0 + 1): (s0, e0, seg) for s0, e0, _, seg in live_spans}

        resolved_targets: list[tuple[int, int, ConflictHunk, dict[str, Any], dict[str, Any]]] = []
        for h, item in pairs:
            match = span_by_fp.get(h.fingerprint) if h.fingerprint else None
            if match is None:
                match = span_by_lines.get((h.start_line, h.end_line))
            if match is None:
                errors.append(f"{h.hunk_id} ({rel}:L{h.start_line}-L{h.end_line}) already resolved or markers not found")
                continue
            s0, e0, seg = match
            resolved_targets.append((s0, e0, h, item, seg))

        # Apply bottom-to-top on an in-memory copy so SyntaxError preflight can roll back cleanly
        cand_lines = list(lines)
        file_applied: list[str] = []
        file_errors: list[str] = []

        def _strip_ln_prefix(text: str) -> str:
            return "\n".join(re.sub(r"^\s*\d+:\s?", "", ln) for ln in text.splitlines())

        def _maybe_strip_all_prefixed(text: str) -> str:
            non_blank = [ln for ln in text.splitlines() if ln.strip()]
            if non_blank and all(re.match(r"^\s*\d+:\s", ln) for ln in non_blank):
                return _strip_ln_prefix(text)
            return text

        for s_idx, e_idx, h, item, seg in sorted(resolved_targets, key=lambda t: t[0], reverse=True):
            mode = str(item.get("mode") or ("replace" if "text" in item else "")).strip().lower()
            if mode == "ours":
                rep_lines = list(seg["ours"])
            elif mode == "theirs":
                rep_lines = list(seg["theirs"])
            elif mode in ("ours+theirs", "both"):
                rep_lines = _merge_empty_base_hunk(seg["ours"], seg["theirs"])
            elif mode in ("patch_ours", "patch_theirs"):
                base_side = seg["ours"] if mode == "patch_ours" else seg["theirs"]
                edits_arg = item.get("edits")
                if not isinstance(edits_arg, list) or not edits_arg:
                    file_errors.append(f"{h.hunk_id} mode={mode!r} requires non-empty `edits: [{{old, new}}]`")
                    continue
                patched = "\n".join(base_side)
                patch_err = False
                for ed in edits_arg:
                    if not isinstance(ed, dict) or "old" not in ed or "new" not in ed:
                        file_errors.append(f"{h.hunk_id} invalid edit entry in {mode!r} (need {{old, new}})")
                        patch_err = True
                        break
                    old_s = str(ed["old"])
                    new_s = _maybe_strip_all_prefixed(str(ed["new"]))
                    if old_s == "":
                        patched = (patched + "\n" + new_s) if patched else new_s
                    elif old_s in patched:
                        patched = patched.replace(old_s, new_s, 1)
                    else:
                        stripped_old = _strip_ln_prefix(old_s)
                        if stripped_old and stripped_old in patched:
                            patched = patched.replace(stripped_old, new_s, 1)
                        else:
                            file_errors.append(f"{h.hunk_id} {mode} edit old substring not found: {old_s[:80]!r}")
                            patch_err = True
                            break
                if patch_err:
                    continue
                if _ANY_MARKER_RE.search(patched):
                    file_errors.append(f"{h.hunk_id} patched result still contains conflict markers")
                    continue
                rep_lines = patched.splitlines(keepends=False) if patched else []
            elif mode == "replace":
                rep_text = _maybe_strip_all_prefixed(str(item.get("text") if item.get("text") is not None else ""))
                if _ANY_MARKER_RE.search(rep_text):
                    file_errors.append(f"{h.hunk_id} replacement still contains conflict markers")
                    continue
                rep_lines = rep_text.splitlines(keepends=False) if rep_text else []
            else:
                file_errors.append(
                    f"{h.hunk_id} invalid mode {mode!r} (expected ours|theirs|ours+theirs|patch_ours|patch_theirs|replace)"
                )
                continue
            cand_lines[s_idx : e_idx + 1] = rep_lines
            file_applied.append(h.hunk_id)

        errors.extend(file_errors)
        if not file_applied:
            continue

        cand_text = "\n".join(cand_lines) + ("\n" if trailing_nl else "")
        # Fail-closed Python AST preflight before touching disk (rolls back broken merges immediately)
        if fp.suffix == ".py":
            if not _ANY_MARKER_RE.search(cand_text):
                try:
                    ast.parse(cand_text)
                except SyntaxError as exc:
                    errors.append(
                        f"{rel} SyntaxError at line {exc.lineno}: {exc.msg} (rolled back {', '.join(sorted(file_applied))})"
                    )
                    continue
            else:
                segs_check = _parse_diff3_blocks(cand_text)
                if segs_check is not None:
                    try:
                        ast.parse(_render_segments(segs_check, trailing_nl=trailing_nl, pick_remaining="ours"))
                        ast.parse(_render_segments(segs_check, trailing_nl=trailing_nl, pick_remaining="theirs"))
                    except SyntaxError as exc:
                        errors.append(
                            f"{rel} SyntaxError at line {exc.lineno}: {exc.msg} (rolled back {', '.join(sorted(file_applied))})"
                        )
                        continue

        fp.write_text(cand_text, encoding="utf-8")
        applied.extend(file_applied)

    rem_paths = list_conflict_marker_paths(repo_dir)
    rem_hunks = find_conflict_hunks(repo_dir, rem_paths, id_by_key=id_by_key) if rem_paths else []
    return {
        "applied": sorted(applied),
        "errors": errors,
        "remaining_marker_paths": rem_paths,
        "remaining_hunks": [
            {"id": rh.hunk_id, "path": rh.path, "start_line": rh.start_line, "end_line": rh.end_line}
            for rh in rem_hunks
        ],
    }


def _branch_changed_files(repo_dir: Path, base_commit: str, branch: str) -> list[str]:
    out = _git(repo_dir, "diff", "--name-only", f"{base_commit}..{branch}").stdout.splitlines()
    return [p.strip() for p in out if p.strip()]


def _branch_diff_stat(repo_dir: Path, base_commit: str, branch: str) -> str:
    return _git(repo_dir, "diff", "--stat", f"{base_commit}..{branch}").stdout.strip()


def _branch_unified_diff(
    repo_dir: Path,
    base_commit: str,
    branch: str,
    *,
    exclude_paths: list[str] | None = None,
    max_chars: int = 3500,
) -> str:
    args = ["diff", "-U2", f"{base_commit}..{branch}"]
    if exclude_paths:
        args.append("--")
        args.append(".")
        for ep in exclude_paths:
            args.append(f":!{ep}")
    out = _git(repo_dir, *args).stdout.strip()
    if len(out) <= max_chars:
        return out
    return out[:max_chars] + f"\n... (truncated {len(out) - max_chars} chars)"


def _branch_commit_messages(repo_dir: Path, base_commit: str, branch: str) -> str:
    return _git(repo_dir, "log", "--oneline", "-n", "5", f"{base_commit}..{branch}").stdout.strip()


def _load_board_claims(db_path: Path | None) -> list[dict[str, Any]]:
    if db_path is None or not db_path.is_file():
        return []
    board = DeterministicBoard(db_path=db_path)
    try:
        return list(board.query_claims(limit=12).get("claims") or [])
    except Exception:
        return []
    finally:
        board.close()


def discover_relevant_tests(
    repo_dir: Path,
    changed_files: list[str],
    *,
    db_path: Path | None = None,
    max_files: int = 8,
) -> list[str]:
    """Discover existing repo pytest files relevant to `changed_files` (never touches hidden grading tests)."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(rel: str) -> None:
        clean = rel.strip().lstrip("./")
        if not clean or clean in seen or not clean.endswith(".py"):
            return
        if (repo_dir / clean).is_file():
            seen.add(clean)
            found.append(clean)

    for f in changed_files:
        if f.endswith(".py") and (Path(f).name.startswith("test_") or "/tests/" in f or f.startswith("tests/")):
            _add(f)

    stems: list[str] = []
    for f in changed_files:
        if not f.endswith(".py"):
            continue
        p = Path(f)
        if p.name.startswith("test_") or "/tests/" in f or f.startswith("tests/"):
            continue
        stem = p.stem.lstrip("_").lower()
        if len(stem) >= 4 and stem not in _GENERIC_STEMS:
            stems.append(stem)
        for tok in stem.split("_"):
            if len(tok) >= 4 and tok not in _GENERIC_STEMS and tok not in stems:
                stems.append(tok)

    if stems:
        for test_root_name in ("tests", "test"):
            test_root = repo_dir / test_root_name
            if not test_root.is_dir():
                continue
            for cand in sorted(test_root.rglob("test_*.py")):
                rel = str(cand.relative_to(repo_dir))
                cname = cand.stem.lower()
                if any(st in cname for st in stems):
                    _add(rel)
                    if len(found) >= max_files:
                        return sorted(found)

    _PYTEST_VALUE_FLAGS = frozenset(
        {"--ignore", "--ignore-glob", "--deselect", "-c", "--rootdir", "-o", "-k", "-m", "--confcutdir", "-p", "--basetemp", "--junitxml"}
    )

    def _extract_positive_pytest_paths(cmd: str) -> list[str]:
        # Split shell chains (`&&`, `;`, `||`, `|`) and parse only pytest subcommands with shlex
        out_paths: list[str] = []
        for sub in re.split(r"\s*(?:&&|\|\||;|\|)\s*", cmd):
            if "pytest" not in sub:
                continue
            try:
                toks = shlex.split(sub)
            except ValueError:
                toks = sub.split()
            try:
                p_idx = next(i for i, t in enumerate(toks) if t == "pytest" or t.endswith("/pytest"))
            except StopIteration:
                continue
            skip_next = False
            for tok in toks[p_idx + 1 :]:
                if skip_next:
                    skip_next = False
                    continue
                if tok in _PYTEST_VALUE_FLAGS:
                    skip_next = True
                    continue
                if tok.startswith("-"):
                    continue
                # Strip ::test_name nodeid suffix
                clean_tok = tok.split("::", 1)[0].strip().lstrip("./")
                if re.match(r"^tests?/[A-Za-z0-9_./-]+\.py$", clean_tok):
                    out_paths.append(clean_tok)
        return out_paths

    if db_path is not None and db_path.is_file() and len(found) < max_files:
        board = DeterministicBoard(db_path=db_path)
        try:
            with board.store.tx() as conn:
                rows = conn.execute(
                    "SELECT summary FROM events WHERE kind = 'test' ORDER BY seq DESC LIMIT 60"
                ).fetchall()
            for row in rows:
                summary = str(row["summary"] or "")
                for tpath in _extract_positive_pytest_paths(summary):
                    _add(tpath)
                    if len(found) >= max_files:
                        break
        except Exception:
            pass
        finally:
            board.close()

    return sorted(found[:max_files])


def verify_merged_tree(
    repo_dir: Path,
    changed_files: list[str],
    python_bin: str,
    *,
    test_files: list[str] | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Run zero-LLM syntax (`py_compile`) + repo `pytest` verification on the merged working tree."""
    env = dict(os.environ)
    for leaked_var in ("VISUAL", "EDITOR", "GIT_EDITOR", "PAGER"):
        env.pop(leaked_var, None)
    py_dir = str(Path(python_bin).parent)
    env["PATH"] = f"{py_dir}{os.pathsep}{env.get('PATH', '')}"
    py_paths = [str(repo_dir)]
    if (repo_dir / "src").is_dir():
        py_paths.insert(0, str(repo_dir / "src"))
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    py_changed = [f for f in changed_files if f.endswith(".py") and (repo_dir / f).is_file()]
    if py_changed:
        comp = subprocess.run(
            [python_bin, "-m", "py_compile", *py_changed],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        if comp.returncode != 0:
            out = ((comp.stdout or "") + "\n" + (comp.stderr or "")).strip()
            return {
                "passed": False,
                "stage": "py_compile",
                "cmd": f"{python_bin} -m py_compile {' '.join(py_changed)}",
                "returncode": comp.returncode,
                "output": out[-2500:],
            }

    targets = [f for f in (test_files or []) if (repo_dir / f).is_file()]
    cmd_list = [python_bin, "-m", "pytest", *targets, "-q", "--tb=short"] if targets else [python_bin, "-m", "pytest", "-q", "--tb=short"]
    cmd_str = " ".join(cmd_list)
    try:
        res = subprocess.run(
            cmd_list,
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        return {
            "passed": res.returncode == 0,
            "stage": "pytest",
            "cmd": cmd_str,
            "returncode": res.returncode,
            "output": out[-2500:],
        }
    except subprocess.TimeoutExpired:
        return {
            "passed": False,
            "stage": "pytest",
            "cmd": cmd_str,
            "returncode": 124,
            "output": f"pytest timed out after {int(timeout)}s",
        }


def _extract_conflict_snippets(
    repo_dir: Path,
    hunks: list[dict[str, Any]],
    *,
    context_lines: int = 12,
    max_total_chars: int = 36000,
    full_file_max_lines: int = 600,
) -> list[str]:
    """Return tagged conflict views for single-pass `ResolveHunks`.

    - Uses greedy per-file allocation (non-test files smallest-first): each conflicted file with
      `<= full_file_max_lines` is inlined in full while budget allows, so one oversized file never
      forces small conflicted files back to clipped windows.
    - Omits `123: ` line-number prefixes inside `<<<<<<<`..`>>>>>>>` marker blocks so `patch_ours`/`patch_theirs`
      substrings copy verbatim without line-number mismatch errors.
    - Oversized files or budget overflow fall back to `±context_lines` hunk windows (12 -> 6 -> 3 -> 1).
    """
    if not hunks:
        return []
    cache: dict[str, list[str]] = {}
    by_file: dict[str, list[dict[str, Any]]] = {}
    for idx, h in enumerate(hunks, 1):
        rel = str(h.get("path") or "").strip()
        if not rel:
            continue
        if rel not in cache:
            fp = repo_dir / rel
            if fp.is_file() and fp.stat().st_size <= 1_000_000:
                cache[rel] = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        if rel in cache:
            by_file.setdefault(rel, []).append({**h, "_idx": idx})

    def _fmt_window(file_lines: list[str], ws: int, we: int, file_hunks: list[dict[str, Any]]) -> str:
        starts = {int(fh.get("start_line") or 0): fh for fh in file_hunks}
        in_ranges = [(int(fh.get("start_line") or 0), int(fh.get("end_line") or 0)) for fh in file_hunks]
        out_l: list[str] = []
        for ln in range(ws, we + 1):
            if ln in starts:
                fh = starts[ln]
                hid = str(fh.get("hunk_id") or f"H{fh['_idx']}")
                out_l.append(f"# >>> [HUNK {hid}: L{fh['start_line']}-L{fh['end_line']}] <<<")
            inside = any(s <= ln <= e for s, e in in_ranges)
            if inside:
                out_l.append(file_lines[ln - 1])
            else:
                out_l.append(f"{ln:4d}: {file_lines[ln - 1]}")
        return "\n".join(out_l)

    def _is_test(rel: str) -> bool:
        p = Path(rel)
        return p.name.startswith("test_") or "/tests/" in rel or rel.startswith("tests/")

    def _window_blocks(rel: str, file_hunks: list[dict[str, Any]], ctx: int) -> list[str]:
        file_lines = cache[rel]
        total_lines = len(file_lines)
        wblocks: list[str] = []
        for fh in file_hunks:
            s = int(fh.get("start_line") or 0)
            e = int(fh.get("end_line") or 0)
            hid = str(fh.get("hunk_id") or f"H{fh['_idx']}")
            if s <= 0 or e < s:
                continue
            ws = max(1, s - ctx)
            we = min(total_lines, e + ctx)
            excerpt = _fmt_window(file_lines, ws, we, [fh])
            wblocks.append(f"### [HUNK {hid}: `{rel}` L{s}-L{e}] (context L{ws}-L{we})\n```\n{excerpt}\n```")
        return wblocks

    def _build_greedy(ctx: int, allow_full: bool) -> tuple[list[str], int]:
        # Reserve window cost for all files first, then greedily upgrade eligible files to full inline
        win_map: dict[str, list[str]] = {rel: _window_blocks(rel, fh, ctx) for rel, fh in by_file.items()}
        full_set: set[str] = set()
        if allow_full:
            base_cost = sum(sum(len(b) for b in blks) for blks in win_map.values())
            candidates = sorted(
                by_file.keys(),
                key=lambda r: (_is_test(r), len(cache[r]), r),
            )
            cur_cost = base_cost
            for rel in candidates:
                file_lines = cache[rel]
                if len(file_lines) > full_file_max_lines:
                    continue
                file_hunks = by_file[rel]
                ids = ", ".join(str(fh.get("hunk_id") or f"H{fh['_idx']}") for fh in file_hunks)
                excerpt = _fmt_window(file_lines, 1, len(file_lines), file_hunks)
                fblk = f"### Full Conflicted File `{rel}` ({len(file_lines)} lines; hunks: {ids})\n```\n{excerpt}\n```"
                wcost = sum(len(b) for b in win_map[rel])
                if cur_cost - wcost + len(fblk) <= max_total_chars:
                    full_set.add(rel)
                    win_map[rel] = [fblk]
                    cur_cost = cur_cost - wcost + len(fblk)
        blocks: list[str] = []
        for rel in by_file:
            blocks.extend(win_map[rel])
        return blocks, sum(len(b) for b in blocks)

    for allow_full, ctx in ((True, context_lines), (True, 6), (True, 3), (False, context_lines), (False, 6), (False, 3), (False, 1)):
        if ctx > context_lines:
            continue
        blocks, total = _build_greedy(ctx, allow_full)
        if total <= max_total_chars:
            return blocks

    blocks, _ = _build_greedy(1, False)
    out: list[str] = []
    used = 0
    for b in blocks:
        if used + len(b) > max_total_chars:
            head = b.splitlines()[0]
            out.append(f"{head}\n_(large hunk truncated; use Read or patch_ours/patch_theirs)_")
        else:
            out.append(b)
            used += len(b)
    return out


def _extract_semantic_merged_files(
    repo_dir: Path,
    base_commit: str,
    all_changed: list[str],
    verification_failure: str,
    *,
    max_total_chars: int = 24000,
    full_file_max_lines: int = 450,
) -> list[str]:
    """Inline merged files (or diff vs base for large files) when post-merge verification fails with 0 conflict markers."""
    def _is_test(rel: str) -> bool:
        p = Path(rel)
        return p.name.startswith("test_") or "/tests/" in rel or rel.startswith("tests/")

    vf = verification_failure or ""
    ordered = sorted(
        all_changed,
        key=lambda r: (
            0 if (r in vf or Path(r).name in vf) else 1,
            1 if _is_test(r) else 0,
            r,
        ),
    )
    blocks: list[str] = []
    used = 0
    for rel in ordered:
        fp = repo_dir / rel
        if not fp.is_file() or fp.stat().st_size > 1_000_000:
            continue
        file_lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(file_lines) <= full_file_max_lines:
            body = "\n".join(f"{i:4d}: {ln}" for i, ln in enumerate(file_lines, 1))
            blk = f"### Merged File `{rel}` ({len(file_lines)} lines)\n```\n{body}\n```"
        else:
            diff_out = _git(repo_dir, "diff", "-U12", base_commit, "--", rel).stdout.strip()
            if not diff_out:
                continue
            if len(diff_out) > 8000:
                diff_out = diff_out[:8000] + f"\n... (truncated {len(diff_out) - 8000} chars)"
            blk = f"### Merged Diff `{rel}` (`base..working_tree`, {len(file_lines)} lines)\n```diff\n{diff_out}\n```"
        if used + len(blk) > max_total_chars:
            if not blocks:
                blocks.append(blk[:max_total_chars] + "\n... (truncated)")
            break
        blocks.append(blk)
        used += len(blk)
    return blocks


def _extract_windowed_sibling_diffs(
    repo_dir: Path,
    base_commit: str,
    branch: str,
    windowed_paths: list[str],
    *,
    max_chars: int = 2500,
) -> str:
    """Return compact branch diffs for conflicted files that were too large to inline in full."""
    if not windowed_paths:
        return ""
    args = ["diff", "-U2", f"{base_commit}..{branch}", "--", *windowed_paths]
    out = _git(repo_dir, *args).stdout.strip()
    if len(out) <= max_chars:
        return out
    return out[:max_chars] + f"\n... (truncated {len(out) - max_chars} chars)"


def build_merge_resolution_brief(
    repo_dir: Path,
    *,
    base_commit: str,
    branch_a: str,
    branch_b: str,
    merge_state: dict[str, Any],
    python_bin: str = "pytest",
    db_path: Path | None = None,
    spec_a: str | None = None,
    spec_b: str | None = None,
    test_files: list[str] | None = None,
    verification_failure: str | None = None,
) -> str:
    """Build a compact, non-duplicated merge-resolution brief paired with `ResolveHunks` or semantic `Edit`/`MultiEdit`."""
    paths = list(merge_state.get("conflicting_paths") or [])
    hunks = list(merge_state.get("hunks") or [])
    files_a = _branch_changed_files(repo_dir, base_commit, branch_a)
    files_b = _branch_changed_files(repo_dir, base_commit, branch_b)
    all_changed = sorted(set(files_a + files_b))

    semantic_only = bool(verification_failure and not hunks)
    # Avoid duplicating conflicted hunk bodies: show unified diffs ONLY for non-conflicting modified files
    conflict_set = sorted({str(h.get("path") or "") for h in hunks if h.get("path")} | set(paths))
    diff_cap = 5000 if semantic_only else 3000
    non_conflict_diff_a = _branch_unified_diff(repo_dir, base_commit, branch_a, exclude_paths=conflict_set, max_chars=diff_cap)
    non_conflict_diff_b = _branch_unified_diff(repo_dir, base_commit, branch_b, exclude_paths=conflict_set, max_chars=diff_cap)

    resolved_tests = (
        list(test_files)
        if test_files is not None
        else discover_relevant_tests(repo_dir, all_changed, db_path=db_path)
    )

    lines: list[str] = [
        f"Merge resolver for `{branch_a}` (`HEAD`) + `{branch_b}` (incoming). Combine BOTH features cleanly.",
        "",
        "## Conflicted Hunks",
    ]
    if hunks:
        for idx, h in enumerate(hunks, 1):
            hid = str(h.get("hunk_id") or f"H{idx}")
            lines.append(f"- `{hid}`: `{h['path']}` L{h['start_line']}-L{h['end_line']}")
    elif paths:
        for p in paths:
            lines.append(f"- `{p}`")
    else:
        lines.append("- Zero textual conflict markers remain (post-merge verification failure below).")

    if verification_failure:
        lines.extend(
            [
                "",
                "## Post-Merge Verification Failure",
                f"```\n{verification_failure.strip()[:2500]}\n```",
            ]
        )

    windowed_conflicts: list[str] = []
    if semantic_only:
        sem_blocks = _extract_semantic_merged_files(repo_dir, base_commit, all_changed, verification_failure or "")
        if sem_blocks:
            lines.append("")
            lines.append("## Merged Files (Current Working Tree)")
            lines.extend(sem_blocks)
    else:
        snippets = _extract_conflict_snippets(repo_dir, hunks)
        if snippets:
            lines.append("")
            lines.append("## Inline `diff3` Conflict Snippets")
            lines.extend(snippets)
            joined_snips = "\n".join(snippets)
            windowed_conflicts = [
                p for p in conflict_set if f"### Full Conflicted File `{p}`" not in joined_snips
            ]

    if non_conflict_diff_a or non_conflict_diff_b:
        heading = "## Branch Diffs (`base..branch`)" if semantic_only else "## Non-Conflict Sibling Diffs"
        lines.extend(["", heading])
        if non_conflict_diff_a:
            lines.append(f"### `{branch_a}`\n```diff\n{non_conflict_diff_a}\n```")
        if non_conflict_diff_b:
            lines.append(f"### `{branch_b}`\n```diff\n{non_conflict_diff_b}\n```")

    if windowed_conflicts:
        win_diff_a = _extract_windowed_sibling_diffs(repo_dir, base_commit, branch_a, windowed_conflicts, max_chars=2500)
        win_diff_b = _extract_windowed_sibling_diffs(repo_dir, base_commit, branch_b, windowed_conflicts, max_chars=2500)
        if win_diff_a or win_diff_b:
            lines.extend(["", "## Full-File Branch Diffs for Windowed Conflicted Files"])
            if win_diff_a:
                lines.append(f"### `{branch_a}` (`{', '.join(windowed_conflicts)}`)\n```diff\n{win_diff_a}\n```")
            if win_diff_b:
                lines.append(f"### `{branch_b}` (`{', '.join(windowed_conflicts)}`)\n```diff\n{win_diff_b}\n```")

    claims = _load_board_claims(db_path)
    if claims:
        lines.append("")
        lines.append("## Shared Worker Interface Notes")
        for c in claims[:6]:
            lines.append(f"- {c.get('agent_id', 'worker')} ({c.get('topic', '')}): {str(c.get('claim', ''))[:180]}")

    if spec_a:
        lines.extend(["", f"## Feature 1 Spec (`{branch_a}` / `HEAD`)", spec_a.strip()])
    if spec_b:
        lines.extend(["", f"## Feature 2 Spec (`{branch_b}` / incoming)", spec_b.strip()])

    pytest_cmd = (
        f"{python_bin} -m pytest {' '.join(resolved_tests)} -q"
        if resolved_tests
        else f"{python_bin} -m pytest -q"
    )
    if semantic_only:
        lines.extend(
            [
                "",
                "## Fast Single-Pass Semantic Repair Instructions",
                "1. Zero conflict markers remain (`ResolveHunks` is NOT needed). Diagnose the post-merge test failure from the merged file(s) and branch diffs above and fix it in Turn 1 using `Edit` or `MultiEdit`.",
                "2. Preserve BOTH features' parameters, logic, exports (`__all__`), and tests. Keep your reply concise (no prose).",
                f"3. Do NOT run `pytest`, `git add`, `git commit`, or `git status` — after your edit, the harness runs `{pytest_cmd}` and commits automatically.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "## Fast Single-Pass Instructions",
                "1. Call `ResolveHunks` in Turn 1 with an entry for EVERY `[HUNK Hk]` above (`mode='ours'`, `'theirs'`, `'ours+theirs'`, `'patch_ours'`/`'patch_theirs'` with compact `edits: [{old, new}]` for large hunks so you never re-emit unchanged code, or `'replace'` with ONLY the merged lines for small hunks). Use `Edit` only if a non-conflict line outside a hunk also needs adjustment.",
                "2. Preserve BOTH features' parameters, logic, exports (`__all__`), and tests. Keep your reply concise (no prose).",
                f"3. Do NOT run `pytest`, `git add`, `git commit`, or `git status` — once zero markers remain, the harness runs `{pytest_cmd}` and commits automatically.",
            ]
        )
    return "\n".join(lines)
