"""Unified thin sidecar + MCP server interface for Modes 1-3 (build | research | paprika).

Consolidates the three bespoke Mode 1/2/3 harness wiring layers (`BuildSwarmBoardServer`,
`run_research_swarm`, `run_paprika_swarm`) onto one mode-parameterized HTTP sidecar and
JSON-RPC 2.0 MCP interface backed by the lock-free Pillar 1-4 `CloudBoardPool`.

Security defaults:
- Binds strictly to loopback (`127.0.0.1`) unless a bearer token is configured.
- Preserves strict `admin` vs `hook` token separation (hooks cannot invoke admin-only
  operations, force-release peer leases, or probe unknown non-default boards).
- Enforces mode isolation when configured with a restricted `mode` / `allowed_modes`.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
import fnmatch
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import hashlib
from http.client import HTTPConnection
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Mapping, Sequence, TextIO
import urllib.error
import urllib.parse
import urllib.request

from swarm_coordinator.cloud_board_server import CloudBoardPool, LOOPBACK_HOSTS, create_cloud_board_server
from swarm_coordinator.decision_board import (
    P2_DECISION_CALIBRATION,
    _is_ast_only_encoder,
    make_decision_slot_factory,
)
from swarm_coordinator.git_snoop import detect_git_command, normalize_repo_path, resolve_repo_context
from swarm_coordinator.hooks import (
    EDIT_TOOLS,
    READ_TOOLS,
    TEST_TOOLS,
    _extract_tool_output,
    _test_attempt_status,
)
from swarm_coordinator.modes.paprika_mode import (
    DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS,
    extract_paprika_file_contracts,
    find_drifted_asset_match,
    gate_paprika_worker_commit,
    normalize_scale_unit,
    sync_paprika_file_to_board,
    compute_aabb_overlap,
)
from swarm_coordinator.modes.research_mode import (
    DEFAULT_BRIEFING_MAX_TOKENS,
    extract_line_anchored_facts,
    normalize_source_key,
)
from swarm_coordinator.rcu_overlay import (
    PY_OVERLAY_EXTENSIONS,
    RCUOverlayStore,
    TS_JS_OVERLAY_EXTENSIONS,
    VERIFY_OVERLAY_EXTENSIONS,
    caller_owned_paths,
    collect_worktree_modified_paths,
    materialize_ts_rcu_overlays,
    resolve_read_through_file,
    restore_ts_rcu_overlays,
)
from swarm_coordinator.symbols import extract_file_surface
from swarm_coordinator.witness_abi import (
    WitnessABIStore,
    compute_abi_surface,
    extract_and_publish_witnesses_for_worktree,
    format_compact_read_witness_deltas,
    format_witness_briefing,
)
from swarm_coordinator.smat_lifecycle import (
    DEFAULT_WAIT_TTL_S,
    HARD_MAX_WAIT_TTL_S,
    SMATLifecycleConfig,
    SMATLifecycleError,
    SMATLifecycleManager,
)
from swarm_coordinator.subprocess_priority import deprioritize_command

VALID_MODES: tuple[str, ...] = ("build", "research", "paprika")
MODE_ALIASES: dict[str, str] = {"paprika3d": "paprika"}
CLI_MODES: tuple[str, ...] = ("build", "research", "paprika", "paprika3d")
DEFAULT_SIDECAR_PROFILE: str = "b0-minimal"
VALID_SIDECAR_PROFILES: tuple[str, ...] = ("b0-minimal", "legacy-hash")

_SIDECAR_TEST_CMD_RE = re.compile(
    r"\b(?:pytest|tsc|vitest|jest|unittest)\b|\b(?:bun|npm|pnpm|yarn|cargo|go)\s+test\b",
    re.IGNORECASE,
)
_TS_VERIFY_CMD_RE = re.compile(
    r"\b(?:tsc|vitest|jest)\b|\b(?:bun|npm|pnpm|yarn)\s+test\b",
    re.IGNORECASE,
)
_PY_VERIFY_CMD_RE = re.compile(
    r"\b(?:pytest|unittest|mypy|pyright|ruff)\b",
    re.IGNORECASE,
)
_SHELL_SEG_SPLIT_RE = re.compile(r"(?:&&|\|\||[;|\n])")
_RUFF_FORMAT_RE = re.compile(r"\bruff\s+format\b", re.IGNORECASE)
_RUFF_CHECK_DIFF_RE = re.compile(r"(?:^|\s)--(?:check|diff)(?=\s|$)", re.IGNORECASE)
_RUFF_FIX_RE = re.compile(r"\bruff\b[^\n;&|]*--(?:fix|fix-only|unsafe-fixes)\b", re.IGNORECASE)
_TS_ERROR_RE = re.compile(r"\berror\s+TS\d+:", re.IGNORECASE)
_GIT_MUTATE_RE = re.compile(
    r"\bgit\s+(?:add|commit|stage|reset|checkout|merge|rebase|cherry-pick)\b",
    re.IGNORECASE,
)
_CONTRACT_EXTENSIONS: frozenset[str] = frozenset({
    ".py",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
})


def _is_sidecar_test_command(cmd: str) -> bool:
    return bool(cmd and _SIDECAR_TEST_CMD_RE.search(cmd))


def _is_ts_verify_command(cmd: str) -> bool:
    return bool(cmd and _TS_VERIFY_CMD_RE.search(cmd))


def _is_ruff_mutating(cmd: str) -> bool:
    for seg in _SHELL_SEG_SPLIT_RE.split(cmd):
        if _RUFF_FIX_RE.search(seg):
            return True
        if _RUFF_FORMAT_RE.search(seg) and not _RUFF_CHECK_DIFF_RE.search(seg):
            return True
    return False


def _is_py_verify_command(cmd: str) -> bool:
    if not cmd or _is_ruff_mutating(cmd):
        return False
    return bool(_PY_VERIFY_CMD_RE.search(cmd))


def _verify_overlay_extensions(cmd: str) -> frozenset[str]:
    exts: set[str] = set()
    if _is_ts_verify_command(cmd):
        exts.update(TS_JS_OVERLAY_EXTENSIONS)
    if _is_py_verify_command(cmd):
        exts.update(PY_OVERLAY_EXTENSIONS)
    return frozenset(exts)


_STUB_ZERO_PASSED_RE = re.compile(
    r"(?:collected\s+0\s+items|no\s+tests\s+ran|\b0\s+passed\b|\b0\s+passing\b|tests?:\s*0\s+passed)",
    re.IGNORECASE,
)
_POSITIVE_PASSED_RE = re.compile(
    r"\b[1-9]\d*\s+(?:passed|passing|pass)\b|Ran\s+[1-9]\d*\s+tests?",
    re.IGNORECASE,
)
_SKIPPED_ONLY_SUMMARY_RE = re.compile(
    r"\b[1-9]\d*\s+(?:skipped|xfailed|deselected)\b",
    re.IGNORECASE,
)


_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_GLOBAL_VALUE_FLAGS: frozenset[str] = frozenset({
    "-c",
    "-C",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
})
_GIT_UNSAFE_MUTATE_SUBCMDS: frozenset[str] = frozenset({
    "reset",
    "checkout",
    "switch",
    "merge",
    "rebase",
    "cherry-pick",
    "pull",
    "restore",
    "clean",
    "stash",
    "am",
    "revert",
    "bisect",
    "apply",
})
_GIT_COMMIT_VALUE_FLAGS: frozenset[str] = frozenset({
    "-m",
    "-F",
    "-C",
    "-c",
    "-t",
    "-u",
    "-S",
    "--message",
    "--file",
    "--reuse-message",
    "--reedit-message",
    "--template",
    "--untracked-files",
    "--author",
    "--date",
    "--cleanup",
    "--fixup",
    "--squash",
    "--trailer",
    "--gpg-sign",
})
_GIT_COMMIT_UNSAFE_FLAGS: frozenset[str] = frozenset({
    "-a",
    "--all",
    "-p",
    "--patch",
    "-i",
    "--include",
    "-o",
    "--only",
    "--interactive",
    "--pathspec-from-file",
})
_GIT_ADD_UNSAFE_FLAGS: frozenset[str] = frozenset({
    "-A",
    "--all",
    "-u",
    "--update",
    "-p",
    "--patch",
    "-i",
    "--interactive",
    "-e",
    "--edit",
    "--pathspec-from-file",
})


def _strip_shell_wrappers(tokens: list[str]) -> list[str]:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = PurePosixPath(tok).name
        if base in ("command", "time"):
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                idx += 1
            continue
        if base == "env":
            idx += 1
            while idx < len(tokens):
                cur = tokens[idx]
                if cur in ("-u", "--unset", "-C", "--chdir") and idx + 1 < len(tokens):
                    idx += 2
                    continue
                if cur.startswith("-") or _ENV_ASSIGN_RE.match(cur):
                    idx += 1
                    continue
                break
            continue
        break
    return tokens[idx:]


def _parse_git_segment(tokens: list[str]) -> tuple[str, list[str], list[str]] | None:
    stripped = _strip_shell_wrappers(tokens)
    if not stripped or PurePosixPath(stripped[0]).name != "git":
        return None
    idx = 1
    chdirs: list[str] = []
    while idx < len(stripped):
        tok = stripped[idx]
        if tok == "--":
            return None
        if tok == "-C" and idx + 1 < len(stripped):
            chdirs.append(stripped[idx + 1])
            idx += 2
            continue
        if tok.startswith("-C") and len(tok) > 2:
            chdirs.append(tok[2:])
            idx += 1
            continue
        if tok in _GIT_GLOBAL_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok.lower(), stripped[idx + 1 :], chdirs
    return None


def _resolve_safe_git_pathspec(root_resolved: Path, raw: str, *, base_dir: Path | None = None) -> str | None:
    if not raw or raw in (".", "./", "..", "../", "/") or raw.startswith(":("):
        return None
    if any(ch in raw for ch in "*?["):
        return None
    anchor = root_resolved if base_dir is None else base_dir
    cand = Path(raw)
    full = cand.resolve() if cand.is_absolute() else (anchor / cand).resolve()
    try:
        rel = full.relative_to(root_resolved).as_posix()
    except ValueError:
        return None
    if not rel or rel == "." or full.is_dir():
        return None
    return rel


def _is_mutating_formatter_segment(tokens: list[str]) -> bool:
    """Return True when a shell segment invokes an in-place formatter/fixer that could mutate overlays."""
    stripped = _strip_shell_wrappers(tokens)
    if not stripped:
        return False
    prog = PurePosixPath(stripped[0]).name.lower()
    args = stripped[1:]
    if prog in ("python", "python3") and len(args) >= 2 and args[0] == "-m":
        prog = args[1].lower()
        args = args[2:]
    elif prog in ("uv", "poetry", "pdm", "pipenv", "npx", "bunx", "pnpm", "yarn") and args:
        if args[0] in ("run", "exec") and len(args) >= 2:
            prog = PurePosixPath(args[1]).name.lower()
            args = args[2:]
        else:
            prog = PurePosixPath(args[0]).name.lower()
            args = args[1:]
    flags = {a for a in args if a.startswith("-")}
    if prog == "ruff":
        if args and args[0] == "format":
            return "--check" not in flags and "--diff" not in flags
        if args and args[0] == "check":
            return "--fix" in flags or "--fix-only" in flags
        return False
    if prog in ("black", "isort"):
        return "--check" not in flags and "--check-only" not in flags and "--diff" not in flags
    if prog == "prettier":
        return "--write" in flags or "-w" in flags
    if prog == "eslint":
        return "--fix" in flags or "--fix-type" in flags
    if prog == "biome":
        return "--write" in flags or "--apply" in flags or "--apply-unsafe" in flags
    if prog == "gofmt":
        return "-w" in flags
    if prog == "cargo" and args and args[0] == "fmt":
        return "--check" not in flags
    if prog == "sed":
        return any(a == "-i" or a.startswith("-i") or a == "--in-place" or a.startswith("--in-place=") for a in args)
    return False


def _classify_shell_verify_command(
    wt_root: Path,
    cmd: str,
) -> tuple[bool, bool, frozenset[str], list[str], set[str]]:
    """Classify a compound shell command for PreToolUse RCU overlay handling.

    Returns ``(has_git_mutation, has_unsafe_git_mutation, verify_exts, explicit_seeds, extra_owned)``.
    Read-only git prefixes (e.g. ``git status && bun test``) and targeted file-only ``git add``
    or non-``-a`` ``git commit`` paired with a verify subcommand still allow scoped peer overlays
    to materialize cleanly, while broad/working-tree-mutating git operations (e.g. ``git add -A``,
    ``git add .``, ``git commit -a``, ``git checkout``, ``git reset``) force overlay restoration
    so peer overlays can never be staged, committed, or clobbered.
    """
    has_git_mutation = False
    has_unsafe_git_mutation = False
    verify_exts: set[str] = set()
    explicit_seeds: list[str] = []
    seen_seeds: set[str] = set()
    extra_owned: set[str] = set()
    root_resolved = wt_root.resolve()
    current_cwd: Path | None = root_resolved

    for raw_seg in _SHELL_SEG_SPLIT_RE.split(cmd):
        seg = raw_seg.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        stripped = _strip_shell_wrappers(tokens)
        if stripped and stripped[0] in ("cd", "pushd", "popd"):
            if stripped[0] == "cd" and len(stripped) == 2 and not stripped[1].startswith("-") and "$" not in stripped[1]:
                base = current_cwd if current_cwd is not None else root_resolved
                cand_dir = Path(stripped[1])
                next_dir = cand_dir.resolve() if cand_dir.is_absolute() else (base / cand_dir).resolve()
                try:
                    next_dir.relative_to(root_resolved)
                    current_cwd = next_dir
                except ValueError:
                    current_cwd = None
            else:
                current_cwd = None
            continue
        git_parsed = _parse_git_segment(tokens)
        if git_parsed is not None:
            subcmd, args, chdirs = git_parsed
            effective_cwd = current_cwd
            for chdir in chdirs:
                if effective_cwd is None or "$" in chdir:
                    effective_cwd = None
                    break
                c_path = Path(chdir)
                next_dir = c_path.resolve() if c_path.is_absolute() else (effective_cwd / c_path).resolve()
                try:
                    next_dir.relative_to(root_resolved)
                    effective_cwd = next_dir
                except ValueError:
                    effective_cwd = None
                    break
            if subcmd in _GIT_UNSAFE_MUTATE_SUBCMDS:
                has_git_mutation = True
                has_unsafe_git_mutation = True
            elif subcmd in ("add", "stage"):
                has_git_mutation = True
                after_dd = False
                pathspecs: list[str] = []
                i = 0
                while i < len(args):
                    arg = args[i]
                    if not after_dd and arg == "--":
                        after_dd = True
                        i += 1
                        continue
                    if not after_dd and arg.startswith("-"):
                        if arg in _GIT_ADD_UNSAFE_FLAGS or arg.startswith("--pathspec-from-file="):
                            has_unsafe_git_mutation = True
                        elif arg == "--chmod":
                            i += 1
                        elif not arg.startswith("--") and any(ch in arg[1:] for ch in "Aupie"):
                            has_unsafe_git_mutation = True
                        i += 1
                        continue
                    pathspecs.append(arg)
                    i += 1
                if not pathspecs or effective_cwd is None:
                    has_unsafe_git_mutation = True
                else:
                    for raw_p in pathspecs:
                        rel = _resolve_safe_git_pathspec(root_resolved, raw_p, base_dir=effective_cwd)
                        if rel is None:
                            has_unsafe_git_mutation = True
                        else:
                            extra_owned.add(rel)
            elif subcmd == "commit":
                has_git_mutation = True
                after_dd = False
                pathspecs = []
                i = 0
                while i < len(args):
                    arg = args[i]
                    if not after_dd and arg == "--":
                        after_dd = True
                        i += 1
                        continue
                    if not after_dd and arg.startswith("-"):
                        if arg in _GIT_COMMIT_UNSAFE_FLAGS or arg.startswith("--pathspec-from-file="):
                            has_unsafe_git_mutation = True
                        elif arg in _GIT_COMMIT_VALUE_FLAGS:
                            i += 1
                        elif not arg.startswith("--"):
                            short = arg[1:]
                            for pos, ch in enumerate(short):
                                if ch in "apio":
                                    has_unsafe_git_mutation = True
                                elif ch in "mFCctuS":
                                    if pos == len(short) - 1:
                                        i += 1
                                    break
                        i += 1
                        continue
                    pathspecs.append(arg)
                    i += 1
                if pathspecs and effective_cwd is None:
                    has_unsafe_git_mutation = True
                else:
                    for raw_p in pathspecs:
                        rel = _resolve_safe_git_pathspec(root_resolved, raw_p, base_dir=effective_cwd)
                        if rel is None:
                            has_unsafe_git_mutation = True
                        else:
                            extra_owned.add(rel)
            continue

        if _GIT_MUTATE_RE.search(seg) or detect_git_command(seg) is not None:
            has_git_mutation = True
            has_unsafe_git_mutation = True
            continue

        if _is_mutating_formatter_segment(tokens):
            has_unsafe_git_mutation = True
            continue

        seg_exts = _verify_overlay_extensions(seg)
        if seg_exts:
            verify_exts.update(seg_exts)
            for seed in _extract_explicit_verify_file_seeds(wt_root, seg):
                if seed not in seen_seeds:
                    seen_seeds.add(seed)
                    explicit_seeds.append(seed)

    return has_git_mutation, has_unsafe_git_mutation, frozenset(verify_exts), explicit_seeds, extra_owned


def _extract_explicit_verify_file_seeds(wt_root: Path, cmd: str) -> list[str]:
    """Extract explicit source/test file targets named in a shell verification command (never directories)."""
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        tokens = cmd.split()
    seeds: list[str] = []
    seen: set[str] = set()
    root_resolved = wt_root.resolve()
    for tok in tokens:
        if not tok or tok.startswith("-"):
            continue
        raw = tok.split("::", 1)[0].strip()
        if not raw:
            continue
        if PurePosixPath(raw.replace("\\", "/")).suffix.lower() not in VERIFY_OVERLAY_EXTENSIONS:
            continue
        cand = Path(raw)
        full = cand.resolve() if cand.is_absolute() else (root_resolved / cand).resolve()
        try:
            rel = full.relative_to(root_resolved).as_posix()
        except ValueError:
            continue
        if full.is_file() and rel not in seen:
            seen.add(rel)
            seeds.append(rel)
    return seeds


def _is_safe_linear_regex(pattern: str) -> bool:
    """Return True iff *pattern* parses cleanly with no nested quantifiers or backreferences."""
    if not pattern or len(pattern) > 256:
        return False
    try:
        import re._parser as _re_parser  # type: ignore[import-not-found]
    except Exception:
        import sre_parse as _re_parser  # type: ignore[no-redef]
    try:
        parsed = _re_parser.parse(pattern)
    except re.error:
        return False

    _REPEAT_OPS = {_re_parser.MAX_REPEAT, _re_parser.MIN_REPEAT}
    if hasattr(_re_parser, "POSSESSIVE_REPEAT"):
        _REPEAT_OPS.add(_re_parser.POSSESSIVE_REPEAT)

    repeat_count = 0
    unbounded_repeats = 0

    def _walk(nodes: Any, in_repeat: bool, opt_depth: int) -> bool:
        nonlocal repeat_count, unbounded_repeats
        for op, av in nodes:
            if op == _re_parser.GROUPREF or op == _re_parser.GROUPREF_EXISTS:
                return False
            if op in _REPEAT_OPS:
                repeat_count += 1
                if repeat_count > 8:
                    return False
                is_multi = av[1] == _re_parser.MAXREPEAT or int(av[1]) > 1
                if is_multi:
                    if in_repeat:
                        return False
                    if av[1] == _re_parser.MAXREPEAT:
                        unbounded_repeats += 1
                        if unbounded_repeats > 2:
                            return False
                next_opt = opt_depth if is_multi else opt_depth + 1
                if next_opt > 1:
                    return False
                if not _walk(av[2], in_repeat or is_multi, next_opt):
                    return False
            elif op == _re_parser.SUBPATTERN:
                if not _walk(av[3], in_repeat, opt_depth):
                    return False
            elif op == _re_parser.BRANCH:
                if in_repeat:
                    return False
                for branch in av[1]:
                    if not _walk(branch, in_repeat, opt_depth):
                        return False
            elif op in (_re_parser.ASSERT, _re_parser.ASSERT_NOT):
                if not _walk(av[1], in_repeat, opt_depth):
                    return False
        return True

    return _walk(parsed, False, 0)


def _match_peer_new_files_for_discovery(
    wt_root: Path,
    *,
    rcu_store: RCUOverlayStore,
    agent_id: str,
    tool_name: str,
    tool_input: Mapping[str, Any],
    max_entries: int = 8,
) -> tuple[list[dict[str, Any]], int]:
    """Match peer-created RCU files for ``Glob`` / ``Grep`` read-only union discovery."""
    pinned = rcu_store.pin_generation()
    if pinned is None or not pinned.files:
        return [], 0
    candidate_paths = [
        rel
        for rel, ent in pinned.files.items()
        if not ent.deleted
        and ent.agent_id != agent_id
        and (ent.is_new_file or not (wt_root / rel).exists())
    ]
    if not candidate_paths:
        return [], pinned.generation
    owned = caller_owned_paths(wt_root, pathspecs=candidate_paths)
    new_idx = pinned.new_files_index(wt_root, exclude_agent_id=agent_id, owned_paths=owned)
    if not new_idx:
        return [], pinned.generation

    raw_dir = str(tool_input.get("path") or tool_input.get("directory") or "").strip()
    rel_prefix = normalize_repo_path(raw_dir, cwd=str(wt_root)) if raw_dir and raw_dir not in (".", "./") else ""
    pattern = str(tool_input.get("pattern") or tool_input.get("glob") or "").strip()

    matched: list[dict[str, Any]] = []
    regex: re.Pattern[str] | None = None
    if tool_name == "Grep" and _is_safe_linear_regex(pattern):
        try:
            regex = re.compile(pattern)
        except re.error:
            regex = None

    for entry in new_idx:
        rel_p = str(entry.get("path") or "")
        if not rel_p:
            continue
        if rel_prefix and not (rel_p == rel_prefix or rel_p.startswith(f"{rel_prefix}/")):
            continue
        if tool_name == "Glob":
            if pattern:
                fname = PurePosixPath(rel_p).name
                pat_norm = pattern.lstrip("./")
                if not (
                    fnmatch.fnmatch(rel_p, pat_norm)
                    or fnmatch.fnmatch(fname, pat_norm)
                    or (pat_norm.startswith("**/") and fnmatch.fnmatch(rel_p, pat_norm[3:]))
                ):
                    continue
        elif tool_name == "Grep":
            if pattern:
                haystack_parts = [
                    rel_p,
                    " ".join(str(s) for s in (entry.get("symbols") or ())),
                    " ".join(str(s) for s in (entry.get("signatures") or ())),
                ]
                fp = pinned.file_path(rel_p)
                if fp is not None:
                    try:
                        haystack_parts.append(fp.read_text(encoding="utf-8", errors="replace")[:32768])
                    except OSError:
                        pass
                haystack = "\n".join(haystack_parts)
                if regex is not None:
                    chunks: list[list[str]] = [[]]
                    for ln in haystack.splitlines():
                        if len(ln) > 4096:
                            if chunks[-1]:
                                chunks.append([])
                        else:
                            chunks[-1].append(ln)
                    if not any(regex.search("\n".join(c)) for c in chunks if c):
                        continue
                elif pattern.lower() not in haystack.lower():
                    continue
        item = dict(entry)
        fp = pinned.file_path(rel_p)
        if fp is not None:
            item["rcu_overlay_path"] = str(fp)
        matched.append(item)
        if len(matched) >= max_entries:
            break
    return matched, pinned.generation


def _is_green_test_output(
    payload: dict[str, Any],
    cmd: str,
    output: str,
    *,
    failed: bool,
) -> bool:
    if failed:
        return False
    if str(payload.get("status") or "").strip().lower() == "error":
        return False
    text = output or ""
    if re.search(r"\btsc\b", cmd, re.IGNORECASE):
        if _TS_ERROR_RE.search(text):
            return False
    else:
        # Non-stub verification invariant: never treat a 0-passed / all-skipped stub run as green.
        if _STUB_ZERO_PASSED_RE.search(text) and not _POSITIVE_PASSED_RE.search(text):
            return False
        if _SKIPPED_ONLY_SUMMARY_RE.search(text) and not _POSITIVE_PASSED_RE.search(text):
            return False
    return _test_attempt_status(payload, text, failed) == "worked"


def normalize_sidecar_mode(raw: Any) -> str:
    """Normalize mode names, mapping ``paprika3d`` -> ``paprika``."""
    text = str(raw or "").strip().lower()
    return MODE_ALIASES.get(text, text)
SIDECAR_GET_ROUTES = frozenset({
    "/sidecar/health",
    "/sidecar/session/workers",
})
SIDECAR_POST_ROUTES = frozenset({
    "/sidecar/session/register",
    "/sidecar/session/unregister",
    "/sidecar/read",
    "/sidecar/write",
    "/sidecar/lease",
    "/sidecar/check",
    "/sidecar/hook",
})
SIDECAR_MCP_ROUTES = frozenset({"/mcp", "/rpc"})
LIFECYCLE_GET_ROUTES = frozenset({"/lifecycle/status"})
LIFECYCLE_POST_ROUTES = frozenset({
    "/lifecycle/recruit",
    "/lifecycle/wait",
    "/lifecycle/wake",
    "/lifecycle/retire",
    "/lifecycle/status",
})


class ModeIsolationError(PermissionError):
    """Raised when a sidecar request targets a mode outside `allowed_modes`."""


class AuthPermissionError(PermissionError):
    """Raised when a `hook` token attempts an admin-only or unauthorized action."""


class BoardNotFoundError(LookupError):
    """Raised when a `hook` token probes an unknown non-default board_id."""


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    idx = max(0, min(len(ordered) - 1, int(round((q / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 4)


def _latency_summary(values: Sequence[float]) -> tuple[float, float, float]:
    if not values:
        return 0.0, 0.0, 0.0
    ordered = sorted(float(v) for v in values)
    n = len(ordered)
    if n == 1:
        v = round(ordered[0], 4)
        return v, v, v
    p50 = round(ordered[max(0, min(n - 1, int(round(0.50 * (n - 1)))))], 4)
    p95 = round(ordered[max(0, min(n - 1, int(round(0.95 * (n - 1)))))], 4)
    return p50, p95, round(ordered[-1], 4)


class InstrumentedLock:
    """Drop-in wrapper around `DecisionBoardSlot.lock` recording acquisition count & wait ms."""

    def __init__(self, inner: Any | None = None) -> None:
        self._inner = inner if inner is not None else threading.RLock()
        self._rec_lock = threading.Lock()
        self.wait_ms: list[float] = []

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        t0 = time.perf_counter_ns()
        acquired = (
            self._inner.acquire(blocking, timeout)
            if timeout != -1
            else self._inner.acquire(blocking)
        )
        wait_ms = (time.perf_counter_ns() - t0) / 1e6
        if acquired:
            with self._rec_lock:
                self.wait_ms.append(wait_ms)
        return acquired

    def release(self) -> None:
        self._inner.release()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.release()
        return False

    @property
    def acquisitions(self) -> int:
        with self._rec_lock:
            return len(self.wait_ms)

    def reset(self) -> None:
        with self._rec_lock:
            self.wait_ms.clear()


class _DeterministicHashEncoder:
    """Lightweight $0 deterministic vector encoder for local/offline DecisionBoardSlot."""

    def __init__(self, dim: int = 32) -> None:
        self.dim = dim

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for tok in str(text).lower().split():
                idx = hash(tok) % self.dim
                vec[idx] += 1.0
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            out.append([v / norm for v in vec])
        return out

    def embed(self, texts: Sequence[str]) -> Any:
        rows = self.encode(texts)
        try:
            import numpy as np

            if not rows:
                return np.zeros((0, self.dim), dtype=np.float32)
            return np.asarray(rows, dtype=np.float32)
        except ImportError:
            return rows


class _DeterministicNoApiScorer:
    """Zero-API-spend deterministic scorer stub (zero Gemini / external API calls)."""

    read_limit = 8
    last_provider = "scorer-disabled"

    def __init__(self, *, read_limit: int = 8) -> None:
        self.read_limit = int(read_limit)
        self.gemini_calls = 0
        self.external_api_calls = 0

    def relations(self, pairs: Sequence[tuple[str, str]]) -> Any:
        try:
            from memory_filter.codedual import Relation

            num_rel = len(Relation)
            unrelated_idx = list(Relation).index(Relation.UNRELATED)
        except ModuleNotFoundError:
            num_rel = 4
            unrelated_idx = 0

        n = len(pairs)
        try:
            import numpy as np

            out = np.zeros((n, num_rel), dtype=np.float32)
            if n:
                out[:, unrelated_idx] = 1.0
            return out
        except ImportError:
            row = [0.0] * num_rel
            row[unrelated_idx] = 1.0
            return [list(row) for _ in range(n)]

    def relations3(self, pairs: Sequence[tuple[str, str]]) -> Any:
        import numpy as np

        n = len(pairs)
        out = np.zeros((n, 3), dtype=np.float32)
        if n:
            out[:, 0] = 1.0
        return out

    def score(self, *_args: Any, **_kwargs: Any) -> Any:
        if len(_args) >= 2 and isinstance(_args[1], Sequence) and not isinstance(_args[1], (str, bytes)):
            try:
                import numpy as np

                return np.zeros(len(_args[1]), dtype=np.float32)
            except ImportError:
                return [0.0] * len(_args[1])
        return 0.0, ""

    def score_batch(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    def metrics(self) -> dict[str, Any]:
        return {
            "gemini_calls": self.gemini_calls,
            "external_api_calls": self.external_api_calls,
            "successful_batches": 0,
            "mode": "scorer-off",
        }


def _build_sidecar_slot_factory(
    *,
    profile: str = DEFAULT_SIDECAR_PROFILE,
    repo_path: Path | None = None,
    db_path: Path | None = None,
    rcu_store: RCUOverlayStore | None = None,
) -> Any:
    """Build the DecisionBoardSlot factory for the requested sidecar runtime profile.

    Default ``b0-minimal`` uses ``shortlister='ast_only'`` (zero neural encoders),
    ``_DeterministicNoApiScorer`` (zero Gemini / external API calls), live 3-way RCU
    overlay, and compact symbol-scoped witness cards.
    """
    prof = str(profile or DEFAULT_SIDECAR_PROFILE).strip().lower()
    if prof not in VALID_SIDECAR_PROFILES:
        raise ValueError(f"Unsupported sidecar profile {profile!r}; choose from {VALID_SIDECAR_PROFILES}")
    if prof == "b0-minimal":
        return make_decision_slot_factory(
            repo=repo_path,
            db_path=db_path,
            delivery="inline",
            shortlister="ast_only",
            calibration=P2_DECISION_CALIBRATION,
            encoder=None,
            scorer=_DeterministicNoApiScorer(),
            contract_awareness=True,
            import_contract_awareness=True,
            post_merge_ast_repair=False,
            rcu_store=rcu_store,
            enable_early_peer_delta=False,
            enable_intent_channel=False,
            enable_leases=False,
            enable_deadend_repulsion=False,
            enable_contract_delta_diff=False,
            symbol_scoped_delta_cards=True,
        )
    return make_decision_slot_factory(
        repo=repo_path,
        db_path=db_path,
        delivery="inline",
        shortlister="bge",
        encoder=_DeterministicHashEncoder(),
        scorer=_DeterministicNoApiScorer(),
        contract_awareness=True,
        import_contract_awareness=True,
        post_merge_ast_repair=False,
        rcu_store=rcu_store,
    )


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# Shared Session Lifecycle Registry
# ---------------------------------------------------------------------------


@dataclass
class _TrackedLease:
    mode: str
    board_id: str
    lease_token: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class WorkerRegistration:
    agent_id: str
    mode: str
    board_id: str
    worktree: str = ""
    owned_files: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    joined_at: float = field(default_factory=time.time)
    last_seen_at: float = field(default_factory=time.time)
    active: bool = True
    leave_reason: str = ""
    session_token: str = field(default_factory=lambda: f"ses-{secrets.token_hex(12)}")
    auto_registered: bool = False

    def to_dict(self, *, include_token: bool = False) -> dict[str, Any]:
        out = {
            "agent_id": self.agent_id,
            "mode": self.mode,
            "board_id": self.board_id,
            "worktree": self.worktree,
            "owned_files": list(self.owned_files),
            "metadata": dict(self.metadata),
            "joined_at": self.joined_at,
            "last_seen_at": self.last_seen_at,
            "active": self.active,
            "leave_reason": self.leave_reason,
            "auto_registered": self.auto_registered,
        }
        if include_token:
            out["session_token"] = self.session_token
        return out


class SidecarSessionRegistry:
    """Thread-safe worker registration and tracked-lease registry shared across Modes 1-3."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._workers: dict[tuple[str, str, str], WorkerRegistration] = {}
        self._leases: dict[tuple[str, str, str], list[_TrackedLease]] = {}

    @staticmethod
    def _key(mode: str, board_id: str, agent_id: str) -> tuple[str, str, str]:
        return (str(mode or "").strip().lower(), str(board_id or "default").strip() or "default", str(agent_id or "").strip())

    def is_active(self, agent_id: str, *, mode: str, board_id: str = "default") -> bool:
        aid = str(agent_id or "").strip()
        if not aid:
            return False
        key = self._key(mode, board_id, aid)
        with self._lock:
            reg = self._workers.get(key)
            return bool(reg is not None and reg.active)

    def register(
        self,
        agent_id: str,
        *,
        mode: str,
        board_id: str = "default",
        worktree: str = "",
        owned_files: Sequence[str] = (),
        metadata: Mapping[str, Any] | None = None,
        session_token: str = "",
        allow_overwrite: bool = False,
        auto_registered: bool = False,
        worktree_matches: Callable[[str, str], bool] | None = None,
    ) -> dict[str, Any]:
        aid = str(agent_id or "").strip()
        if not aid:
            raise ValueError("agent_id is required")
        now = time.time()
        key = self._key(mode, board_id, aid)
        with self._lock:
            existing = self._workers.get(key)
            if existing is not None and existing.active and not allow_overwrite:
                provided = str(session_token or "").strip()
                if provided:
                    if not secrets.compare_digest(existing.session_token, provided):
                        raise AuthPermissionError(
                            f"worker '{aid}' is already active; valid session_token required to re-register"
                        )
                else:
                    if not existing.auto_registered:
                        raise AuthPermissionError(
                            f"worker '{aid}' is already active; valid session_token required to re-register"
                        )
                    incoming_wt = str(worktree or "").strip()
                    if existing.worktree and incoming_wt and worktree_matches is not None:
                        if not worktree_matches(existing.worktree, incoming_wt):
                            raise AuthPermissionError(
                                f"worker '{aid}' is already active in a different worktree; valid session_token required to re-register"
                            )
                existing.worktree = str(worktree or existing.worktree)
                if owned_files:
                    existing.owned_files = tuple(str(p) for p in owned_files if str(p).strip())
                if isinstance(metadata, Mapping):
                    existing.metadata = dict(metadata)
                existing.last_seen_at = now
                return existing.to_dict(include_token=True)
            reg = WorkerRegistration(
                agent_id=aid,
                mode=mode,
                board_id=board_id,
                worktree=str(worktree or ""),
                owned_files=tuple(str(p) for p in owned_files if str(p).strip()),
                metadata=dict(metadata) if isinstance(metadata, Mapping) else {},
                joined_at=now,
                last_seen_at=now,
                active=True,
                auto_registered=bool(auto_registered),
            )
            self._workers[key] = reg
            self._leases.setdefault(key, [])
        return reg.to_dict(include_token=True)

    def touch(self, agent_id: str, *, mode: str = "", board_id: str = "") -> None:
        aid = str(agent_id or "").strip()
        if not aid:
            return
        with self._lock:
            if mode and board_id:
                reg = self._workers.get(self._key(mode, board_id, aid))
                if reg is not None:
                    reg.last_seen_at = time.time()
                return
            for key, reg in self._workers.items():
                if key[2] == aid and (not mode or key[0] == mode) and (not board_id or key[1] == board_id):
                    reg.last_seen_at = time.time()

    def get_worktree(self, agent_id: str, *, mode: str = "", board_id: str = "") -> str:
        aid = str(agent_id or "").strip()
        if not aid:
            return ""
        with self._lock:
            if mode and board_id:
                reg = self._workers.get(self._key(mode, board_id, aid))
                if reg is not None and reg.worktree:
                    return reg.worktree
            for key, reg in self._workers.items():
                if key[2] == aid and (not mode or key[0] == mode) and (not board_id or key[1] == board_id):
                    if reg.worktree:
                        return reg.worktree
        return ""

    def track_lease(
        self,
        agent_id: str,
        *,
        mode: str,
        board_id: str,
        lease_token: str,
        params: Mapping[str, Any],
    ) -> None:
        aid = str(agent_id or "").strip()
        tok = str(lease_token or "").strip()
        if not aid or not tok:
            return
        key = self._key(mode, board_id, aid)
        with self._lock:
            entries = self._leases.setdefault(key, [])
            entries.append(
                _TrackedLease(
                    mode=mode,
                    board_id=board_id,
                    lease_token=tok,
                    params=dict(params),
                )
            )

    def untrack_lease(self, agent_id: str, lease_token: str, *, mode: str = "", board_id: str = "") -> None:
        aid = str(agent_id or "").strip()
        tok = str(lease_token or "").strip()
        if not aid or not tok:
            return
        with self._lock:
            if mode and board_id:
                key = self._key(mode, board_id, aid)
                entries = self._leases.get(key)
                if entries is not None:
                    self._leases[key] = [e for e in entries if e.lease_token != tok]
                return
            for key in list(self._leases):
                if key[2] == aid and (not mode or key[0] == mode) and (not board_id or key[1] == board_id):
                    self._leases[key] = [e for e in self._leases[key] if e.lease_token != tok]

    def verify_session_token(
        self,
        agent_id: str,
        session_token: str | None,
    ) -> None:
        aid = str(agent_id or "").strip()
        if not aid:
            raise ValueError("agent_id is required")
        provided = str(session_token or "").strip()
        with self._lock:
            keys = [k for k in self._workers if k[2] == aid]
            for k in keys:
                reg = self._workers.get(k)
                if reg is not None:
                    if not provided or not secrets.compare_digest(reg.session_token, provided):
                        raise AuthPermissionError("valid session_token is required for hook lifecycle retire")

    def unregister(
        self,
        agent_id: str,
        *,
        mode: str | None = None,
        board_id: str | None = None,
        reason: str = "leave",
        session_token: str | None = None,
        require_token: bool = False,
    ) -> tuple[dict[str, Any] | None, list[_TrackedLease]]:
        aid = str(agent_id or "").strip()
        if not aid:
            raise ValueError("agent_id is required")
        m_norm = str(mode or "").strip().lower()
        b_norm = str(board_id or "").strip()
        with self._lock:
            if m_norm and b_norm:
                keys = [self._key(m_norm, b_norm, aid)]
            else:
                keys = [
                    k
                    for k in set(self._workers) | set(self._leases)
                    if k[2] == aid and (not m_norm or k[0] == m_norm) and (not b_norm or k[1] == b_norm)
                ]
            if require_token:
                provided = str(session_token or "").strip()
                for k in keys:
                    reg = self._workers.get(k)
                    if reg is not None and reg.active:
                        if not provided or not secrets.compare_digest(reg.session_token, provided):
                            raise AuthPermissionError("valid session_token is required for hook session unregister")
            released_leases: list[_TrackedLease] = []
            last_reg: dict[str, Any] | None = None
            now = time.time()
            for k in keys:
                released_leases.extend(self._leases.pop(k, []))
                reg = self._workers.get(k)
                if reg is not None:
                    reg.active = False
                    reg.leave_reason = str(reason or "leave")
                    reg.last_seen_at = now
                    last_reg = reg.to_dict()
            return last_reg, released_leases

    def list_workers(
        self,
        *,
        mode: str | None = None,
        board_id: str | None = None,
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._workers.values())
        out: list[dict[str, Any]] = []
        for reg in items:
            if active_only and not reg.active:
                continue
            if mode and reg.mode != mode:
                continue
            if board_id and reg.board_id != board_id:
                continue
            out.append(reg.to_dict())
        out.sort(key=lambda r: (r["mode"], r["board_id"], r["agent_id"]))
        return out

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for reg in self._workers.values() if reg.active)


# ---------------------------------------------------------------------------
# Unified Mode-Parameterized Sidecar Service
# ---------------------------------------------------------------------------


def build_sidecar_tool_definitions(
    allowed_modes: Sequence[str] = VALID_MODES,
    *,
    enable_smat_lifecycle: bool = False,
) -> list[dict[str, Any]]:
    """Build the minimal 5-tool MCP schema parameterized by `allowed_modes`."""
    modes_enum = [m for m in VALID_MODES if m in allowed_modes] or list(VALID_MODES)
    mode_prop: dict[str, Any] = {
        "type": "string",
        "enum": modes_enum,
        "description": "Swarm mode: 'build' (Mode 1), 'research' (Mode 2), or 'paprika' (Mode 3).",
    }
    tools: list[dict[str, Any]] = [
        {
            "name": "sidecar_register",
            "description": "Register or unregister a worker with the unified Mode 1-3 sidecar session lifecycle.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["register", "unregister"], "default": "register"},
                    "agent_id": {"type": "string"},
                    "mode": mode_prop,
                    "board_id": {"type": "string", "default": "default"},
                    "worktree": {"type": "string", "default": ""},
                    "owned_files": {"type": "array", "items": {"type": "string"}},
                    "reason": {"type": "string", "default": "leave"},
                    "session_token": {"type": "string", "default": ""},
                    "metadata": {"type": "object"},
                },
                "required": ["agent_id"],
            },
        },
        {
            "name": "sidecar_read",
            "description": "Read a mode-appropriate board snapshot, live delta briefing, or RCU/singleflight cached file.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string"},
                    "mode": mode_prop,
                    "board_id": {"type": "string", "default": "default"},
                    "path": {"type": "string", "default": ""},
                    "worktree": {"type": "string", "default": ""},
                    "root": {"type": "string", "default": ""},
                    "owned_files": {"type": "array", "items": {"type": "string"}},
                    "focus_paths": {"type": "array", "items": {"type": "string"}},
                    "focus_symbols": {"type": "array", "items": {"type": "string"}},
                    "query": {"type": "string", "default": ""},
                    "topic": {"type": "string", "default": ""},
                    "region": {"type": "string", "default": ""},
                    "max_tokens": {"type": "integer", "default": 200},
                    "since_epoch": {"type": "integer"},
                    "peek": {"type": "boolean", "default": False},
                    "include_snapshot": {"type": "boolean", "default": False},
                },
                "required": ["agent_id"],
            },
        },
        {
            "name": "sidecar_write",
            "description": "Publish a mode-appropriate claim, contract, asset/entity/event, dead-end, or atomic sync.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string"},
                    "mode": mode_prop,
                    "board_id": {"type": "string", "default": "default"},
                    "action": {
                        "type": "string",
                        "description": (
                            "Mode-specific write action: build=(publish_contract|record_deadend|invalidate_deadends), "
                            "research=(post_claim|record_ruled_out|post_question|claim_question|answer_question|"
                            "register_hypotheses|claim_hypothesis|resolve_hypothesis|publish_source_facts|sync), "
                            "paprika=(register_asset|register_entity|register_event|record_deadend|invalidate_deadends|sync_file)."
                        ),
                    },
                    "payload": {"type": "object", "default": {}},
                },
                "required": ["agent_id", "action"],
            },
        },
        {
            "name": "sidecar_lease",
            "description": "Acquire, renew, release, or query mode-appropriate leases (symbol, source, or scene region).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string"},
                    "mode": mode_prop,
                    "board_id": {"type": "string", "default": "default"},
                    "op": {"type": "string", "enum": ["acquire", "renew", "release", "query"], "default": "acquire"},
                    "payload": {"type": "object", "default": {}},
                },
                "required": ["agent_id", "op"],
            },
        },
        {
            "name": "sidecar_check",
            "description": "Run mode-appropriate pre-flight verification (Python/TS contract check, research queue check, or Paprika invariants).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string"},
                    "mode": mode_prop,
                    "board_id": {"type": "string", "default": "default"},
                    "worktree": {"type": "string", "default": ""},
                    "owned_file": {"type": "string", "default": ""},
                    "scene_unit": {"type": "string", "default": "m"},
                    "sync_on_pass": {"type": "boolean", "default": False},
                    "payload": {"type": "object", "default": {}},
                },
                "required": ["agent_id"],
            },
        },
    ]
    if enable_smat_lifecycle:
        tools.extend([
            {
                "name": "lifecycle_recruit",
                "description": "Recruit a new SMAT peer worker with a subtask and handoff note, subject to hard caps.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "recruiter_id": {"type": "string"},
                        "subtask": {"type": "string"},
                        "inherit_context": {"type": "boolean", "default": False},
                        "handoff_note": {"type": "string", "default": ""},
                        "context_summary": {"type": "string", "default": ""},
                        "metadata": {"type": "object"},
                    },
                    "required": ["recruiter_id", "subtask"],
                },
            },
            {
                "name": "lifecycle_wait",
                "description": "Suspend an agent without holding any locks, with mandatory finite TTL and cycle rejection.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"},
                        "target_agent_id": {"type": "string"},
                        "ttl_s": {"type": "number", "default": 90.0},
                        "block": {"type": "boolean", "default": False},
                    },
                    "required": ["agent_id"],
                },
            },
            {
                "name": "lifecycle_wake",
                "description": "Idempotently resume a waiting peer agent.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "waker_id": {"type": "string"},
                        "target_agent_id": {"type": "string"},
                        "reason": {"type": "string", "default": ""},
                    },
                    "required": ["waker_id", "target_agent_id"],
                },
            },
            {
                "name": "lifecycle_retire",
                "description": "Permanently retire an agent, releasing open claims/leases and waking any waiters.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"},
                        "artifacts": {"type": "array", "items": {"type": "string"}},
                        "crashed": {"type": "boolean", "default": False},
                        "reason": {"type": "string", "default": ""},
                        "session_token": {"type": "string"},
                    },
                    "required": ["agent_id"],
                },
            },
            {
                "name": "lifecycle_status",
                "description": "Inspect SMAT peer-lifecycle state, wait graph, and guardrail telemetry.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"},
                    },
                },
            },
        ])
    return tools


SIDECAR_TOOL_DEFINITIONS: list[dict[str, Any]] = build_sidecar_tool_definitions(VALID_MODES)


@dataclass(frozen=True)
class _PostToolPublishJob:
    wt_root: Path
    agent_id: str
    board_id: str
    trigger: str
    auth_role: str
    test_paths: tuple[str, ...] = ()


class SidecarService:
    """Mode-parameterized sidecar core backing both HTTP `/sidecar/*` and MCP JSON-RPC."""

    def __init__(
        self,
        pool: CloudBoardPool | None = None,
        *,
        mode: str = "all",
        allowed_modes: Sequence[str] | None = None,
        default_board_id: str = "default",
        repo_path: Path | str | None = None,
        rcu_store: RCUOverlayStore | None = None,
        inst_locks: list[InstrumentedLock] | None = None,
        profile: str = DEFAULT_SIDECAR_PROFILE,
        enable_smat_lifecycle: bool = False,
        smat_lifecycle_config: SMATLifecycleConfig | None = None,
        on_commit: Callable[[str, Path], Any] | None = None,
    ) -> None:
        if allowed_modes is not None:
            resolved = frozenset(normalize_sidecar_mode(m) for m in allowed_modes)
        elif normalize_sidecar_mode(mode) == "all":
            resolved = frozenset(VALID_MODES)
        else:
            resolved = frozenset({normalize_sidecar_mode(mode)})
        invalid = resolved - set(VALID_MODES)
        if not resolved or invalid:
            raise ValueError(f"Unsupported sidecar mode(s): {sorted(invalid)}; choose from {VALID_MODES} or 'all'")

        self.pool = pool if pool is not None else CloudBoardPool(use_torch=False)
        self.on_commit = on_commit
        norm_mode = normalize_sidecar_mode(mode)
        self.mode = norm_mode if norm_mode in (*VALID_MODES, "all") else (next(iter(resolved)) if len(resolved) == 1 else "all")
        self.allowed_modes: frozenset[str] = resolved
        self.default_board_id = str(default_board_id or "default").strip() or "default"
        self.repo_path = Path(repo_path).resolve() if repo_path else None
        self.rcu_store = rcu_store
        self.inst_locks: list[InstrumentedLock] = inst_locks if inst_locks is not None else []
        self.profile = str(profile or DEFAULT_SIDECAR_PROFILE).strip().lower()
        self.enable_smat_lifecycle = bool(enable_smat_lifecycle)
        self._started_at = time.monotonic()
        self._http_lat_lock = threading.Lock()
        self._http_lat_ms: deque[float] = deque(maxlen=4096)
        self._smat_http_window: deque[float] = deque(maxlen=4096)
        self._smat_lock_cursor: dict[int, int] = {}
        self._rcu_content_cache: dict[tuple[int, str, str], str] = {}
        self._read_witness_lock = threading.Lock()
        self._read_witness_delivered: dict[tuple[str, str], int] = {}
        self._worktree_roots_lock = threading.Lock()
        self._worktree_roots_cache: tuple[tuple[str, int | None], tuple[Path, ...]] | None = None
        self._worktree_toplevel_cache: dict[str, Path] = {}
        self._hook_rcu_store_cache: dict[str, RCUOverlayStore | None] = {}
        self._hook_witness_store_cache: dict[str, WitnessABIStore | None] = {}
        self._owned_paths_lock = threading.Lock()
        self._owned_paths_cache: dict[str, tuple[set[str], bool]] = {}
        self._recorded_owned_edits: dict[str, set[str]] = {}
        self._owned_paths_refresh_inflight: set[str] = set()
        self._materializing_wt: set[str] = set()
        self._materialization_epoch: dict[str, int] = {}
        self._blocking_wait_sem = threading.Semaphore(4)
        self._post_tool_lock = threading.Lock()
        self._post_tool_cond = threading.Condition(self._post_tool_lock)
        self._post_tool_queue: deque[_PostToolPublishJob] = deque()
        self._post_tool_inflight = 0
        self._post_tool_enqueued = 0
        self._post_tool_completed = 0
        self._post_tool_errors = 0
        self._post_tool_closed = False
        self._post_tool_thread: threading.Thread | None = None
        self.sessions = SidecarSessionRegistry()
        self.smat_lifecycle: SMATLifecycleManager | None = (
            SMATLifecycleManager(
                config=smat_lifecycle_config,
                health_provider=self._smat_health_sample,
                active_workers_provider=self._smat_active_worker_ids,
                on_retire=self._release_agent_on_retire,
            )
            if self.enable_smat_lifecycle
            else None
        )
        self.tool_definitions = build_sidecar_tool_definitions(
            sorted(self.allowed_modes),
            enable_smat_lifecycle=self.enable_smat_lifecycle,
        )

    def _smat_health_sample(self) -> tuple[float, float] | None:
        with self._http_lat_lock:
            http_samples = list(self._smat_http_window)
            self._smat_http_window.clear()
        lock_samples: list[float] = []
        for lk in self.inst_locks:
            with lk._rec_lock:
                cur_len = len(lk.wait_ms)
                prev = self._smat_lock_cursor.get(id(lk), 0)
                if cur_len < prev:
                    prev = 0
                if cur_len > prev:
                    lock_samples.extend(lk.wait_ms[prev:cur_len])
                    self._smat_lock_cursor[id(lk)] = cur_len
        if not http_samples and not lock_samples:
            return None
        return (
            _percentile(http_samples, 95.0) if http_samples else 0.0,
            _percentile(lock_samples, 95.0) if lock_samples else 0.0,
        )

    def _smat_active_worker_ids(self) -> set[str]:
        return {w["agent_id"] for w in self.sessions.list_workers(active_only=True)}

    def _release_agent_on_retire(self, agent_id: str, reason: str) -> int:
        res = self.unregister_worker(
            {"agent_id": agent_id, "reason": reason or "retire"},
            auth_role="admin",
            _from_lifecycle=True,
        )
        return int(res.get("leases_released", 0))

    def _resolve_mode(self, raw_mode: Any) -> str:
        text = normalize_sidecar_mode(raw_mode)
        if not text:
            if len(self.allowed_modes) == 1:
                return next(iter(self.allowed_modes))
            raise ValueError(f"mode is required when sidecar allows multiple modes: {sorted(self.allowed_modes)}")
        if text not in VALID_MODES:
            raise ValueError(f"unknown mode {text!r}; choose from {VALID_MODES}")
        if text not in self.allowed_modes:
            raise ModeIsolationError(
                f"mode {text!r} is disabled on this sidecar (allowed: {sorted(self.allowed_modes)})"
            )
        return text

    def _resolve_board_id(self, payload: Mapping[str, Any]) -> str:
        raw = str(payload.get("board_id") or "").strip()
        return raw or self.default_board_id

    def _check_board_access(self, board_id: str, *, mode: str, auth_role: str) -> None:
        if auth_role != "hook" or board_id == "default" or board_id == self.default_board_id:
            return
        if self.pool.has_board(board_id):
            return
        if mode == "research" and self.pool.has_research_board(board_id):
            return
        if mode == "paprika" and self.pool.has_paprika_board(board_id):
            return
        raise BoardNotFoundError(f"unknown board_id: {board_id}")

    def lock_wait_stats(self) -> dict[str, Any]:
        all_samples: list[float] = []
        for lk in self.inst_locks:
            with lk._rec_lock:
                all_samples.extend(lk.wait_ms)
        p50, p95, mx = _latency_summary(all_samples)
        return {
            "acquisitions": len(all_samples),
            "p50_ms": p50,
            "p95_ms": p95,
            "max_ms": mx,
        }

    def record_http_latency_ms(self, elapsed_ms: float) -> None:
        val = max(0.0, float(elapsed_ms))
        with self._http_lat_lock:
            self._http_lat_ms.append(val)
            self._smat_http_window.append(val)

    def http_latency_stats(self) -> dict[str, Any]:
        with self._http_lat_lock:
            samples = list(self._http_lat_ms)
        p50, p95, mx = _latency_summary(samples)
        return {
            "count": len(samples),
            "p50_ms": p50,
            "p95_ms": p95,
            "max_ms": mx,
        }

    def _current_rcu_gen(self) -> int:
        store = self.rcu_store
        if store is None:
            slot = self.pool._boards_snapshot.get(self.default_board_id)
            store = getattr(slot, "rcu_store", None)
        if store is None:
            return 0
        try:
            pinned = store.pin_generation()
            return int(pinned.generation) if pinned is not None else 0
        except Exception:
            return 0

    def _runtime_zero_api_status(self) -> dict[str, Any]:
        slot = self.pool._boards_snapshot.get(self.default_board_id)
        board = getattr(slot, "board", None)
        bi = getattr(board, "bi_encoder", None)
        scorer = getattr(board, "scorer", None)
        if bi is None:
            neural_encoder_enabled = False
        elif _is_ast_only_encoder(bi) or isinstance(bi, _DeterministicHashEncoder):
            neural_encoder_enabled = False
        else:
            inner_bi = getattr(bi, "_encoder", None) or getattr(bi, "encoder", None)
            neural_encoder_enabled = not (
                _is_ast_only_encoder(inner_bi) or isinstance(inner_bi, _DeterministicHashEncoder)
            )
        if scorer is None:
            gemini_enabled = False
            external_api_calls = 0
        elif isinstance(scorer, _DeterministicNoApiScorer) or getattr(scorer, "last_provider", "") == "scorer-disabled":
            gemini_enabled = False
            external_api_calls = int(getattr(scorer, "external_api_calls", 0) or 0) + int(
                getattr(scorer, "gemini_calls", 0) or 0
            )
        else:
            gemini_enabled = True
            metrics_fn = getattr(scorer, "metrics", None)
            m = metrics_fn() if callable(metrics_fn) else {}
            external_api_calls = int((m or {}).get("gemini_calls", (m or {}).get("external_api_calls", 0)) or 0)
        return {
            "neural_encoder_enabled": neural_encoder_enabled,
            "gemini_enabled": gemini_enabled,
            "external_api_calls": external_api_calls,
            "shortlister": "ast_only" if (bi is None or _is_ast_only_encoder(bi)) else "bge",
            "symbol_scoped_delta_cards": bool(getattr(slot, "symbol_scoped_delta_cards", self.profile == "b0-minimal")),
        }

    def health(self) -> dict[str, Any]:
        lock_stats = self.lock_wait_stats()
        http_stats = self.http_latency_stats()
        active = self.sessions.active_count()
        zero_api = self._runtime_zero_api_status()
        out: dict[str, Any] = {
            "ok": True,
            "ready": True,
            "profile": self.profile,
            "mode": self.mode,
            "allowed_modes": sorted(self.allowed_modes),
            "default_board_id": self.default_board_id,
            "rcu_gen": self._current_rcu_gen(),
            "local_http_p95_ms": http_stats["p95_ms"],
            "lock_wait_p95_ms": lock_stats["p95_ms"],
            "active_agents": active,
            "active_workers": active,
            "neural_encoder_enabled": zero_api["neural_encoder_enabled"],
            "gemini_enabled": zero_api["gemini_enabled"],
            "external_api_calls": zero_api["external_api_calls"],
            "shortlister": zero_api["shortlister"],
            "symbol_scoped_delta_cards": zero_api["symbol_scoped_delta_cards"],
            "smat_lifecycle_enabled": self.enable_smat_lifecycle,
            "pid": os.getpid(),
            "uptime_s": round(max(0.0, time.monotonic() - self._started_at), 3),
            "http_latency_stats": http_stats,
            "lock_wait_stats": lock_stats,
            "post_tool_queue": self.post_tool_queue_stats(),
            "pool": self.pool.stats(),
        }
        if self.smat_lifecycle is not None:
            out["smat_lifecycle"] = self.smat_lifecycle.health_summary()
        return out

    # --- Session Lifecycle ---

    @staticmethod
    def _same_worktree_root(wt_a: str, wt_b: str) -> bool:
        a = str(wt_a or "").strip()
        b = str(wt_b or "").strip()
        if not a or not b:
            return True
        try:
            pa = Path(a).resolve()
            pb = Path(b).resolve()
        except OSError:
            return a == b
        if pa == pb:
            return True
        ctx_a = resolve_repo_context(pa)
        ctx_b = resolve_repo_context(pb)
        root_a = (ctx_a.toplevel if ctx_a is not None else pa).resolve()
        root_b = (ctx_b.toplevel if ctx_b is not None else pb).resolve()
        return root_a == root_b

    def register_worker(
        self,
        payload: Mapping[str, Any],
        *,
        auth_role: str = "admin",
        auto_registered: bool = False,
    ) -> dict[str, Any]:
        mode = self._resolve_mode(payload.get("mode"))
        board_id = self._resolve_board_id(payload)
        self._check_board_access(board_id, mode=mode, auth_role=auth_role)
        reg = self.sessions.register(
            str(payload.get("agent_id") or ""),
            mode=mode,
            board_id=board_id,
            worktree=str(payload.get("worktree") or ""),
            owned_files=payload.get("owned_files") or (),
            metadata=payload.get("metadata") if isinstance(payload.get("metadata"), Mapping) else None,
            session_token=str(payload.get("session_token") or ""),
            allow_overwrite=(auth_role == "admin"),
            auto_registered=auto_registered,
            worktree_matches=self._same_worktree_root,
        )
        return {"ok": True, "worker": reg}

    @staticmethod
    def _git_common_dir(path: Path) -> Path | None:
        """Resolve the shared `.git` common directory for a repo or linked git worktree."""
        cur = path.resolve()
        for parent in (cur, *cur.parents):
            dot_git = parent / ".git"
            if dot_git.is_dir():
                return dot_git.resolve()
            if dot_git.is_file():
                try:
                    text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    return None
                if text.startswith("gitdir:"):
                    gitdir_raw = text[len("gitdir:") :].strip()
                    gitdir = (parent / gitdir_raw).resolve()
                    commondir_file = gitdir / "commondir"
                    if commondir_file.is_file():
                        try:
                            cd_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                            return (gitdir / cd_raw).resolve()
                        except OSError:
                            return None
                    return gitdir
        return None

    @staticmethod
    def _git_head_id(path: Path) -> str:
        """Return a short branch/commit token for a git checkout or worktree, or ''."""
        cur = path.resolve()
        for parent in (cur, *cur.parents):
            dot_git = parent / ".git"
            gitdir: Path | None = None
            if dot_git.is_dir():
                gitdir = dot_git
            elif dot_git.is_file():
                try:
                    text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    return ""
                if text.startswith("gitdir:"):
                    gitdir = (parent / text[len("gitdir:") :].strip()).resolve()
            if gitdir is not None:
                head_file = gitdir / "HEAD"
                if head_file.is_file():
                    try:
                        head_raw = head_file.read_text(encoding="utf-8", errors="replace").strip()
                    except OSError:
                        return ""
                    if head_raw.startswith("ref:"):
                        ref_path = head_raw[len("ref:") :].strip()
                        commondir_file = gitdir / "commondir"
                        common = gitdir
                        if commondir_file.is_file():
                            try:
                                common = (gitdir / commondir_file.read_text(encoding="utf-8").strip()).resolve()
                            except OSError:
                                pass
                        resolved_ref = common / ref_path
                        if resolved_ref.is_file():
                            try:
                                return resolved_ref.read_text(encoding="utf-8").strip()[:12]
                            except OSError:
                                pass
                        return ref_path.rsplit("/", 1)[-1]
                    return head_raw[:12]
                return ""
        return ""

    @classmethod
    def _registered_worktree_roots(cls, repo_path: Path) -> list[Path]:
        """Return active, non-bare worktree roots via `git worktree list --porcelain`."""
        common = cls._git_common_dir(repo_path)
        if common is None:
            return []
        try:
            proc = subprocess.run(
                deprioritize_command(["git", "-C", str(repo_path), "worktree", "list", "--porcelain"]),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode != 0:
            return []
        roots: list[Path] = []
        blocks = proc.stdout.strip().split("\n\n")
        for block in blocks:
            wt_raw = ""
            is_bare = False
            is_prunable = False
            for line in block.splitlines():
                if line.startswith("worktree "):
                    wt_raw = line[len("worktree ") :].strip()
                elif line.strip() == "bare":
                    is_bare = True
                elif line.startswith("prunable"):
                    is_prunable = True
            if not wt_raw or is_bare or is_prunable:
                continue
            wt_path = Path(wt_raw).resolve()
            if not wt_path.is_dir():
                continue
            git_marker = wt_path / ".git"
            if git_marker.is_symlink() or not git_marker.exists():
                continue
            if git_marker.is_file():
                try:
                    back = git_marker.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    continue
                if not back.startswith("gitdir:"):
                    continue
                back_target = (wt_path / back[len("gitdir:") :].strip()).resolve()
                if back_target == common:
                    pass
                else:
                    wt_entries_dir = (common / "worktrees").resolve()
                    if back_target.parent != wt_entries_dir:
                        continue
                    rev_file = back_target / "gitdir"
                    if not rev_file.is_file():
                        continue
                    try:
                        rev_raw = rev_file.read_text(encoding="utf-8", errors="replace").strip()
                    except OSError:
                        continue
                    rev_path = Path(rev_raw)
                    if not rev_path.is_absolute():
                        rev_path = (back_target / rev_path).resolve()
                    else:
                        rev_path = rev_path.resolve()
                    if rev_path != git_marker.resolve():
                        continue
            elif git_marker.resolve() != common:
                continue
            roots.append(wt_path)
        return roots

    @staticmethod
    def _is_live_worktree_root(wt_path: Path, common: Path) -> bool:
        """Verify ``wt_path`` is still a live, non-symlinked git worktree belonging to ``common``."""
        if not wt_path.is_dir():
            return False
        git_marker = wt_path / ".git"
        if git_marker.is_symlink() or not git_marker.exists():
            return False
        if git_marker.is_file():
            try:
                back = git_marker.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return False
            if not back.startswith("gitdir:"):
                return False
            back_target = (wt_path / back[len("gitdir:") :].strip()).resolve()
            if back_target != common:
                wt_entries_dir = (common / "worktrees").resolve()
                if back_target.parent != wt_entries_dir:
                    return False
                rev_file = back_target / "gitdir"
                if not rev_file.is_file():
                    return False
                try:
                    rev_raw = rev_file.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    return False
                rev_path = Path(rev_raw)
                if not rev_path.is_absolute():
                    rev_path = (back_target / rev_path).resolve()
                else:
                    rev_path = rev_path.resolve()
                if rev_path != git_marker.resolve():
                    return False
        elif git_marker.resolve() != common:
            return False
        return True

    def _cached_worktree_roots(
        self, repo_path: Path, *, force_refresh: bool = False
    ) -> tuple[Path | None, tuple[Path, ...]]:
        common = self._git_common_dir(repo_path)
        if common is None:
            return None, ()
        wt_dir = common / "worktrees"
        try:
            wt_mtime_ns: int | None = wt_dir.stat().st_mtime_ns
        except OSError:
            wt_mtime_ns = None
        cache_key = (str(common), wt_mtime_ns)
        if not force_refresh:
            with self._worktree_roots_lock:
                cached = self._worktree_roots_cache
                if cached is not None and cached[0] == cache_key:
                    return common, cached[1]
        roots = tuple(self._registered_worktree_roots(repo_path))
        with self._worktree_roots_lock:
            self._worktree_roots_cache = (cache_key, roots)
        return common, roots

    def _resolve_checked_root(self, raw_root: str, *, auth_role: str) -> Path:
        """Resolve a filesystem root, enforcing repo_path and server-registered git worktree containment."""
        if self.repo_path is not None:
            if not raw_root:
                return self.repo_path
            candidate = Path(raw_root).resolve()
            try:
                candidate.relative_to(self.repo_path)
                return candidate
            except ValueError:
                pass
            for force_refresh in (False, True):
                common, roots = self._cached_worktree_roots(
                    self.repo_path, force_refresh=force_refresh
                )
                if common is None:
                    break
                for wt_root in roots:
                    try:
                        candidate.relative_to(wt_root)
                    except ValueError:
                        continue
                    if self._is_live_worktree_root(wt_root, common):
                        return candidate
            raise AuthPermissionError(
                f"requested root escapes server-configured repo_path: {raw_root}"
            )
        if auth_role == "hook":
            raise AuthPermissionError(
                "hook callers cannot read arbitrary filesystem roots when sidecar has no configured repo_path"
            )
        if not raw_root:
            raise ValueError("worktree/root is required")
        return Path(raw_root).resolve()

    def unregister_worker(
        self,
        payload: Mapping[str, Any],
        *,
        auth_role: str = "admin",
        _from_lifecycle: bool = False,
    ) -> dict[str, Any]:
        agent_id = str(payload.get("agent_id") or "").strip()
        reason = str(payload.get("reason") or "leave")
        mode_raw = str(payload.get("mode") or "").strip().lower() or None
        mode = self._resolve_mode(mode_raw) if mode_raw else (next(iter(self.allowed_modes)) if len(self.allowed_modes) == 1 else None)
        board_id = str(payload.get("board_id") or "").strip() or None
        if board_id is not None and mode is not None:
            self._check_board_access(board_id, mode=mode, auth_role=auth_role)
        worker, leases = self.sessions.unregister(
            agent_id,
            mode=mode,
            board_id=board_id,
            reason=reason,
            session_token=str(payload.get("session_token") or ""),
            require_token=(auth_role == "hook"),
        )
        released = 0
        for tracked in leases:
            try:
                if tracked.mode == "build":
                    slot = self.pool.get(tracked.board_id)
                    res = slot.release_lease({
                        "agent_id": agent_id,
                        "path": tracked.params.get("path", ""),
                        "symbol": tracked.params.get("symbol", ""),
                        "lease_token": tracked.lease_token,
                    })
                    if res.get("released"):
                        released += 1
                elif tracked.mode == "research":
                    rb = self.pool.get_research_board(tracked.board_id)
                    res = rb.release_lease({
                        "agent_id": agent_id,
                        "source_key": tracked.params.get("source_key", ""),
                        "lease_token": tracked.lease_token,
                    })
                    if res.get("released"):
                        released += 1
                elif tracked.mode == "paprika":
                    pb = self.pool.get_paprika_board(tracked.board_id)
                    rel_body: dict[str, Any] = {
                        "agent_id": agent_id,
                        "region_or_file": tracked.params.get("region_or_file", ""),
                        "entity_or_symbol": tracked.params.get("entity_or_symbol", ""),
                        "lease_token": tracked.lease_token,
                    }
                    if tracked.params.get("lease_key"):
                        rel_body["lease_key"] = tracked.params["lease_key"]
                    res = pb.release_lease(rel_body)
                    if res.get("released"):
                        released += 1
            except Exception:
                continue
        if not _from_lifecycle and self.smat_lifecycle is not None:
            try:
                if reason.strip().lower() in ("crash", "crashed"):
                    self.smat_lifecycle.mark_crashed(agent_id, reason=reason, invoke_callback=False)
                elif self.smat_lifecycle.has_active_peer(agent_id):
                    raw_artifacts = payload.get("artifacts")
                    unreg_artifacts = (
                        raw_artifacts
                        if isinstance(raw_artifacts, Sequence) and not isinstance(raw_artifacts, (str, bytes))
                        else None
                    )
                    self.smat_lifecycle.retire(
                        agent_id,
                        artifacts=unreg_artifacts,
                        reason=reason,
                        invoke_callback=False,
                    )
            except Exception:
                pass
        return {
            "ok": True,
            "agent_id": agent_id,
            "worker": worker,
            "leases_released": released,
        }

    # --- Unified Read ---

    def read(self, payload: Mapping[str, Any], *, auth_role: str = "admin") -> dict[str, Any]:
        mode = self._resolve_mode(payload.get("mode"))
        board_id = self._resolve_board_id(payload)
        self._check_board_access(board_id, mode=mode, auth_role=auth_role)
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        self.sessions.touch(agent_id, mode=mode, board_id=board_id)

        if mode == "build":
            return self._read_build(board_id, agent_id, payload, auth_role=auth_role)
        if mode == "research":
            return self._read_research(board_id, agent_id, payload, auth_role=auth_role)
        return self._read_paprika(board_id, agent_id, payload)

    def _read_build(
        self,
        board_id: str,
        agent_id: str,
        payload: Mapping[str, Any],
        *,
        auth_role: str = "admin",
    ) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "mode": "build", "board_id": board_id, "agent_id": agent_id}
        rel_path = str(payload.get("path") or "").strip().lstrip("/")
        worktree_raw = str(payload.get("worktree") or "").strip()
        owned = {str(p).strip().lstrip("/") for p in (payload.get("owned_files") or ()) if str(p).strip()}

        if rel_path and (worktree_raw or self.repo_path is not None):
            wt = self._resolve_checked_root(worktree_raw, auth_role=auth_role)
            target = (wt / rel_path).resolve()
            try:
                target.relative_to(wt)
            except ValueError as exc:
                raise ValueError(f"path escapes worktree: {rel_path}") from exc
            is_rcu = False
            rcu_gen = 0
            content: str | None = None
            if self.rcu_store is not None and rel_path not in owned:
                pinned = self.rcu_store.pin_generation()
                if pinned is not None:
                    entry = pinned.files.get(rel_path)
                    if entry is not None and not entry.deleted:
                        cache_key = (int(pinned.generation), rel_path, entry.sha256)
                        cached_text = self._rcu_content_cache.get(cache_key)
                        if cached_text is not None:
                            content = cached_text
                            is_rcu = True
                            rcu_gen = int(pinned.generation)
                        else:
                            overlay_path = (pinned.rcu_gen_dir / rel_path).resolve()
                            if overlay_path.is_file():
                                content = overlay_path.read_text(encoding="utf-8", errors="replace")
                                if len(content) <= 262_144:
                                    if len(self._rcu_content_cache) >= 256:
                                        self._rcu_content_cache.clear()
                                    self._rcu_content_cache[cache_key] = content
                                is_rcu = True
                                rcu_gen = int(pinned.generation)
            if content is None:
                if not target.is_file():
                    out["file_found"] = False
                    out["path"] = rel_path
                else:
                    content = target.read_text(encoding="utf-8", errors="replace")
                    out["file_found"] = True
                    out["path"] = rel_path
                    out["content"] = content
            else:
                out["file_found"] = True
                out["path"] = rel_path
                out["content"] = content
            out["is_rcu"] = is_rcu
            out["rcu_generation"] = rcu_gen

        if payload.get("include_briefing", True) and self.pool.decision_factory is not None:
            slot = self.pool.get(board_id)
            focus_paths = list(payload.get("focus_paths") or ())
            if rel_path and rel_path not in focus_paths:
                focus_paths.append(rel_path)
            brief_req = {
                "agent_id": agent_id,
                "kind": str(payload.get("kind") or "read"),
                "tool_name": str(payload.get("tool_name") or "read_file"),
                "query": str(payload.get("query") or ""),
                "focus_paths": focus_paths,
                "focus_symbols": list(payload.get("focus_symbols") or ()),
            }
            out["briefing"] = slot.briefing(brief_req)
            if payload.get("include_snapshot"):
                out["leases"] = slot.query_leases({"agent_id": agent_id})
        return out

    def _read_research(
        self,
        board_id: str,
        agent_id: str,
        payload: Mapping[str, Any],
        *,
        auth_role: str = "admin",
    ) -> dict[str, Any]:
        rb = self.pool.get_research_board(board_id)
        out: dict[str, Any] = {"ok": True, "mode": "research", "board_id": board_id, "agent_id": agent_id}
        rel_path = str(payload.get("path") or "").strip().lstrip("/")
        root_raw = str(payload.get("root") or payload.get("worktree") or "").strip()

        if rel_path and (root_raw or self.repo_path is not None):
            root = self._resolve_checked_root(root_raw, auth_role=auth_role)
            if rel_path.startswith("file:"):
                rel_path = rel_path[len("file:") :]
            target = (root / rel_path).resolve()
            try:
                target.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"path escapes root: {rel_path}") from exc
            source_key, _, _ = normalize_source_key(file_path=rel_path)
            if self.repo_path is not None and root != self.repo_path:
                wt_head = self._git_head_id(root)
                repo_head = self._git_head_id(self.repo_path)
                if wt_head and wt_head != repo_head:
                    source_key, _, _ = normalize_source_key(f"file:{rel_path}@{wt_head}")
            cached = rb.get_source_facts(source_key=source_key)
            cached_entry = cached.get("entry") if isinstance(cached.get("entry"), Mapping) else None
            if cached.get("found") and cached_entry is not None:
                out.update({
                    "path": rel_path,
                    "source_key": source_key,
                    "cache_hit": True,
                    "source_facts": cached_entry.get("line_facts") or [],
                    "claims": cached_entry.get("claims") or [],
                    "held_by": cached_entry.get("owner_agent", "peer"),
                })
            else:
                lease_res = rb.acquire_lease({
                    "agent_id": agent_id,
                    "kind": "file",
                    "source_key": source_key,
                    "ttl_s": float(payload.get("ttl_s", 120.0)),
                })
                if lease_res.get("cache_hit"):
                    out.update({
                        "path": rel_path,
                        "source_key": source_key,
                        "cache_hit": True,
                        "in_flight": False,
                        "source_facts": lease_res.get("source_facts") or lease_res.get("line_facts") or [],
                        "claims": lease_res.get("claims") or [],
                        "held_by": lease_res.get("held_by", "peer"),
                    })
                elif lease_res.get("acquired"):
                    tok = str(
                        lease_res.get("lease_token")
                        or (lease_res.get("lease") or {}).get("lease_token")
                        or ""
                    )
                    if not target.is_file():
                        rb.release_lease({"agent_id": agent_id, "source_key": source_key, "lease_token": tok})
                        out["file_found"] = False
                        out["path"] = rel_path
                    else:
                        content = target.read_text(encoding="utf-8", errors="replace")
                        facts = extract_line_anchored_facts(rel_path, content)
                        rb.publish_source_facts({
                            "agent_id": agent_id,
                            "source_key": source_key,
                            "lease_token": tok,
                            "line_facts": facts,
                            "release_lease": True,
                        })
                        out.update({
                            "file_found": True,
                            "path": rel_path,
                            "source_key": source_key,
                            "cache_hit": False,
                            "content": content,
                            "line_facts": facts,
                        })
                else:
                    out.update({
                        "path": rel_path,
                        "source_key": source_key,
                        "cache_hit": False,
                        "in_flight": True,
                        "held_by": lease_res.get("held_by", "peer"),
                    })
            rb.touch_agent_activity(agent_id)

        max_tokens = int(payload.get("max_tokens") or DEFAULT_BRIEFING_MAX_TOKENS)
        since_epoch = payload.get("since_epoch")
        topic_val = str(payload.get("topic_key") or payload.get("topic") or "")
        context_val = str(payload.get("context") or payload.get("query") or "")
        out["briefing"] = rb.get_briefing(
            agent_id=agent_id,
            since_epoch=int(since_epoch) if since_epoch is not None else None,
            max_tokens=max_tokens,
            topic=topic_val,
            peek=bool(payload.get("peek", False)),
        )
        out["witness_cards"] = rb.get_witness_cards(
            agent_id=agent_id,
            topic_key=topic_val,
            context=context_val,
            max_tokens=min(250, max_tokens),
            max_cards=int(payload.get("max_cards") or 4),
            peek=bool(payload.get("peek", False)),
        )
        if payload.get("include_inbox"):
            out["inbox"] = rb.get_inbox(
                agent_id=agent_id,
                drain=bool(payload.get("drain_inbox", False)),
                kind=str(payload.get("inbox_kind") or ""),
            )
        if payload.get("include_snapshot"):
            out["snapshot"] = {
                "claims": rb.get_claims(),
                "hypotheses": rb.get_hypotheses(),
                "ruled_out": rb.get_ruled_out(),
                "questions": rb.get_questions(),
                "leases": rb.get_leases(),
                "decisions": rb.get_decisions(),
                "tasks": rb.get_tasks(),
                "planner_seat": rb.get_planner_seat(),
            }
        return out

    def _read_paprika(self, board_id: str, agent_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        pb = self.pool.get_paprika_board(board_id)
        max_tokens = int(payload.get("max_tokens") or DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS)
        since_epoch = payload.get("since_epoch")
        context_val = str(payload.get("context") or payload.get("query") or "")
        symbols_val = payload.get("symbols") or ()
        files_val = payload.get("files") or ()
        keys_val = payload.get("contract_keys") or ()
        out: dict[str, Any] = {
            "ok": True,
            "mode": "paprika",
            "board_id": board_id,
            "agent_id": agent_id,
            "briefing": pb.get_briefing(
                agent_id=agent_id,
                since_epoch=int(since_epoch) if since_epoch is not None else None,
                max_tokens=max_tokens,
                region=str(payload.get("region") or ""),
                peek=bool(payload.get("peek", False)),
            ),
            "witness_cards": pb.get_witness_cards(
                agent_id=agent_id,
                context=context_val,
                symbols=symbols_val if isinstance(symbols_val, (list, tuple, set)) else (),
                files=files_val if isinstance(files_val, (list, tuple, set)) else (),
                contract_keys=keys_val if isinstance(keys_val, (list, tuple, set)) else (),
                max_tokens=min(250, max_tokens),
                peek=bool(payload.get("peek", False)),
                include_own=bool(payload.get("include_own", False)),
            ),
        }
        if payload.get("include_snapshot"):
            out["snapshot"] = {
                "assets": pb.get_assets(),
                "entities": pb.get_entities(),
                "events": pb.get_events(),
                "contracts": pb.get_contracts(),
                "conflicts": pb.get_conflicts(status="open"),
                "leases": pb.get_leases(),
                "deadends": pb.get_deadends(),
            }
        return out

    # --- Unified Write ---

    def write(self, payload: Mapping[str, Any], *, auth_role: str = "admin") -> dict[str, Any]:
        mode = self._resolve_mode(payload.get("mode"))
        board_id = self._resolve_board_id(payload)
        self._check_board_access(board_id, mode=mode, auth_role=auth_role)
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        action = str(payload.get("action") or "").strip().lower()
        if not action:
            raise ValueError("action is required")
        inner = dict(payload.get("payload") or {}) if isinstance(payload.get("payload"), Mapping) else {}
        inner.setdefault("agent_id", agent_id)
        self.sessions.touch(agent_id)

        if mode == "build":
            return self._write_build(board_id, action, inner, auth_role=auth_role)
        if mode == "research":
            return self._write_research(board_id, agent_id, action, inner, auth_role=auth_role)
        return self._write_paprika(board_id, agent_id, action, inner, auth_role=auth_role)

    def _write_build(self, board_id: str, action: str, body: dict[str, Any], *, auth_role: str) -> dict[str, Any]:
        slot = self.pool.get(board_id)
        if action in ("publish_contract", "write"):
            if auth_role not in ("admin", "hook"):
                raise AuthPermissionError("publish_contract requires admin or hook bearer token")
            res = slot.write(body)
            return {"ok": True, "mode": "build", "action": action, "result": res}
        if action == "record_deadend":
            res = slot.record_deadend(body)
            return {"ok": True, "mode": "build", "action": action, "result": res}
        if action == "invalidate_deadends":
            if auth_role != "admin":
                raise AuthPermissionError("invalidate_deadends requires admin bearer token")
            res = slot.invalidate_deadends(body)
            return {"ok": True, "mode": "build", "action": action, "result": res}
        raise ValueError(f"unknown build write action: {action!r}")

    def _write_research(
        self,
        board_id: str,
        agent_id: str,
        action: str,
        body: dict[str, Any],
        *,
        auth_role: str,
    ) -> dict[str, Any]:
        rb = self.pool.get_research_board(board_id)
        if action == "post_claim":
            res = rb.post_claim(body)
        elif action == "cite_claim":
            res = rb.cite_claim(body)
        elif action == "refute_claim":
            res = rb.refute_claim(body)
        elif action == "record_ruled_out":
            res = rb.record_ruled_out(body)
        elif action == "post_question":
            res = rb.post_question(body)
        elif action == "claim_question":
            res = rb.claim_question(body)
        elif action == "answer_question":
            res = rb.answer_question(body)
        elif action == "register_hypotheses":
            res = rb.register_hypotheses(body)
        elif action == "claim_hypothesis":
            res = rb.claim_hypothesis(body)
        elif action == "resolve_hypothesis":
            res = rb.resolve_hypothesis(body)
        elif action == "publish_source_facts":
            if auth_role == "hook":
                body = {**body, "force": False, "require_lease": True}
            res = rb.publish_source_facts(body)
        elif action == "submit_decision":
            res = rb.submit_decision(body)
        elif action == "post_task":
            res = rb.post_task(body)
        elif action == "claim_task":
            res = rb.claim_task(body)
        elif action == "heartbeat_task":
            res = rb.heartbeat_task(body)
        elif action == "drop_task":
            if auth_role == "hook" and body.get("force"):
                body = {**body, "force": False}
            res = rb.drop_task(body)
        elif action == "resolve_task":
            if auth_role == "hook" and body.get("force"):
                body = {**body, "force": False}
            res = rb.resolve_task(body)
        elif action == "reap_tasks":
            res = rb.reap_expired_tasks()
        elif action == "planner_seat_checkin":
            res = rb.checkin_planner_seat(body)
        elif action == "planner_seat_complete":
            if auth_role == "hook" and body.get("force"):
                body = {**body, "force": False}
            res = rb.complete_planner_seat(body)
        elif action == "sync":
            res = self._research_atomic_sync(rb, agent_id, body)
        else:
            raise ValueError(f"unknown research write action: {action!r}")
        return {"ok": True, "mode": "research", "action": action, "result": res}

    def _research_atomic_sync(self, rb: Any, agent_id: str, body: dict[str, Any]) -> dict[str, Any]:
        sync_out: dict[str, Any] = {"agent_id": agent_id}
        hyp_id = str(body.get("hypothesis_id") or "").strip()
        if body.get("claim_hypothesis"):
            claim_req: dict[str, Any] = {"agent_id": agent_id}
            if isinstance(body.get("claim_hypothesis"), str) and body["claim_hypothesis"] not in ("auto", "true", "1"):
                claim_req["hypothesis_id"] = body["claim_hypothesis"]
            elif hyp_id:
                claim_req["hypothesis_id"] = hyp_id
            if body.get("topic"):
                claim_req["topic"] = body["topic"]
            claimed = rb.claim_hypothesis(claim_req)
            sync_out["claimed_hypothesis"] = claimed
            if claimed.get("claimed") and claimed.get("hypothesis"):
                hyp_id = str(claimed["hypothesis"].get("hypothesis_id") or hyp_id)
        if hyp_id and (body.get("outcome") or body.get("polarity")):
            outcome = str(body.get("outcome") or "").strip().lower()
            if not outcome:
                outcome = "confirmed" if str(body.get("polarity") or "").lower() == "affirm" else "ruled_out"
            sync_out["resolved_hypothesis"] = rb.resolve_hypothesis({
                "agent_id": agent_id,
                "hypothesis_id": hyp_id,
                "outcome": outcome,
                "evidence": str(body.get("evidence") or ""),
                "evidence_refs": list(body.get("evidence_refs") or ()),
            })
        if body.get("question"):
            sync_out["posted_question"] = rb.post_question({
                "agent_id": agent_id,
                "topic": str(body.get("q_topic") or body.get("topic") or "handoff"),
                "question": str(body["question"]),
                "target_sources": list(body.get("target_sources") or ()),
            })
        if body.get("answer_question_id") and body.get("answer"):
            qid = str(body["answer_question_id"]).strip()
            rb.claim_question({"agent_id": agent_id, "question_id": qid})
            sync_out["answered_question"] = rb.answer_question({
                "agent_id": agent_id,
                "question_id": qid,
                "answer": str(body["answer"]),
            })
        if body.get("statement"):
            claim_payload: dict[str, Any] = {
                "agent_id": agent_id,
                "statement": str(body["statement"]),
                "evidence_refs": list(body.get("evidence_refs") or ()),
            }
            if body.get("claim_topic") or body.get("topic") or body.get("topic_key"):
                claim_payload["topic"] = str(body.get("claim_topic") or body.get("topic") or body.get("topic_key"))
            if body.get("claim_subject") or body.get("subject"):
                claim_payload["subject"] = str(body.get("claim_subject") or body.get("subject"))
            if body.get("context"):
                claim_payload["context"] = str(body["context"])
            sync_out["posted_claim"] = rb.post_claim(claim_payload)
        if body.get("decision"):
            dec_payload: dict[str, Any] = {
                "agent_id": agent_id,
                "decision": str(body["decision"]),
                "rationale": str(body.get("rationale") or ""),
                "evidence_refs": list(body.get("evidence_refs") or ()),
            }
            if body.get("topic_key") or body.get("topic"):
                dec_payload["topic_key"] = str(body.get("topic_key") or body.get("topic"))
            if body.get("context"):
                dec_payload["context"] = str(body["context"])
            if body.get("quorum") is not None:
                dec_payload["quorum"] = int(body["quorum"])
            sync_out["submitted_decision"] = rb.submit_decision(dec_payload)
        sync_out["briefing"] = rb.get_briefing(
            agent_id=agent_id,
            max_tokens=int(body.get("briefing_tokens") or 120),
        )
        sync_out["witness_cards"] = rb.get_witness_cards(
            agent_id=agent_id,
            topic_key=str(body.get("topic_key") or body.get("topic") or ""),
            context=str(body.get("context") or ""),
            max_tokens=min(250, int(body.get("witness_tokens") or 250)),
        )
        return sync_out

    def _write_paprika(
        self,
        board_id: str,
        agent_id: str,
        action: str,
        body: dict[str, Any],
        *,
        auth_role: str,
    ) -> dict[str, Any]:
        pb = self.pool.get_paprika_board(board_id)
        if action == "register_asset":
            res = pb.register_asset(body)
        elif action == "register_entity":
            res = pb.register_entity(body)
        elif action == "register_event":
            res = pb.register_event(body)
        elif action == "publish_contract":
            res = pb.publish_contract(body)
        elif action == "record_deadend":
            res = pb.record_deadend(body)
        elif action == "invalidate_deadends":
            if auth_role != "admin":
                raise AuthPermissionError("invalidate_deadends requires admin bearer token")
            res = pb.invalidate_deadends(body)
        elif action == "sync_file":
            owned_file = str(body.get("owned_file") or "").strip()
            content = str(body.get("content") or "")
            if not owned_file:
                raise ValueError("owned_file is required for sync_file")
            res = sync_paprika_file_to_board(
                pb,
                agent_id,
                owned_file,
                content,
                canonical_unit=normalize_scale_unit(str(body.get("scene_unit") or "m"), default="m"),
            )
        else:
            raise ValueError(f"unknown paprika write action: {action!r}")
        return {"ok": True, "mode": "paprika", "action": action, "result": res}

    # --- Unified Lease ---

    def lease(self, payload: Mapping[str, Any], *, auth_role: str = "admin") -> dict[str, Any]:
        mode = self._resolve_mode(payload.get("mode"))
        board_id = self._resolve_board_id(payload)
        self._check_board_access(board_id, mode=mode, auth_role=auth_role)
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        op = str(payload.get("op") or "acquire").strip().lower()
        if op not in ("acquire", "renew", "release", "query"):
            raise ValueError(f"unknown lease op {op!r}; choose from acquire, renew, release, query")
        inner = dict(payload.get("payload") or {}) if isinstance(payload.get("payload"), Mapping) else {}
        inner.setdefault("agent_id", agent_id)
        self.sessions.touch(agent_id)

        if auth_role == "hook" and op in ("renew", "release"):
            if not str(inner.get("lease_token") or "").strip():
                raise AuthPermissionError("lease_token is required for hook lease mutations")
            if inner.get("force"):
                inner["force"] = False

        if mode == "build":
            slot = self.pool.get(board_id)
            if op == "acquire":
                res = slot.acquire_lease(inner)
                lease_tok = str(
                    res.get("lease_token")
                    or (res.get("lease") or {}).get("lease_token")
                    or ""
                )
                if res.get("acquired") and lease_tok:
                    self.sessions.track_lease(
                        agent_id,
                        mode="build",
                        board_id=board_id,
                        lease_token=lease_tok,
                        params={"path": inner.get("path", ""), "symbol": inner.get("symbol", "")},
                    )
            elif op == "renew":
                res = slot.renew_lease(inner)
            elif op == "release":
                res = slot.release_lease(inner)
                if res.get("released"):
                    self.sessions.untrack_lease(agent_id, str(inner.get("lease_token") or ""))
            else:
                res = slot.query_leases(inner)
            return {"ok": True, "mode": "build", "op": op, "result": res}

        if mode == "research":
            rb = self.pool.get_research_board(board_id)
            if op == "acquire":
                res = rb.acquire_lease(inner)
                lease_tok = str(
                    res.get("lease_token")
                    or (res.get("lease") or {}).get("lease_token")
                    or ""
                )
                if res.get("acquired") and lease_tok:
                    self.sessions.track_lease(
                        agent_id,
                        mode="research",
                        board_id=board_id,
                        lease_token=lease_tok,
                        params={"source_key": res.get("source_key") or inner.get("source_key", "")},
                    )
            elif op == "renew":
                # ResearchBoard leases are idempotent re-acquires for the same holder.
                res = rb.acquire_lease(inner)
            elif op == "release":
                res = rb.release_lease(inner)
                if res.get("released"):
                    self.sessions.untrack_lease(agent_id, str(inner.get("lease_token") or ""))
            else:
                res = rb.get_leases(
                    agent_id=str(inner.get("filter_agent_id") or ""),
                    exclude_agent=str(inner.get("exclude_agent") or ""),
                    kind=str(inner.get("kind") or ""),
                )
            return {"ok": True, "mode": "research", "op": op, "result": res}

        pb = self.pool.get_paprika_board(board_id)
        if op == "acquire":
            res = pb.acquire_lease(inner)
            lease_tok = str(
                res.get("lease_token")
                or (res.get("lease") or {}).get("lease_token")
                or ""
            )
            if res.get("acquired") and lease_tok:
                tracked_params: dict[str, Any] = {
                    "region_or_file": inner.get("region_or_file", ""),
                    "entity_or_symbol": inner.get("entity_or_symbol", ""),
                }
                lease_key = str(
                    res.get("lease_key")
                    or (res.get("lease") or {}).get("lease_key")
                    or inner.get("lease_key")
                    or ""
                ).strip()
                if lease_key:
                    tracked_params["lease_key"] = lease_key
                self.sessions.track_lease(
                    agent_id,
                    mode="paprika",
                    board_id=board_id,
                    lease_token=lease_tok,
                    params=tracked_params,
                )
        elif op == "renew":
            res = pb.renew_lease(inner)
        elif op == "release":
            res = pb.release_lease(inner)
            if res.get("released"):
                self.sessions.untrack_lease(agent_id, str(inner.get("lease_token") or ""))
        else:
            res = pb.get_leases(
                agent_id=str(inner.get("filter_agent_id") or ""),
                exclude_agent=str(inner.get("exclude_agent") or ""),
                region_or_file=str(inner.get("region_or_file") or ""),
            )
        return {"ok": True, "mode": "paprika", "op": op, "result": res}

    # --- Unified Pre-flight Check ---

    def check(self, payload: Mapping[str, Any], *, auth_role: str = "admin") -> dict[str, Any]:
        mode = self._resolve_mode(payload.get("mode"))
        board_id = self._resolve_board_id(payload)
        self._check_board_access(board_id, mode=mode, auth_role=auth_role)
        agent_id = str(payload.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        self.sessions.touch(agent_id)

        if mode == "build":
            from swarm_coordinator.modes.build_mode import check_python_contract_kwargs

            worktree_raw = str(payload.get("worktree") or "").strip()
            owned_file = str(payload.get("owned_file") or "").strip()
            if not owned_file or (not worktree_raw and self.repo_path is None):
                raise ValueError("worktree and owned_file are required for build check")
            wt = self._resolve_checked_root(worktree_raw, auth_role=auth_role)
            target = (wt / owned_file).resolve()
            try:
                target.relative_to(wt)
            except ValueError as exc:
                raise ValueError(f"owned_file escapes worktree: {owned_file}") from exc
            if not target.is_file():
                return {"ok": False, "mode": "build", "file": owned_file, "mismatches": ["missing_owned_file"]}
            if target.suffix.lower() not in (".py", ".pyi"):
                return {
                    "ok": False,
                    "checked": False,
                    "mode": "build",
                    "file": owned_file,
                    "error": f"unsupported_language: build check currently validates Python files, not {target.suffix or 'unknown'}",
                    "mismatches": [],
                }
            target_src = target.read_text(encoding="utf-8", errors="replace")
            dep_sources: dict[str, str] = {}
            pinned = self.rcu_store.pin_generation() if self.rcu_store is not None else None
            dep_files = list(payload.get("dep_files") or ())
            if not dep_files:
                dep_files = [
                    p.relative_to(wt).as_posix()
                    for p in wt.rglob("*.py")
                    if p.resolve() != target and ".git" not in p.parts
                ]
            for rel_dep in dep_files:
                rel_norm = str(rel_dep).strip().lstrip("/")
                if not rel_norm or rel_norm == owned_file.lstrip("/"):
                    continue
                dep_text: str | None = None
                if pinned is not None:
                    entry = pinned.files.get(rel_norm)
                    if entry is not None and not entry.deleted:
                        ov = (pinned.rcu_gen_dir / rel_norm).resolve()
                        if ov.is_file():
                            dep_text = ov.read_text(encoding="utf-8", errors="replace")
                if dep_text is None:
                    dep_path = (wt / rel_norm).resolve()
                    try:
                        dep_path.relative_to(wt)
                    except ValueError:
                        continue
                    if dep_path.is_file():
                        dep_text = dep_path.read_text(encoding="utf-8", errors="replace")
                if dep_text is not None:
                    dep_sources[rel_norm] = dep_text
            mismatches = check_python_contract_kwargs(target_src, dep_sources)
            return {
                "ok": len(mismatches) == 0,
                "mode": "build",
                "file": owned_file,
                "mismatches": mismatches,
            }

        if mode == "research":
            rb = self.pool.get_research_board(board_id)
            claims = rb.get_claims(only_contradicted=True)
            open_hyps = rb.get_hypotheses(status="open")
            open_qs = rb.get_questions(status="open", exclude_posted_by=agent_id)
            decisions = rb.get_decisions(
                topic_key=str(payload.get("topic_key") or payload.get("topic") or ""),
                context=str(payload.get("context") or ""),
            )
            return {
                "ok": True,
                "mode": "research",
                "contradiction_count": len(claims.get("claims") or []),
                "open_hypotheses": len(open_hyps.get("hypotheses") or []),
                "open_peer_questions": len(open_qs.get("questions") or []),
                "converged_decisions": int(decisions.get("converged_count", 0)),
                "contested_decisions": int(decisions.get("contested_count", 0)),
                "open_decisions": int(decisions.get("open_count", 0)),
                "decisions": decisions.get("decisions") or [],
            }

        # Mode 3: paprika
        pb = self.pool.get_paprika_board(board_id)
        worktree_raw = str(payload.get("worktree") or "").strip()
        owned_file = str(payload.get("owned_file") or "").strip()
        scene_unit = normalize_scale_unit(str(payload.get("scene_unit") or "m"), default="m")
        if not owned_file or (not worktree_raw and self.repo_path is None):
            raise ValueError("worktree and owned_file are required for paprika check")
        root = self._resolve_checked_root(worktree_raw, auth_role=auth_role)
        if payload.get("sync_on_pass"):
            gate = gate_paprika_worker_commit(
                str(root),
                owned_file,
                agent_id=agent_id,
                board=pb,
                scene_unit=scene_unit,
            )
            return {"ok": bool(gate.get("accepted")), "mode": "paprika", **gate}

        target = (root / owned_file).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"owned_file escapes worktree: {owned_file}") from exc
        if not target.is_file():
            return {
                "ok": False,
                "mode": "paprika",
                "file": owned_file,
                "conflicts": [{"kind": "missing_owned_file", "file": owned_file}],
            }
        src = target.read_text(encoding="utf-8", errors="replace")
        extracted = extract_paprika_file_contracts(owned_file, src, canonical_unit=scene_unit)
        conflicts: list[dict[str, Any]] = list(extracted["unit_mismatches"])
        known_assets = set(pb._all_assets_lockfree().keys()) | set(extracted["registered_assets"])
        known_sorted = sorted(known_assets)
        for aid in extracted["referenced_assets"]:
            if aid not in known_assets:
                suggestion = find_drifted_asset_match(aid, known_sorted)
                conflicts.append({
                    "kind": "asset_id_drift" if suggestion else "missing_asset",
                    "asset_id": aid,
                    "file": owned_file,
                    "suggested_asset_id": suggestion,
                })
        ev_state = pb.get_events()
        board_emitters = sorted(e["event_name"] for e in (ev_state.get("events") or []) if e.get("emitters"))
        all_emitted = set(board_emitters) | set(extracted["emitted_events"].keys())
        if board_emitters:
            for ev in extracted["listened_events"]:
                if ev not in all_emitted:
                    conflicts.append({"kind": "dangling_subscriber", "event_name": ev, "file": owned_file})
        for ent in extracted["static_entities"]:
            if ent["layer"] != "solid":
                continue
            for peer in pb._all_entities_lockfree().values():
                if peer.entity_id == ent["entity_id"] or peer.owner_agent == agent_id:
                    continue
                if peer.layer != "solid" or peer.bounds_min is None or peer.bounds_max is None:
                    continue
                ov = compute_aabb_overlap(
                    ent["bounds_min"],
                    ent["bounds_max"],
                    peer.bounds_min,
                    peer.bounds_max,
                    a_unit=ent["scale_unit"],
                    b_unit=peer.scale_unit,
                )
                if ov is not None:
                    conflicts.append({"kind": "spatial_overlap", "entities": [ent["entity_id"], peer.entity_id]})
        return {"ok": len(conflicts) == 0, "mode": "paprika", "file": owned_file, "conflicts": conflicts}

    # --- Zero-Ceremony Hook Adapter ---

    def _resolve_git_toplevel_cached(self, path: Path) -> Path:
        key = str(path)
        with self._worktree_roots_lock:
            cached = self._worktree_toplevel_cache.get(key)
        if cached is not None and cached.exists():
            return cached
        ctx = resolve_repo_context(path)
        resolved = (ctx.toplevel if ctx is not None else path).resolve()
        with self._worktree_roots_lock:
            self._worktree_toplevel_cache[key] = resolved
        return resolved

    def _resolve_hook_worktree(
        self,
        payload: Mapping[str, Any],
        *,
        agent_id: str,
        mode: str,
        board_id: str,
        auth_role: str,
    ) -> Path | None:
        registered_raw = self.sessions.get_worktree(agent_id, mode=mode, board_id=board_id)
        registered_root: Path | None = None
        if registered_raw:
            try:
                reg_checked = self._resolve_checked_root(registered_raw, auth_role=auth_role)
                registered_root = self._resolve_git_toplevel_cached(reg_checked)
            except ValueError:
                registered_root = None

        raw = str(payload.get("worktree") or payload.get("cwd") or "").strip()
        if not raw:
            raw = registered_raw
        if not raw and self.repo_path is None:
            return None
        try:
            checked = self._resolve_checked_root(raw, auth_role=auth_role)
        except ValueError:
            return None
        wt_root = self._resolve_git_toplevel_cached(checked)
        if registered_root is not None and auth_role != "admin" and wt_root != registered_root:
            return None
        return wt_root

    def _resolve_hook_rcu_store(self, wt_root: Path | None) -> RCUOverlayStore | None:
        if self.rcu_store is not None:
            return self.rcu_store
        if wt_root is not None:
            key = str(wt_root)
            with self._worktree_roots_lock:
                if key in self._hook_rcu_store_cache:
                    return self._hook_rcu_store_cache[key]
            store = RCUOverlayStore.for_worktree(wt_root)
            with self._worktree_roots_lock:
                if len(self._hook_rcu_store_cache) >= 256:
                    self._hook_rcu_store_cache.clear()
                self._hook_rcu_store_cache[key] = store
            return store
        return None

    def _resolve_hook_witness_store(self, wt_root: Path | None) -> WitnessABIStore | None:
        target = wt_root if wt_root is not None else self.repo_path
        if target is None:
            return None
        key = str(target)
        with self._worktree_roots_lock:
            if key in self._hook_witness_store_cache:
                return self._hook_witness_store_cache[key]
        store = WitnessABIStore.for_worktree(target)
        with self._worktree_roots_lock:
            if len(self._hook_witness_store_cache) >= 256:
                self._hook_witness_store_cache.clear()
            self._hook_witness_store_cache[key] = store
        return store

    def _record_owned_edit_path(self, wt_root: Path | None, raw_path: str) -> None:
        if wt_root is None or not raw_path:
            return
        rel = normalize_repo_path(raw_path, cwd=str(wt_root))
        if not rel or rel.startswith(".."):
            return
        key = str(wt_root)
        with self._owned_paths_lock:
            self._recorded_owned_edits.setdefault(key, set()).add(rel)
            cached = self._owned_paths_cache.get(key)
            if cached is not None:
                cached[0].add(rel)

    def _schedule_owned_paths_refresh(self, wt_root: Path | None) -> None:
        if wt_root is None:
            return
        key = str(wt_root)
        with self._owned_paths_lock:
            if key in self._owned_paths_refresh_inflight or key in self._materializing_wt:
                return
            epoch_before = self._materialization_epoch.get(key, 0)
            edits_before = set(self._recorded_owned_edits.get(key, ()))
            self._owned_paths_refresh_inflight.add(key)

        def _worker() -> None:
            try:
                t0 = time.perf_counter()
                fresh = set(caller_owned_paths(wt_root))
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                with self._owned_paths_lock:
                    if key in self._materializing_wt or self._materialization_epoch.get(key, 0) != epoch_before:
                        return
                    current_edits = self._recorded_owned_edits.get(key, set())
                    newer_edits = current_edits - edits_before
                    self._recorded_owned_edits[key] = newer_edits
                    if newer_edits:
                        fresh.update(newer_edits)
                    is_slow = elapsed_ms > 10.0
                    prev = self._owned_paths_cache.get(key)
                    if prev is not None and prev[1]:
                        is_slow = True
                    self._owned_paths_cache[key] = (fresh, is_slow)
            except Exception:
                pass
            finally:
                with self._owned_paths_lock:
                    self._owned_paths_refresh_inflight.discard(key)

        t = threading.Thread(target=_worker, name="swarm-sidecar-owned-paths", daemon=True)
        t.start()

    def _mark_overlay_restored(self, wt_root: Path) -> None:
        key = str(wt_root)
        with self._owned_paths_lock:
            self._materializing_wt.discard(key)
            self._materialization_epoch[key] = self._materialization_epoch.get(key, 0) + 1

    def _get_cached_slow_owned_paths(self, wt_root: Path) -> tuple[frozenset[str] | None, bool]:
        key = str(wt_root)
        with self._owned_paths_lock:
            cached = self._owned_paths_cache.get(key)
            if cached is None:
                return None, False
            owned_set, is_slow = cached
            if not is_slow:
                return None, False
            merged = set(owned_set)
            recorded = self._recorded_owned_edits.get(key)
            if recorded:
                merged.update(recorded)
            return frozenset(merged), True

    def _enqueue_build_post_tool_use(
        self,
        wt_root: Path,
        *,
        agent_id: str,
        board_id: str,
        trigger: str,
        auth_role: str,
        test_paths: Sequence[str] = (),
    ) -> bool:
        job = _PostToolPublishJob(
            wt_root=wt_root,
            agent_id=agent_id,
            board_id=board_id,
            trigger=trigger,
            auth_role=auth_role,
            test_paths=tuple(str(p) for p in test_paths if p),
        )
        with self._post_tool_cond:
            if self._post_tool_closed:
                return False
            self._post_tool_queue.append(job)
            self._post_tool_enqueued += 1
            if self._post_tool_thread is None or not self._post_tool_thread.is_alive():
                self._post_tool_thread = threading.Thread(
                    target=self._post_tool_worker_loop,
                    name="sidecar-post-tool-publish",
                    daemon=True,
                )
                self._post_tool_thread.start()
            self._post_tool_cond.notify_all()
            return True

    def _run_build_post_tool_job(self, job: _PostToolPublishJob) -> bool:
        had_error = False
        try:
            self._publish_build_post_tool_use(
                job.wt_root,
                agent_id=job.agent_id,
                board_id=job.board_id,
                trigger=job.trigger,
                auth_role=job.auth_role,
                test_paths=job.test_paths,
            )
        except Exception:
            had_error = True
        if job.trigger == "commit_verified" and self.on_commit is not None:
            try:
                self.on_commit(job.agent_id, job.wt_root)
            except Exception:
                had_error = True
        return had_error

    def _post_tool_worker_loop(self) -> None:
        while True:
            with self._post_tool_cond:
                while not self._post_tool_queue and not self._post_tool_closed:
                    self._post_tool_cond.wait()
                if not self._post_tool_queue and self._post_tool_closed:
                    return
                job = self._post_tool_queue.popleft()
                self._post_tool_inflight += 1
            had_error = False
            try:
                had_error = self._run_build_post_tool_job(job)
            except Exception:
                had_error = True
            finally:
                with self._post_tool_cond:
                    self._post_tool_inflight -= 1
                    self._post_tool_completed += 1
                    if had_error:
                        self._post_tool_errors += 1
                    self._post_tool_cond.notify_all()

    def post_tool_queue_stats(self) -> dict[str, int]:
        with self._post_tool_cond:
            return {
                "pending": len(self._post_tool_queue),
                "inflight": self._post_tool_inflight,
                "enqueued": self._post_tool_enqueued,
                "completed": self._post_tool_completed,
                "errors": self._post_tool_errors,
            }

    def flush_post_tool_queue(self, timeout_s: float | None = 30.0) -> bool:
        """Wait until all currently enqueued PostToolUse publish/commit jobs complete."""
        deadline = None if timeout_s is None else (time.monotonic() + max(0.0, float(timeout_s)))
        with self._post_tool_cond:
            while self._post_tool_queue or self._post_tool_inflight > 0:
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        return False
                    self._post_tool_cond.wait(timeout=rem)
                else:
                    self._post_tool_cond.wait()
            return True

    def close(self, timeout_s: float = 10.0) -> None:
        """Drain queued PostToolUse publish/commit jobs and stop the background worker."""
        with self._post_tool_cond:
            self._post_tool_closed = True
            self._post_tool_cond.notify_all()
            th = self._post_tool_thread
        if th is not None and th.is_alive():
            th.join(timeout=max(0.0, float(timeout_s)))

    def _publish_build_post_tool_use(
        self,
        wt_root: Path,
        *,
        agent_id: str,
        board_id: str,
        trigger: str,
        auth_role: str,
        test_paths: Sequence[str] = (),
    ) -> dict[str, Any]:
        rcu_store = self._resolve_hook_rcu_store(wt_root)
        rcu_published = False
        rcu_generation = 0
        published_paths: list[str] = []
        if rcu_store is not None:
            try:
                pub = rcu_store.publish(wt_root, agent_id=agent_id, trigger=trigger)
                rcu_published = bool(pub.published)
                rcu_generation = int(pub.generation)
                published_paths = list(pub.published_paths)
            except OSError:
                pass

        candidate_paths = list(published_paths)
        if not candidate_paths:
            if trigger == "commit_verified":
                try:
                    proc = subprocess.run(
                        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
                        cwd=str(wt_root),
                        capture_output=True,
                        text=True,
                        timeout=3.0,
                        check=False,
                    )
                    if proc.returncode == 0:
                        candidate_paths = [ln.strip().lstrip("./") for ln in proc.stdout.splitlines() if ln.strip()]
                except (OSError, subprocess.SubprocessError):
                    candidate_paths = []
            else:
                try:
                    candidate_paths = list(collect_worktree_modified_paths(wt_root))
                except Exception:
                    candidate_paths = []

        contract_paths: list[str] = []
        symbols_changed: list[str] = []
        seen_symbols: set[str] = set()
        sig_parts: list[str] = []
        for rel in candidate_paths:
            norm_rel = rel.strip().lstrip("./")
            if not norm_rel:
                continue
            ext = Path(norm_rel).suffix.lower()
            if ext not in _CONTRACT_EXTENSIONS:
                continue
            if trigger == "commit_verified":
                try:
                    proc = subprocess.run(
                        ["git", "show", f"HEAD:{norm_rel}"],
                        cwd=str(wt_root),
                        capture_output=True,
                        timeout=3.0,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    continue
                if proc.returncode != 0:
                    continue
                content = proc.stdout.decode("utf-8", errors="replace")
            else:
                target = (wt_root / norm_rel).resolve()
                try:
                    target.relative_to(wt_root)
                except ValueError:
                    continue
                if not target.is_file() or target.is_symlink():
                    continue
                try:
                    content = target.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
            contract_paths.append(norm_rel)
            try:
                surf = extract_file_surface(norm_rel, content)
            except Exception:
                continue
            for sym in surf.symbols:
                if sym.name and sym.name not in seen_symbols:
                    seen_symbols.add(sym.name)
                    symbols_changed.append(sym.name)
                    if len(sig_parts) < 8:
                        sig_parts.append(f"{norm_rel}:{sym.signature or sym.name}"[:120])

        contract_published = False
        contract_result: dict[str, Any] | None = None
        board_paths = contract_paths or published_paths
        if board_paths and self.pool.decision_factory is not None:
            summary_tail = "; ".join(sig_parts[:4]) if sig_parts else ", ".join(board_paths[:4])
            summary_text = f"{trigger} ({agent_id}): {summary_tail}"[:320]
            contract_body: dict[str, Any] = {
                "agent_id": agent_id,
                "kind": "claim",
                "paths": board_paths,
                "files_touched": board_paths,
                "symbols": symbols_changed[:32],
                "focus_symbols": symbols_changed[:32],
                "symbols_changed": symbols_changed[:32],
                "summary": summary_text,
                "trigger": trigger,
                "rcu_generation": rcu_generation,
            }
            head_sha = self._git_head_id(wt_root)
            if head_sha:
                contract_body["head_sha"] = head_sha
            try:
                wres = self._write_build(board_id, "publish_contract", contract_body, auth_role=auth_role)
                contract_published = bool(wres.get("ok"))
                contract_result = wres.get("result") if isinstance(wres.get("result"), dict) else None
            except ValueError:
                # SQLite-backed DecisionBoardSlot ingests its coordinator log exclusively.
                contract_published = False

        witnesses_published = 0
        witness_store = self._resolve_hook_witness_store(wt_root)
        # Only extract witnesses on test_green (never commit_verified, where HEAD already contains
        # the commit and would overwrite earlier witnesses with an empty self-comparison).
        if (
            trigger == "test_green"
            and os.environ.get("SWARM_SIDECAR_ASYNC_WITNESS", "1") != "0"
            and witness_store is not None
            and candidate_paths
        ):
            try:
                w_pub = extract_and_publish_witnesses_for_worktree(
                    wt_root,
                    witness_store=witness_store,
                    agent_id=agent_id,
                    modified_paths=candidate_paths,
                    test_paths=test_paths,
                    rcu_generation=rcu_generation,
                )
                if w_pub is not None:
                    witnesses_published = int(getattr(w_pub, "total_diverging_witnesses", 0) or 0)
            except Exception:
                witnesses_published = 0

        return {
            "trigger": trigger,
            "rcu_published": rcu_published,
            "rcu_generation": rcu_generation,
            "published_paths": published_paths,
            "contract_published": contract_published,
            "contract_paths": contract_paths,
            "symbols_changed": symbols_changed[:32],
            "witnesses_published": witnesses_published,
            **({"contract_result": contract_result} if contract_result is not None else {}),
        }

    def handle_hook(self, payload: Mapping[str, Any], *, auth_role: str = "hook") -> dict[str, Any]:
        mode = self._resolve_mode(payload.get("mode"))
        board_id = self._resolve_board_id(payload)
        self._check_board_access(board_id, mode=mode, auth_role=auth_role)
        event = str(payload.get("event") or payload.get("hook_event_name") or "").strip()
        agent_id = str(payload.get("agent_id") or "worker").strip() or "worker"
        tool_name = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), Mapping) else {}
        path = str(tool_input.get("file_path") or tool_input.get("path") or payload.get("path") or "").strip()

        if event == "SessionStart":
            reg = self.register_worker(
                {
                    "agent_id": agent_id,
                    "mode": mode,
                    "board_id": board_id,
                    "worktree": str(payload.get("worktree") or payload.get("cwd") or ""),
                    "session_token": str(payload.get("session_token") or ""),
                },
                auth_role=auth_role,
                auto_registered=True,
            )
            if mode == "build":
                try:
                    wt_root = self._resolve_hook_worktree(
                        payload, agent_id=agent_id, mode=mode, board_id=board_id, auth_role=auth_role
                    )
                    self._schedule_owned_paths_refresh(wt_root)
                except (AuthPermissionError, OSError):
                    pass
            return {"ok": True, "event": event, "mode": mode, "worker": reg.get("worker")}

        if event in ("Stop", "SessionEnd"):
            if mode == "build":
                try:
                    wt_root = self._resolve_hook_worktree(
                        payload, agent_id=agent_id, mode=mode, board_id=board_id, auth_role=auth_role
                    )
                    rcu_store = self._resolve_hook_rcu_store(wt_root)
                    if wt_root is not None and rcu_store is not None:
                        restore_ts_rcu_overlays(wt_root, store=rcu_store)
                        self._mark_overlay_restored(wt_root)
                except (AuthPermissionError, OSError):
                    pass
            unreg = self.unregister_worker(
                {
                    "agent_id": agent_id,
                    "mode": mode,
                    "board_id": board_id,
                    "reason": event.lower(),
                    "session_token": str(payload.get("session_token") or ""),
                },
                auth_role=auth_role,
            )
            return {
                "ok": True,
                "event": event,
                "mode": mode,
                "leases_released": int(unreg.get("leases_released", 0)),
                "unregistered": unreg,
            }

        if event == "PreToolUse":
            auto_worker: dict[str, Any] | None = None
            if not self.sessions.is_active(agent_id, mode=mode, board_id=board_id):
                auto_res = self.register_worker(
                    {
                        "agent_id": agent_id,
                        "mode": mode,
                        "board_id": board_id,
                        "worktree": str(payload.get("worktree") or payload.get("cwd") or ""),
                    },
                    auth_role=auth_role,
                    auto_registered=True,
                )
                if isinstance(auto_res, dict) and isinstance(auto_res.get("worker"), dict):
                    auto_worker = auto_res["worker"]
            read_res = self.read(
                {
                    "mode": mode,
                    "board_id": board_id,
                    "agent_id": agent_id,
                    "focus_paths": [path] if path else [],
                    "max_tokens": 120,
                    "peek": True,
                },
                auth_role=auth_role,
            )
            brief = read_res.get("briefing") or {}
            text_parts: list[str] = []
            if isinstance(brief, dict):
                btext = str(brief.get("text") or brief.get("summary") or "").strip()
                if btext:
                    text_parts.append(btext)
            out: dict[str, Any] = {"ok": True, "event": event, "mode": mode, "tool_name": tool_name}
            if auto_worker is not None:
                out["worker"] = auto_worker
            if mode == "build":
                wt_root = self._resolve_hook_worktree(
                    payload, agent_id=agent_id, mode=mode, board_id=board_id, auth_role=auth_role
                )
                rcu_store = self._resolve_hook_rcu_store(wt_root)
                if wt_root is not None and rcu_store is not None:
                    if tool_name in TEST_TOOLS:
                        cmd = str(tool_input.get("command") or tool_input.get("cmd") or "").strip()
                        (
                            has_git_mutation,
                            has_unsafe_git_mutation,
                            verify_exts,
                            explicit_seeds,
                            extra_owned,
                        ) = _classify_shell_verify_command(wt_root, cmd)
                        if has_unsafe_git_mutation or (has_git_mutation and not verify_exts):
                            restored = restore_ts_rcu_overlays(wt_root, store=rcu_store)
                            self._mark_overlay_restored(wt_root)
                            if restored:
                                out["ts_rcu_restored"] = restored
                                out["rcu_restored"] = restored
                        elif verify_exts:
                            wt_key = str(wt_root)
                            with self._owned_paths_lock:
                                self._materializing_wt.add(wt_key)
                                self._materialization_epoch[wt_key] = self._materialization_epoch.get(wt_key, 0) + 1
                            cached_owned, use_cached_owned = self._get_cached_slow_owned_paths(wt_root)
                            eff_owned: set[str] | None = None
                            if use_cached_owned and cached_owned is not None:
                                eff_owned = set(cached_owned)
                                if extra_owned:
                                    eff_owned.update(extra_owned)
                            elif extra_owned:
                                eff_owned = set(extra_owned)
                            mat = materialize_ts_rcu_overlays(
                                wt_root,
                                store=rcu_store,
                                agent_id=agent_id,
                                owned_paths=eff_owned,
                                trust_owned_paths=use_cached_owned,
                                seed_paths=explicit_seeds or None,
                                scope_to_import_cone=True,
                                extensions=verify_exts,
                            )
                            if not mat.materialized_paths:
                                with self._owned_paths_lock:
                                    self._materializing_wt.discard(wt_key)
                                if not use_cached_owned:
                                    self._schedule_owned_paths_refresh(wt_root)
                            if mat.materialized_paths:
                                out["ts_rcu_generation"] = mat.generation
                                out["ts_rcu_materialized"] = list(mat.materialized_paths)
                                out["rcu_generation"] = mat.generation
                                out["rcu_materialized"] = list(mat.materialized_paths)
                                if verify_exts <= TS_JS_OVERLAY_EXTENSIONS:
                                    lang_label = "TS "
                                elif verify_exts <= PY_OVERLAY_EXTENSIONS:
                                    lang_label = "Python "
                                else:
                                    lang_label = ""
                                text_parts.append(
                                    f"Peer {lang_label}RCU overlay(s) materialized for verification "
                                    f"(gen {mat.generation}): {', '.join(mat.materialized_paths[:6])}"
                                )
                    elif tool_name in EDIT_TOOLS and path:
                        self._record_owned_edit_path(wt_root, path)
                    elif tool_name in ("Glob", "Grep"):
                        peer_new, rcu_gen = _match_peer_new_files_for_discovery(
                            wt_root,
                            rcu_store=rcu_store,
                            agent_id=agent_id,
                            tool_name=tool_name,
                            tool_input=tool_input,
                        )
                        if peer_new:
                            out["rcu_peer_new_files"] = peer_new
                            out["rcu_generation"] = int(rcu_gen)
                            for ent in peer_new[:4]:
                                sigs = ", ".join(str(s) for s in (ent.get("signatures") or ent.get("symbols") or ())[:4])
                                sig_suffix = f" ({sigs})" if sigs else ""
                                ov_p = ent.get("rcu_overlay_path") or ""
                                loc_suffix = f" -> {ov_p}" if ov_p else ""
                                text_parts.append(
                                    f"Peer-created file (gen {ent.get('generation', rcu_gen)}): "
                                    f"{ent['path']}{sig_suffix}{loc_suffix}"
                                )
                    elif tool_name in READ_TOOLS and path:
                        rel_read = normalize_repo_path(path, cwd=str(wt_root))
                        shadow_path, rcu_gen = resolve_read_through_file(
                            wt_root,
                            rel_read,
                            store=rcu_store,
                            agent_id=agent_id,
                            require_import_edge=False,
                        )
                        if shadow_path is not None:
                            out["rcu_overlay_path"] = str(shadow_path)
                            out["rcu_generation"] = int(rcu_gen)
                            text_parts.append(
                                f"[Swarm RCU overlay gen {rcu_gen}] `{rel_read}` has a verified peer update "
                                f"(read-only): {shadow_path}"
                            )
                            witness_store = self._resolve_hook_witness_store(wt_root)
                            if witness_store is not None:
                                w_key = (agent_id, rel_read)
                                d_key = (agent_id, f"{rel_read}::delta")
                                with self._read_witness_lock:
                                    prev_w_gen = self._read_witness_delivered.get(w_key, -1)
                                    prev_d_gen = self._read_witness_delivered.get(d_key, -1)
                                    first_w_for_gen = int(rcu_gen) > prev_w_gen
                                    first_d_for_gen = int(rcu_gen) > prev_d_gen
                                if first_w_for_gen or first_d_for_gen:
                                    full_shadow_text: str | None = None
                                    read_slice = ""
                                    try:
                                        full_shadow_text = shadow_path.read_text(encoding="utf-8", errors="replace")
                                        read_slice = full_shadow_text
                                        offset = tool_input.get("offset")
                                        limit = tool_input.get("limit")
                                        if isinstance(offset, int) and offset > 0:
                                            slice_lines = read_slice.splitlines()
                                            end_idx = (offset - 1 + limit) if isinstance(limit, int) and limit > 0 else None
                                            read_slice = "\n".join(slice_lines[offset - 1 : end_idx])
                                    except OSError:
                                        full_shadow_text = None
                                        read_slice = ""
                                    w_entries = (
                                        witness_store.query_for_caller(
                                            agent_id, [rel_read], check_read_set=False
                                        )
                                        if read_slice.strip()
                                        else []
                                    )
                                    # Drop stale witnesses whose surface hash does not match the
                                    # pinned RCU shadow file (e.g. an untested commit_verified
                                    # republish), while preserving valid witnesses across retests
                                    # and multi-peer disjoint merged overlays.
                                    if full_shadow_text is not None and w_entries:
                                        shadow_surf = compute_abi_surface(rel_read, full_shadow_text)
                                        shadow_ch = f"{shadow_surf.file_abi_hash}:{shadow_surf.body_hash}"
                                        filtered_w = []
                                        for e in w_entries:
                                            ch = getattr(e, "agent_content_hashes", None) or {}
                                            if isinstance(ch, Mapping) and len(ch) > 1:
                                                sym_hashes = getattr(e, "symbol_abi_hashes", None) or {}
                                                if all(
                                                    shadow_surf.symbol_abi_hashes.get(s) == h
                                                    for s, h in sym_hashes.items()
                                                ):
                                                    filtered_w.append(e)
                                            else:
                                                w_ch = ch.get(getattr(e, "agent_id", "")) if isinstance(ch, Mapping) else None
                                                if not w_ch or w_ch == shadow_ch:
                                                    filtered_w.append(e)
                                        w_entries = filtered_w
                                    delta_lines: list[str] = []
                                    if first_d_for_gen and w_entries:
                                        slice_idents = (
                                            set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", read_slice))
                                            if read_slice
                                            else set()
                                        )
                                        card_text = format_witness_briefing(
                                            w_entries,
                                            symbol_scoped=True,
                                            include_contract_delta_diff=False,
                                            max_tokens=160,
                                            affected_symbols=slice_idents or None,
                                        )
                                        delta_lines = [
                                            ln for ln in card_text.splitlines() if ln.strip().startswith("delta:")
                                        ]
                                    w_text, w_list = (
                                        format_compact_read_witness_deltas(
                                            w_entries,
                                            read_content=read_slice,
                                            max_lines=3,
                                            max_tokens=120,
                                        )
                                        if first_w_for_gen and w_entries
                                        else ("", [])
                                    )
                                    if delta_lines:
                                        with self._read_witness_lock:
                                            self._read_witness_delivered[d_key] = int(rcu_gen)
                                        out["contract_deltas"] = delta_lines
                                        text_parts.extend(delta_lines)
                                    if w_text:
                                        with self._read_witness_lock:
                                            self._read_witness_delivered[w_key] = int(rcu_gen)
                                        out["witness_deltas"] = w_text.splitlines()
                                        out["counterfactual_witnesses"] = w_list
                                        text_parts.append(w_text)
            combined_text = "\n".join(text_parts).strip()
            if combined_text:
                out["hookSpecificOutput"] = {
                    "hookEventName": "PreToolUse",
                    "additionalContext": combined_text,
                }
            return out

        if event == "PostToolUseFailure":
            restored_fail: list[str] = []
            if mode == "build" and tool_name in TEST_TOOLS:
                try:
                    wt_root = self._resolve_hook_worktree(
                        payload, agent_id=agent_id, mode=mode, board_id=board_id, auth_role=auth_role
                    )
                    rcu_store = self._resolve_hook_rcu_store(wt_root)
                    if wt_root is not None and rcu_store is not None:
                        restored_fail = restore_ts_rcu_overlays(wt_root, store=rcu_store)
                        self._mark_overlay_restored(wt_root)
                except (AuthPermissionError, OSError):
                    pass
            err_text = str(payload.get("error") or payload.get("tool_response") or "").strip()
            if mode == "build" and err_text:
                self.write(
                    {
                        "mode": "build",
                        "board_id": board_id,
                        "agent_id": agent_id,
                        "action": "record_deadend",
                        "payload": {"path": path, "digest": err_text[:160]},
                    },
                    auth_role=auth_role,
                )
            elif mode == "paprika" and err_text:
                self.write(
                    {
                        "mode": "paprika",
                        "board_id": board_id,
                        "agent_id": agent_id,
                        "action": "record_deadend",
                        "payload": {"region_or_file": path or "scene", "kind": "tool_failure", "digest": err_text[:160]},
                    },
                    auth_role=auth_role,
                )
            out_fail: dict[str, Any] = {"ok": True, "event": event, "mode": mode, "recorded_failure": bool(err_text)}
            if restored_fail:
                out_fail["ts_rcu_restored"] = restored_fail
                out_fail["rcu_restored"] = restored_fail
            return out_fail

        # PostToolUse: touch session, restore any temporary TS RCU overlays, and publish
        # verified RCU overlays + TS/Python contracts on green tests or git commits.
        self.sessions.touch(agent_id, mode=mode, board_id=board_id)
        out_post: dict[str, Any] = {
            "ok": True,
            "event": event or "PostToolUse",
            "mode": mode,
            "tool_name": tool_name,
        }
        if mode == "build" and tool_name in EDIT_TOOLS and path:
            wt_root = self._resolve_hook_worktree(
                payload, agent_id=agent_id, mode=mode, board_id=board_id, auth_role=auth_role
            )
            self._record_owned_edit_path(wt_root, path)
        if mode == "build" and tool_name in TEST_TOOLS:
            wt_root = self._resolve_hook_worktree(
                payload, agent_id=agent_id, mode=mode, board_id=board_id, auth_role=auth_role
            )
            rcu_store = self._resolve_hook_rcu_store(wt_root)
            if wt_root is not None and rcu_store is not None:
                restored = restore_ts_rcu_overlays(wt_root, store=rcu_store)
                self._mark_overlay_restored(wt_root)
                if restored:
                    out_post["ts_rcu_restored"] = restored
                    out_post["rcu_restored"] = restored
            if wt_root is not None:
                self._schedule_owned_paths_refresh(wt_root)

            cmd = str(tool_input.get("command") or tool_input.get("cmd") or "").strip()
            output, failed = _extract_tool_output(dict(payload))
            trigger: str | None = None
            if not failed and detect_git_command(cmd) == "commit":
                trigger = "commit_verified"
            elif _is_sidecar_test_command(cmd) and _is_green_test_output(payload, cmd, output, failed=failed):
                trigger = "test_green"

            if trigger is not None and wt_root is not None:
                queued = self._enqueue_build_post_tool_use(
                    wt_root,
                    agent_id=agent_id,
                    board_id=board_id,
                    trigger=trigger,
                    auth_role=auth_role,
                    test_paths=_extract_explicit_verify_file_seeds(wt_root, cmd),
                )
                out_post["trigger"] = trigger
                out_post["post_tool_queued"] = queued
        return out_post

    # --- HTTP & MCP Dispatchers ---

    def handle_http_get(
        self,
        path: str,
        params: Mapping[str, Sequence[str]],
        *,
        auth_role: str = "admin",
    ) -> tuple[int, dict[str, Any]]:
        def _p(key: str, default: str = "") -> str:
            vals = params.get(key)
            return vals[0] if vals else default

        if path == "/sidecar/health":
            return 200, self.health()
        if path == "/sidecar/session/workers":
            if auth_role != "admin":
                return 403, {"ok": False, "error": "session/workers requires admin bearer token"}
            mode = _p("mode").strip().lower() or None
            if mode is not None and mode not in VALID_MODES:
                return 400, {"error": f"unknown mode: {mode}"}
            if mode is not None and mode not in self.allowed_modes:
                return 403, {"error": f"mode {mode!r} disabled on this sidecar"}
            board_id = _p("board_id").strip() or None
            active_only = _p("active_only", "true").strip().lower() not in ("0", "false", "no")
            return 200, {
                "ok": True,
                "workers": self.sessions.list_workers(mode=mode, board_id=board_id, active_only=active_only),
            }
        return 404, {"error": "not found"}

    def handle_http_post(
        self,
        path: str,
        body: Mapping[str, Any],
        *,
        auth_role: str = "admin",
    ) -> tuple[int, dict[str, Any]]:
        try:
            if path == "/sidecar/session/register":
                return 200, self.register_worker(body, auth_role=auth_role)
            if path == "/sidecar/session/unregister":
                return 200, self.unregister_worker(body, auth_role=auth_role)
            if path == "/sidecar/read":
                return 200, self.read(body, auth_role=auth_role)
            if path == "/sidecar/write":
                return 200, self.write(body, auth_role=auth_role)
            if path == "/sidecar/lease":
                return 200, self.lease(body, auth_role=auth_role)
            if path == "/sidecar/check":
                return 200, self.check(body, auth_role=auth_role)
            if path == "/sidecar/hook":
                return 200, self.handle_hook(body, auth_role=auth_role)
            return 404, {"error": "not found"}
        except ModeIsolationError as exc:
            return 403, {"error": str(exc)}
        except AuthPermissionError as exc:
            return 403, {"error": str(exc)}
        except BoardNotFoundError as exc:
            return 404, {"error": str(exc)}
        except (ValueError, TypeError) as exc:
            return 400, {"error": str(exc) or "invalid sidecar request"}

    def handle_lifecycle_get(
        self,
        path: str,
        params: Mapping[str, Sequence[str]],
        *,
        auth_role: str = "admin",
    ) -> tuple[int, dict[str, Any]]:
        del auth_role
        if not self.enable_smat_lifecycle or self.smat_lifecycle is None:
            return 404, {"ok": False, "error": "SMAT peer lifecycle is disabled (pass --enable-smat-lifecycle)"}
        if path == "/lifecycle/status":
            vals = params.get("agent_id")
            agent_id = vals[0] if vals else None
            return 200, self.smat_lifecycle.status(agent_id=agent_id)
        return 404, {"ok": False, "error": "not found"}

    def handle_lifecycle_post(
        self,
        path: str,
        body: Mapping[str, Any],
        *,
        auth_role: str = "admin",
    ) -> tuple[int, dict[str, Any]]:
        if not self.enable_smat_lifecycle or self.smat_lifecycle is None:
            return 404, {"ok": False, "error": "SMAT peer lifecycle is disabled (pass --enable-smat-lifecycle)"}
        try:
            if path == "/lifecycle/recruit":
                return 200, self.smat_lifecycle.recruit(
                    recruiter_id=str(body.get("recruiter_id") or ""),
                    subtask=str(body.get("subtask") or ""),
                    inherit_context=bool(body.get("inherit_context", False)),
                    handoff_note=str(body.get("handoff_note") or ""),
                    context_summary=str(body.get("context_summary") or ""),
                    metadata=body.get("metadata") if isinstance(body.get("metadata"), Mapping) else None,
                )
            if path == "/lifecycle/wait":
                block_wait = bool(body.get("block", False))
                if block_wait:
                    if auth_role == "hook":
                        raise AuthPermissionError(
                            "hook callers must use non-blocking lifecycle waits (block=false)"
                        )
                    if not self._blocking_wait_sem.acquire(blocking=False):
                        return 429, {
                            "ok": False,
                            "code": "blocking_wait_capacity_exceeded",
                            "retryable": True,
                            "error": "concurrent blocking wait capacity exceeded; retry or use block=false",
                        }
                    try:
                        return 200, self.smat_lifecycle.wait(
                            agent_id=str(body.get("agent_id") or ""),
                            target_agent_id=body.get("target_agent_id"),
                            ttl_s=body.get("ttl_s"),
                            block=True,
                        )
                    finally:
                        self._blocking_wait_sem.release()
                return 200, self.smat_lifecycle.wait(
                    agent_id=str(body.get("agent_id") or ""),
                    target_agent_id=body.get("target_agent_id"),
                    ttl_s=body.get("ttl_s"),
                    block=False,
                )
            if path == "/lifecycle/wake":
                return 200, self.smat_lifecycle.wake(
                    waker_id=str(body.get("waker_id") or ""),
                    target_agent_id=str(body.get("target_agent_id") or ""),
                    reason=str(body.get("reason") or ""),
                )
            if path == "/lifecycle/retire":
                target_agent_id = str(body.get("agent_id") or "")
                if auth_role == "hook":
                    self.sessions.verify_session_token(
                        target_agent_id,
                        str(body.get("session_token") or ""),
                    )
                raw_artifacts = body.get("artifacts")
                artifacts = raw_artifacts if isinstance(raw_artifacts, Sequence) and not isinstance(raw_artifacts, (str, bytes)) else None
                return 200, self.smat_lifecycle.retire(
                    agent_id=target_agent_id,
                    artifacts=artifacts,
                    crashed=bool(body.get("crashed", False)),
                    reason=str(body.get("reason") or ""),
                )
            if path == "/lifecycle/status":
                return 200, self.smat_lifecycle.status(agent_id=body.get("agent_id"))
            return 404, {"ok": False, "error": "not found"}
        except AuthPermissionError as exc:
            return 403, {"ok": False, "error": str(exc)}
        except SMATLifecycleError as exc:
            return exc.http_status, exc.to_dict()
        except (ValueError, TypeError) as exc:
            return 400, {"ok": False, "error": str(exc) or "invalid lifecycle request"}

    def handle_mcp_request(
        self,
        req: Mapping[str, Any],
        *,
        auth_role: str = "admin",
        header_session_token: str = "",
    ) -> dict[str, Any]:
        return dispatch_sidecar_mcp_request(
            self,
            req,
            auth_role=auth_role,
            header_session_token=header_session_token,
        )


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 MCP Server (HTTP + stdio)
# ---------------------------------------------------------------------------


def dispatch_sidecar_mcp_request(
    service: SidecarService,
    req: Mapping[str, Any],
    *,
    auth_role: str = "admin",
    header_session_token: str = "",
) -> dict[str, Any]:
    """Handle one JSON-RPC 2.0 MCP request against `SidecarService`."""
    req_id = req.get("id")
    method = str(req.get("method", ""))
    params = req.get("params") if isinstance(req.get("params"), Mapping) else {}

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok({
            "protocolVersion": "2024-11-05",
            "serverInfo": {
                "name": "swarm-sidecar",
                "version": "0.1.0",
                "mode": service.mode,
                "allowed_modes": sorted(service.allowed_modes),
            },
            "capabilities": {"tools": {}},
        })
    if method == "notifications/initialized":
        return ok({})
    if method == "tools/list":
        return ok({"tools": service.tool_definitions})
    if method == "tools/call":
        name = str(params.get("name", ""))
        args = params.get("arguments") if isinstance(params.get("arguments"), Mapping) else {}
        try:
            if name == "sidecar_register":
                action = str(args.get("action") or "register").strip().lower()
                eff_args = dict(args)
                if not str(eff_args.get("session_token") or "").strip() and header_session_token:
                    eff_args["session_token"] = header_session_token
                if action == "unregister":
                    payload = service.unregister_worker(
                        eff_args,
                        auth_role=auth_role,
                    )
                elif action == "register":
                    payload = service.register_worker(eff_args, auth_role=auth_role)
                else:
                    raise ValueError(f"unknown register action: {action!r}")
            elif name == "sidecar_read":
                payload = service.read(args, auth_role=auth_role)
            elif name == "sidecar_write":
                payload = service.write(args, auth_role=auth_role)
            elif name == "sidecar_lease":
                payload = service.lease(args, auth_role=auth_role)
            elif name == "sidecar_check":
                payload = service.check(args, auth_role=auth_role)
            elif name in (
                "lifecycle_recruit",
                "lifecycle_wait",
                "lifecycle_wake",
                "lifecycle_retire",
                "lifecycle_status",
            ):
                if not service.enable_smat_lifecycle or service.smat_lifecycle is None:
                    return err(-32601, f"tool disabled (pass --enable-smat-lifecycle): {name}")
                route_map = {
                    "lifecycle_recruit": "/lifecycle/recruit",
                    "lifecycle_wait": "/lifecycle/wait",
                    "lifecycle_wake": "/lifecycle/wake",
                    "lifecycle_retire": "/lifecycle/retire",
                    "lifecycle_status": "/lifecycle/status",
                }
                code, payload = service.handle_lifecycle_post(route_map[name], args, auth_role=auth_role)
                if code >= 400:
                    rpc_code = (
                        -32003
                        if code == 403
                        else (-32029 if code == 429 else (-32009 if code == 409 else -32602))
                    )
                    return err(rpc_code, json.dumps(payload, sort_keys=True))
            else:
                return err(-32601, f"unknown tool: {name}")
        except (ModeIsolationError, AuthPermissionError) as exc:
            return err(-32003, str(exc))
        except BoardNotFoundError as exc:
            return err(-32004, str(exc))
        except (KeyError, ValueError, TypeError) as exc:
            return err(-32602, f"invalid arguments for {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            return err(-32603, f"internal tool error in {name}: {exc}")
        return ok({"content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}]})
    return err(-32601, f"unknown method: {method}")


def _blocking_wait_http_timeout(raw_ttl: Any, base_timeout: float) -> float:
    """Compute an HTTP client timeout that exceeds a bounded blocking lifecycle wait."""
    try:
        ttl = float(DEFAULT_WAIT_TTL_S if raw_ttl is None else raw_ttl)
    except (TypeError, ValueError):
        ttl = DEFAULT_WAIT_TTL_S
    if not math.isfinite(ttl) or ttl <= 0.0:
        ttl = DEFAULT_WAIT_TTL_S
    bounded = min(ttl, HARD_MAX_WAIT_TTL_S)
    return max(float(base_timeout), bounded + 5.0)


def serve_sidecar_stdio(
    service: SidecarService | None = None,
    *,
    remote_url: str | None = None,
    token: str | None = None,
    default_board_id: str | None = None,
    default_mode: str | None = None,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    auth_role: str = "admin",
) -> None:
    """Serve newline-delimited JSON-RPC 2.0 MCP requests over stdio (in-process or HTTP proxy)."""
    if service is None and not remote_url:
        raise ValueError("serve_sidecar_stdio requires either an in-process service or remote_url")

    proxy_url = f"{remote_url.rstrip('/')}/mcp" if remote_url else ""
    stdout_lock = threading.Lock()
    inflight_threads: list[threading.Thread] = []

    def _emit(resp_obj: dict[str, Any]) -> None:
        line_out = json.dumps(resp_obj) + "\n"
        with stdout_lock:
            stdout.write(line_out)
            stdout.flush()

    def _is_blocking_lifecycle_wait(req_obj: Any) -> bool:
        if not isinstance(req_obj, dict) or req_obj.get("method") != "tools/call":
            return False
        rpc_params = req_obj.get("params")
        if not isinstance(rpc_params, dict) or rpc_params.get("name") != "lifecycle_wait":
            return False
        rpc_args = rpc_params.get("arguments")
        return isinstance(rpc_args, dict) and bool(rpc_args.get("block", False))

    def _handle_one(req_obj: Any) -> dict[str, Any]:
        if service is not None:
            return dispatch_sidecar_mcp_request(service, req_obj, auth_role=auth_role)
        if isinstance(req_obj, dict) and req_obj.get("method") == "tools/call":
            params = req_obj.get("params")
            if isinstance(params, dict):
                tool_args = params.get("arguments")
                if not isinstance(tool_args, dict):
                    tool_args = {}
                    params["arguments"] = tool_args
                if default_board_id:
                    tool_args.setdefault("board_id", default_board_id)
                if default_mode and default_mode in VALID_MODES:
                    tool_args.setdefault("mode", default_mode)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        payload_bytes = json.dumps(req_obj).encode("utf-8")
        proxy_timeout = 15.0
        if _is_blocking_lifecycle_wait(req_obj):
            rpc_args = req_obj["params"]["arguments"]
            proxy_timeout = _blocking_wait_http_timeout(rpc_args.get("ttl_s"), 15.0)
        try:
            if proxy_url.startswith("unix://"):
                sock_path = urllib.parse.urlsplit(proxy_url).path
                if sock_path.endswith("/mcp"):
                    sock_path = sock_path[: -len("/mcp")]
                conn = _UnixHTTPConnection(sock_path, timeout=proxy_timeout)
                try:
                    conn.request("POST", "/mcp", body=payload_bytes, headers=headers)
                    http_resp = conn.getresponse()
                    raw_body = http_resp.read().decode("utf-8", errors="replace")
                    if http_resp.status >= 400:
                        raise RuntimeError(f"HTTP Error {http_resp.status}: {raw_body}")
                    return json.loads(raw_body)
                finally:
                    conn.close()
            http_req = urllib.request.Request(
                proxy_url,
                data=payload_bytes,
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(http_req, timeout=proxy_timeout) as http_resp:
                return json.loads(http_resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            req_id = req_obj.get("id") if isinstance(req_obj, dict) else None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)}}

    try:
        for line in stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except json.JSONDecodeError as exc:
                _emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
                continue
            if _is_blocking_lifecycle_wait(req):
                inflight_threads = [t for t in inflight_threads if t.is_alive()]

                def _run_blocking(req_item: Any = req) -> None:
                    _emit(_handle_one(req_item))

                t = threading.Thread(target=_run_blocking, daemon=True)
                t.start()
                inflight_threads.append(t)
            else:
                _emit(_handle_one(req))
    finally:
        for t in inflight_threads:
            t.join()


# ---------------------------------------------------------------------------
# Unified Thin Sidecar Server & Client
# ---------------------------------------------------------------------------


class _UnixHTTPConnection(HTTPConnection):
    """HTTPConnection over a local AF_UNIX domain socket."""

    def __init__(self, socket_path: str, timeout: float = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class SidecarClient:
    """Thread-safe HTTP client for both unified `/sidecar/*` + `/mcp` and native board routes."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        board_id: str = "default",
        mode: str = "build",
        timeout: float = 10.0,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url.rstrip("/"))
        self.base_url = base_url.rstrip("/")
        self.scheme = parsed.scheme or "http"
        self.unix_socket_path: str = parsed.path if self.scheme == "unix" else ""
        self.host = parsed.hostname or "127.0.0.1"
        self.port = 0 if self.scheme == "unix" else int(parsed.port or (443 if self.scheme == "https" else 80))
        self.token = token
        self.board_id = board_id
        self.mode = mode
        self.timeout = float(timeout)
        self._lat_lock = threading.Lock()
        self.latencies_ms: list[float] = []
        self.call_counts: dict[str, int] = {}
        self._session_tokens: dict[tuple[str, str, str], str] = {}

    def request(
        self,
        method: str,
        route: str,
        *,
        body: Mapping[str, Any] | None = None,
        params: Mapping[str, str] | None = None,
        token_override: str | None = None,
        timeout_override: float | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        tok = self.token if token_override is None else token_override
        req_timeout = self.timeout if timeout_override is None else float(timeout_override)
        headers: dict[str, str] = {}
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        if extra_headers:
            for hk, hv in extra_headers.items():
                if hk and hv:
                    headers[str(hk)] = str(hv)

        url_path = route
        payload_bytes: bytes | None = None
        if method.upper() == "GET":
            q = {"board_id": self.board_id, **(dict(params) if params else {})}
            url_path = f"{route}?{urllib.parse.urlencode(q)}"
        else:
            merged = {"board_id": self.board_id, **(dict(body) if body is not None else {})}
            if route in SIDECAR_MCP_ROUTES and body is not None:
                merged = dict(body)
            payload_bytes = json.dumps(merged).encode("utf-8")
            headers["Content-Type"] = "application/json"

        t0 = time.perf_counter_ns()
        if self.scheme == "unix":
            conn: HTTPConnection = _UnixHTTPConnection(self.unix_socket_path, timeout=req_timeout)
            try:
                conn.request(method.upper(), url_path, body=payload_bytes, headers=headers)
                resp = conn.getresponse()
                status = resp.status
                raw = resp.read().decode("utf-8", errors="replace")
            finally:
                dt_ms = (time.perf_counter_ns() - t0) / 1e6
                conn.close()
        elif self.scheme == "http":
            conn = HTTPConnection(self.host, self.port, timeout=req_timeout)
            try:
                conn.request(method.upper(), url_path, body=payload_bytes, headers=headers)
                resp = conn.getresponse()
                status = resp.status
                raw = resp.read().decode("utf-8", errors="replace")
            finally:
                dt_ms = (time.perf_counter_ns() - t0) / 1e6
                conn.close()
        else:
            req = urllib.request.Request(
                f"{self.base_url}{url_path}",
                data=payload_bytes,
                headers=headers,
                method=method.upper(),
            )
            try:
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    status = resp.status
                    raw = resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                status = exc.code
                raw = exc.read().decode("utf-8", errors="replace")
            dt_ms = (time.perf_counter_ns() - t0) / 1e6

        with self._lat_lock:
            self.latencies_ms.append(dt_ms)
            self.call_counts[route] = self.call_counts.get(route, 0) + 1

        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {"ok": False, "error": raw}
        if status >= 400 and isinstance(data, dict):
            data.setdefault("ok", False)
            data.setdefault("status", status)
            data.setdefault("http_status", status)
        return data

    def health(self) -> dict[str, Any]:
        return self.request("GET", "/sidecar/health")

    def register(
        self,
        agent_id: str,
        *,
        mode: str | None = None,
        worktree: str = "",
        owned_files: Sequence[str] = (),
        metadata: Mapping[str, Any] | None = None,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        resolved_mode = mode or self.mode
        tok = session_token
        if tok is None:
            with self._lat_lock:
                tok = self._session_tokens.get((resolved_mode, self.board_id, agent_id), "")
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "mode": resolved_mode,
            "worktree": worktree,
            "owned_files": list(owned_files),
            "metadata": dict(metadata) if metadata else {},
        }
        if tok:
            body["session_token"] = tok
        resp = self.request("POST", "/sidecar/session/register", body=body)
        issued = str((resp.get("worker") or {}).get("session_token") or "")
        if issued:
            with self._lat_lock:
                self._session_tokens[(resolved_mode, self.board_id, agent_id)] = issued
        return resp

    def unregister(
        self,
        agent_id: str,
        *,
        reason: str = "leave",
        mode: str | None = None,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        resolved_mode = mode or self.mode
        tok = session_token
        if tok is None:
            with self._lat_lock:
                tok = self._session_tokens.get((resolved_mode, self.board_id, agent_id), "")
        body: dict[str, Any] = {"agent_id": agent_id, "mode": resolved_mode, "reason": reason}
        if tok:
            body["session_token"] = tok
        return self.request("POST", "/sidecar/session/unregister", body=body)

    def workers(self, *, mode: str | None = None, active_only: bool = True) -> dict[str, Any]:
        params: dict[str, str] = {"active_only": "true" if active_only else "false"}
        if mode:
            params["mode"] = mode
        return self.request("GET", "/sidecar/session/workers", params=params)

    def read(self, agent_id: str, *, mode: str | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.request(
            "POST",
            "/sidecar/read",
            body={"agent_id": agent_id, "mode": mode or self.mode, **kwargs},
        )

    def write(
        self,
        agent_id: str,
        action: str,
        payload: Mapping[str, Any] | None = None,
        *,
        mode: str | None = None,
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            "/sidecar/write",
            body={
                "agent_id": agent_id,
                "mode": mode or self.mode,
                "action": action,
                "payload": dict(payload) if payload else {},
            },
        )

    def lease(
        self,
        agent_id: str,
        op: str,
        payload: Mapping[str, Any] | None = None,
        *,
        mode: str | None = None,
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            "/sidecar/lease",
            body={
                "agent_id": agent_id,
                "mode": mode or self.mode,
                "op": op,
                "payload": dict(payload) if payload else {},
            },
        )

    def check(self, agent_id: str, *, mode: str | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.request(
            "POST",
            "/sidecar/check",
            body={"agent_id": agent_id, "mode": mode or self.mode, **kwargs},
        )

    def hook(self, event: str, agent_id: str, *, mode: str | None = None, **kwargs: Any) -> dict[str, Any]:
        resolved_mode = mode or self.mode
        body: dict[str, Any] = {"event": event, "agent_id": agent_id, "mode": resolved_mode, **kwargs}
        if event in ("SessionStart", "Stop", "SessionEnd") and "session_token" not in body:
            with self._lat_lock:
                tok = self._session_tokens.get((resolved_mode, self.board_id, agent_id), "")
            if tok:
                body["session_token"] = tok
        resp = self.request("POST", "/sidecar/hook", body=body)
        if event == "SessionStart" and resp.get("ok"):
            issued = str((resp.get("worker") or {}).get("session_token") or "")
            if issued:
                with self._lat_lock:
                    self._session_tokens[(resolved_mode, self.board_id, agent_id)] = issued
        elif event in ("Stop", "SessionEnd") and resp.get("ok"):
            with self._lat_lock:
                self._session_tokens.pop((resolved_mode, self.board_id, agent_id), None)
        return resp

    def lifecycle_recruit(
        self,
        recruiter_id: str,
        subtask: str,
        *,
        inherit_context: bool = False,
        handoff_note: str = "",
        context_summary: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            "/lifecycle/recruit",
            body={
                "recruiter_id": recruiter_id,
                "subtask": subtask,
                "inherit_context": bool(inherit_context),
                "handoff_note": handoff_note,
                "context_summary": context_summary,
                "metadata": dict(metadata) if metadata else {},
            },
        )

    def lifecycle_wait(
        self,
        agent_id: str,
        *,
        target_agent_id: str | None = None,
        ttl_s: float | None = None,
        block: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"agent_id": agent_id, "block": bool(block)}
        if target_agent_id is not None:
            body["target_agent_id"] = target_agent_id
        if ttl_s is not None:
            body["ttl_s"] = ttl_s
        timeout_override = _blocking_wait_http_timeout(ttl_s, self.timeout) if block else None
        return self.request("POST", "/lifecycle/wait", body=body, timeout_override=timeout_override)

    def lifecycle_wake(self, waker_id: str, target_agent_id: str, *, reason: str = "") -> dict[str, Any]:
        return self.request(
            "POST",
            "/lifecycle/wake",
            body={"waker_id": waker_id, "target_agent_id": target_agent_id, "reason": reason},
        )

    def lifecycle_retire(
        self,
        agent_id: str,
        *,
        artifacts: Sequence[str] | None = None,
        crashed: bool = False,
        reason: str = "",
        session_token: str | None = None,
    ) -> dict[str, Any]:
        tok = session_token
        if tok is None:
            with self._lat_lock:
                tok = self._session_tokens.get((self.mode, self.board_id, agent_id), "")
                if not tok:
                    for (_m, _b, aid), cached in self._session_tokens.items():
                        if aid == agent_id and cached:
                            tok = cached
                            break
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "artifacts": list(artifacts) if artifacts is not None else [],
            "crashed": bool(crashed),
            "reason": reason,
        }
        if tok:
            body["session_token"] = tok
        return self.request(
            "POST",
            "/lifecycle/retire",
            body=body,
        )

    def lifecycle_status(self, *, agent_id: str | None = None) -> dict[str, Any]:
        params = {"agent_id": agent_id} if agent_id else None
        return self.request("GET", "/lifecycle/status", params=params)

    def mcp_call(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        req_id: int = 1,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        extra = {"X-Swarm-Session-Token": session_token} if session_token else None
        return self.request(
            "POST",
            "/mcp",
            body={
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": dict(arguments)},
            },
            extra_headers=extra,
        )

    def latency_stats(self) -> dict[str, Any]:
        with self._lat_lock:
            samples = list(self.latencies_ms)
            counts = dict(self.call_counts)
        return {
            "total_calls": len(samples),
            "p50_ms": _percentile(samples, 50.0),
            "p95_ms": _percentile(samples, 95.0),
            "max_ms": round(max(samples), 4) if samples else 0.0,
            "by_route": counts,
        }


class SwarmSidecarServer:
    """Unified context-managed HTTP + MCP sidecar server for Modes 1, 2, and 3.

    Defaults to the ``b0-minimal`` runtime profile (live 3-way RCU overlay +
    symbol-scoped witness cards, zero neural encoders, zero Gemini / external API calls).
    """

    def __init__(
        self,
        *,
        mode: str = "all",
        allowed_modes: Sequence[str] | None = None,
        board_id: str = "default",
        repo_path: Path | str | None = None,
        db_path: Path | str | None = None,
        rcu_store: RCUOverlayStore | None = None,
        rcu_dir: Path | str | None = None,
        profile: str = DEFAULT_SIDECAR_PROFILE,
        host: str = "127.0.0.1",
        port: int = 0,
        unix_socket: Path | str | None = None,
        pid_file: Path | str | None = None,
        port_file: Path | str | None = None,
        expected_workers: int = 32,
        admin_token: str | None = None,
        hook_token: str | None = None,
        auto_tokens: bool = True,
        enable_smat_lifecycle: bool = False,
        smat_lifecycle_config: SMATLifecycleConfig | None = None,
        on_commit: Callable[[str, Path], Any] | None = None,
    ) -> None:
        self.mode = mode
        self.allowed_modes = tuple(allowed_modes) if allowed_modes is not None else None
        self.board_id = str(board_id or "default").strip() or "default"
        self.repo_path = Path(repo_path).resolve() if repo_path else None
        self.db_path = Path(db_path).resolve() if db_path else None
        self.profile = str(profile or DEFAULT_SIDECAR_PROFILE).strip().lower()
        self.enable_smat_lifecycle = bool(enable_smat_lifecycle)
        self.smat_lifecycle_config = smat_lifecycle_config
        self.on_commit = on_commit
        if self.profile not in VALID_SIDECAR_PROFILES:
            raise ValueError(f"Unsupported sidecar profile {profile!r}; choose from {VALID_SIDECAR_PROFILES}")
        if rcu_store is not None:
            self.rcu_store: RCUOverlayStore | None = rcu_store
        elif rcu_dir is not None:
            self.rcu_store = RCUOverlayStore(Path(rcu_dir).resolve())
        elif self.repo_path is not None:
            self.rcu_store = RCUOverlayStore.for_worktree(self.repo_path)
        else:
            self.rcu_store = None
        self.host = host
        self.port = int(port)
        self.unix_socket = Path(unix_socket).resolve() if unix_socket else None
        self.pid_file = Path(pid_file).resolve() if pid_file else None
        self.port_file = Path(port_file).resolve() if port_file else None
        self.expected_workers = max(1, int(expected_workers))
        if auto_tokens:
            self.admin_token: str | None = admin_token if admin_token is not None else f"adm-{secrets.token_hex(16)}"
            self.hook_token: str | None = hook_token if hook_token is not None else f"wrk-{secrets.token_hex(16)}"
        else:
            self.admin_token = admin_token or None
            self.hook_token = hook_token or None
        self.inst_locks: list[InstrumentedLock] = []
        self.pool: CloudBoardPool | None = None
        self.service: SidecarService | None = None
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._pid_written = False
        self._pid_lock_fd: int | None = None
        self._port_written = False
        self._socket_created = False
        self._socket_inode: int | None = None
        self.base_url: str = ""
        self.bound_port: int = 0

    def _acquire_pid_file(self) -> None:
        if self.pid_file is None:
            return
        self.pid_file.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is not None:
            fd = os.open(str(self.pid_file), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    existing = os.pread(fd, 64, 0).decode("utf-8", errors="replace").strip()
                except OSError:
                    existing = ""
                os.close(fd)
                raise RuntimeError(
                    f"Sidecar daemon already running (pid={existing or 'unknown'}, pid_file={self.pid_file})"
                ) from None
            try:
                existing_raw = os.pread(fd, 64, 0).decode("utf-8", errors="replace").strip()
                existing_pid = int(existing_raw) if existing_raw.isdigit() else 0
            except (OSError, ValueError):
                existing_pid = 0
            if existing_pid and existing_pid != os.getpid() and _pid_is_alive(existing_pid):
                os.close(fd)
                raise RuntimeError(
                    f"Sidecar daemon already running with PID {existing_pid} (pid_file={self.pid_file})"
                )
            os.ftruncate(fd, 0)
            os.pwrite(fd, f"{os.getpid()}\n".encode("utf-8"), 0)
            self._pid_lock_fd = fd
            self._pid_written = True
            return
        if self.pid_file.is_file():
            try:
                existing_pid = int(self.pid_file.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                existing_pid = 0
            if existing_pid and existing_pid != os.getpid() and _pid_is_alive(existing_pid):
                raise RuntimeError(
                    f"Sidecar daemon already running with PID {existing_pid} (pid_file={self.pid_file})"
                )
        _atomic_write_text(self.pid_file, f"{os.getpid()}\n")
        self._pid_written = True

    def _prepare_unix_socket(self) -> None:
        if self.unix_socket is None:
            return
        self.unix_socket.parent.mkdir(parents=True, exist_ok=True)
        if self.unix_socket.exists() or self.unix_socket.is_symlink():
            st = os.lstat(self.unix_socket)
            if not stat.S_ISSOCK(st.st_mode):
                raise RuntimeError(f"Refusing to overwrite non-socket path for unix_socket: {self.unix_socket}")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.settimeout(0.25)
                probe.connect(str(self.unix_socket))
            except OSError:
                pass
            else:
                raise RuntimeError(f"Sidecar Unix socket already active: {self.unix_socket}")
            finally:
                probe.close()
            self.unix_socket.unlink()

    def _write_port_file(self) -> None:
        if self.port_file is None:
            return
        meta = {
            "pid": os.getpid(),
            "host": self.host,
            "port": self.bound_port,
            "url": self.base_url,
            "unix_socket": str(self.unix_socket) if self.unix_socket is not None else "",
            "mode": self.mode,
            "profile": self.profile,
            "board_id": self.board_id,
        }
        _atomic_write_text(self.port_file, json.dumps(meta, indent=2, sort_keys=True) + "\n")
        self._port_written = True

    def _cleanup_runtime_files(self) -> None:
        if self._port_written and self.port_file is not None:
            try:
                self.port_file.unlink(missing_ok=True)
            except OSError:
                pass
            self._port_written = False
        if self._socket_created and self.unix_socket is not None:
            try:
                if self.unix_socket.exists():
                    st = os.lstat(self.unix_socket)
                    if stat.S_ISSOCK(st.st_mode) and (
                        self._socket_inode is None or st.st_ino == self._socket_inode
                    ):
                        self.unix_socket.unlink()
            except OSError:
                pass
            self._socket_created = False
            self._socket_inode = None
        if self._pid_written and self.pid_file is not None:
            try:
                if self.pid_file.is_file():
                    raw = self.pid_file.read_text(encoding="utf-8").strip()
                    if raw == str(os.getpid()):
                        self.pid_file.unlink(missing_ok=True)
            except OSError:
                pass
            self._pid_written = False
        if self._pid_lock_fd is not None:
            try:
                os.close(self._pid_lock_fd)
            except OSError:
                pass
            self._pid_lock_fd = None

    def start(self) -> SwarmSidecarServer:
        if self._server is not None:
            return self
        self._closed = False
        self._acquire_pid_file()
        try:
            self._prepare_unix_socket()
            base_factory = _build_sidecar_slot_factory(
                profile=self.profile,
                repo_path=self.repo_path,
                db_path=self.db_path,
                rcu_store=self.rcu_store,
            )

            def _instrumented_factory(bid: str) -> Any:
                slot = base_factory(bid)
                if hasattr(slot, "lock"):
                    wrapped = InstrumentedLock(slot.lock)
                    slot.lock = wrapped
                    self.inst_locks.append(wrapped)
                return slot

            self.pool = CloudBoardPool(use_torch=False, decision_factory=_instrumented_factory)
            # Pre-materialize default board_id and pre-warm immutable caller reference surfaces
            # before opening the HTTP listener (/health), then reset lock samples so setup does
            # not count against steady-state stats.
            default_slot = self.pool.get(self.board_id)
            prewarm_refs = getattr(default_slot, "prewarm_file_references", None)
            if callable(prewarm_refs):
                prewarm_refs()
            for lk in self.inst_locks:
                lk.reset()

            self.service = SidecarService(
                self.pool,
                mode=self.mode,
                allowed_modes=self.allowed_modes,
                default_board_id=self.board_id,
                repo_path=self.repo_path,
                rcu_store=self.rcu_store,
                inst_locks=self.inst_locks,
                profile=self.profile,
                enable_smat_lifecycle=self.enable_smat_lifecycle,
                smat_lifecycle_config=self.smat_lifecycle_config,
                on_commit=self.on_commit,
            )
            # For b0-minimal with SMAT lifecycle disabled, every request is fast local
            # in-memory / cached-overlay work (~0.1 ms). Starting with 2 warm workers and
            # a 50 ms scale delay avoids CPython GIL convoying across 16-64 threads on
            # N=16/N=32 bursts (especially over AF_UNIX where concurrent requests arrive in
            # one epoll batch), while still honoring expected_workers as the upper-bound
            # worker_pool_size if slow/stalled clients ever saturate the warm workers.
            fast_local_only = self.profile == "b0-minimal" and not self.enable_smat_lifecycle
            self._server = create_cloud_board_server(
                self.pool,
                host=self.host,
                port=self.port,
                unix_socket=str(self.unix_socket) if self.unix_socket is not None else None,
                token=self.admin_token,
                hook_token=self.hook_token,
                sidecar_service=self.service,
                expected_workers=self.expected_workers,
                min_workers=2 if fast_local_only else None,
                worker_scale_delay_s=0.05 if fast_local_only else None,
            )
            if self.unix_socket is not None:
                self._socket_created = True
                try:
                    self._socket_inode = os.lstat(self.unix_socket).st_ino
                except OSError:
                    self._socket_inode = None
                self.bound_port = 0
                self.base_url = f"unix://{self.unix_socket}"
            else:
                self.bound_port = int(self._server.server_address[1])
                self.base_url = f"http://{self.host}:{self.bound_port}"
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
            self._write_port_file()
            return self
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        th = self._thread
        self._thread = None
        if th is not None and th.is_alive():
            th.join(timeout=3.0)
        if self.service is not None:
            try:
                self.service.close(timeout_s=10.0)
            except Exception:
                pass
        if self.pool is not None:
            try:
                self.pool.close_background_sync()
            except Exception:
                pass
        self._cleanup_runtime_files()

    def flush_post_tool_queue(self, timeout_s: float | None = 30.0) -> bool:
        if self.service is not None:
            return self.service.flush_post_tool_queue(timeout_s=timeout_s)
        return True

    def __enter__(self) -> SwarmSidecarServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def lock_wait_stats(self) -> dict[str, Any]:
        if self.service is not None:
            return self.service.lock_wait_stats()
        return {"acquisitions": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}

    def client(
        self,
        *,
        admin: bool = False,
        board_id: str | None = None,
        mode: str | None = None,
        timeout: float = 10.0,
    ) -> SidecarClient:
        if not self.base_url:
            raise RuntimeError("SwarmSidecarServer is not started")
        resolved_mode = mode or (self.mode if self.mode in VALID_MODES else "build")
        return SidecarClient(
            self.base_url,
            token=self.admin_token if admin else self.hook_token,
            board_id=board_id or self.board_id,
            mode=resolved_mode,
            timeout=timeout,
        )


# ---------------------------------------------------------------------------
# Zero-Ceremony Hook & MCP Config Generator
# ---------------------------------------------------------------------------


def build_sidecar_mcp_config(
    *,
    mode: str = "build",
    url: str = "",
    board_id: str = "default",
    repo: str = "",
) -> dict[str, Any]:
    """Emit ready-to-use `.mcp.json` and Claude Code hooks config for the unified sidecar."""
    raw_mode = str(mode or "").strip().lower()
    canonical_mode = "all" if raw_mode == "all" else normalize_sidecar_mode(raw_mode)
    if canonical_mode not in (*VALID_MODES, "all"):
        raise ValueError(f"Unsupported mode: {mode!r}")
    mcp_args = ["mcp-stdio", "--mode", canonical_mode, "--board-id", board_id]
    if url:
        mcp_args.extend(["--url", url])
    if repo:
        mcp_args.extend(["--repo", repo])

    hook_mode = canonical_mode if canonical_mode in VALID_MODES else "build"
    hook_base = f"swarm-sidecar hook --mode {hook_mode} --board-id {board_id}"
    if url:
        hook_base += f" --url {url}"

    return {
        "mcpServers": {
            "swarm-sidecar": {
                "command": "swarm-sidecar",
                "args": mcp_args,
            }
        },
        "hooks": {
            ev: [{"hooks": [{"type": "command", "command": f"{hook_base} --event {ev}"}]}]
            for ev in ("SessionStart", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")
        },
    }


# ---------------------------------------------------------------------------
# Unified CLI Entrypoint (`swarm-sidecar` / `swarm-coordinator sidecar`)
# ---------------------------------------------------------------------------


def build_sidecar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="swarm-sidecar",
        description="Unified thin sidecar & MCP server interface across Modes 1-3 (build | research | paprika).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run the unified HTTP + MCP sidecar server (defaults to b0-minimal).")
    p_serve.add_argument("--mode", choices=(*CLI_MODES, "all"), default="all")
    p_serve.add_argument(
        "--profile",
        choices=VALID_SIDECAR_PROFILES,
        default=DEFAULT_SIDECAR_PROFILE,
        help="Runtime profile (default: b0-minimal — zero neural encoders, zero Gemini API calls).",
    )
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8766)
    p_serve.add_argument("--unix-socket", type=Path, default=None, help="Optional Unix domain socket path instead of TCP.")
    p_serve.add_argument("--pid-file", type=Path, default=None, help="Optional PID file path managed on startup/shutdown.")
    p_serve.add_argument("--port-file", type=Path, default=None, help="Optional JSON endpoint/port discovery file path.")
    p_serve.add_argument("--board-id", default="default")
    p_serve.add_argument("--repo", type=Path, default=None)
    p_serve.add_argument("--db", type=Path, default=None)
    p_serve.add_argument("--rcu-dir", type=Path, default=None, help="Optional isolated RCU overlay storage directory.")
    p_serve.add_argument("--expected-workers", type=int, default=32, help="Expected concurrent worker count for HTTP thread pool sizing.")
    p_serve.add_argument("--token", default=os.environ.get("SWARM_SIDECAR_TOKEN"))
    p_serve.add_argument("--hook-token", default=os.environ.get("SWARM_SIDECAR_HOOK_TOKEN"))
    p_serve.add_argument(
        "--enable-smat-lifecycle",
        action="store_true",
        default=False,
        help="Opt-in SMAT peer-lifecycle endpoints (/lifecycle/recruit|wait|wake|retire|status); disabled by default.",
    )

    p_stdio = sub.add_parser("mcp-stdio", help="Run the unified MCP JSON-RPC 2.0 server over stdio.")
    p_stdio.add_argument("--mode", choices=(*CLI_MODES, "all"), default="all")
    p_stdio.add_argument("--profile", choices=VALID_SIDECAR_PROFILES, default=DEFAULT_SIDECAR_PROFILE)
    p_stdio.add_argument("--board-id", default="default")
    p_stdio.add_argument("--repo", type=Path, default=None)
    p_stdio.add_argument("--rcu-dir", type=Path, default=None)
    p_stdio.add_argument("--url", default=os.environ.get("SWARM_SIDECAR_URL"))
    p_stdio.add_argument(
        "--token",
        default=os.environ.get("SWARM_SIDECAR_HOOK_TOKEN") or os.environ.get("SWARM_SIDECAR_TOKEN"),
    )
    p_stdio.add_argument(
        "--enable-smat-lifecycle",
        action="store_true",
        default=False,
        help="Opt-in SMAT peer-lifecycle MCP tools; disabled by default.",
    )

    p_init = sub.add_parser("init", help="Print ready-to-use .mcp.json and Claude Code hooks config.")
    p_init.add_argument("--mode", choices=(*CLI_MODES, "all"), default="build")
    p_init.add_argument("--board-id", default="default")
    p_init.add_argument("--url", default=os.environ.get("SWARM_SIDECAR_URL", ""))
    p_init.add_argument("--repo", default="")

    p_hook = sub.add_parser("hook", help="Zero-ceremony Claude Code / Codex hook adapter.")
    p_hook.add_argument("--mode", choices=CLI_MODES, required=True)
    p_hook.add_argument(
        "--event",
        choices=("SessionStart", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd"),
        required=True,
    )
    p_hook.add_argument("--agent", "--agent-id", dest="agent", default=None)
    p_hook.add_argument("--board-id", default=os.environ.get("SWARM_BOARD_ID", "default"))
    p_hook.add_argument("--url", default=os.environ.get("SWARM_SIDECAR_URL"))
    p_hook.add_argument("--token", default=os.environ.get("SWARM_SIDECAR_HOOK_TOKEN") or os.environ.get("SWARM_SIDECAR_TOKEN", ""))
    p_hook.add_argument("--session-token", default=os.environ.get("SWARM_SIDECAR_SESSION_TOKEN", ""))

    for cmd_name, help_text in (
        ("read", "Read a mode-appropriate briefing, snapshot, or RCU/singleflight file."),
        ("write", "Write a mode-appropriate claim, contract, asset/entity/event, or atomic sync."),
        ("lease", "Acquire, renew, release, or query a mode-appropriate lease."),
        ("check", "Run mode-appropriate pre-flight contract or invariant checks."),
    ):
        p_op = sub.add_parser(cmd_name, help=help_text)
        p_op.add_argument("--mode", choices=CLI_MODES, required=True)
        p_op.add_argument(
            "--agent",
            "--agent-id",
            dest="agent",
            default=os.environ.get("SWARM_AGENT_ID") or os.environ.get("CLAUDE_SESSION_ID") or "worker",
        )
        p_op.add_argument("--board-id", default=os.environ.get("SWARM_BOARD_ID", "default"))
        p_op.add_argument("--url", default=os.environ.get("SWARM_SIDECAR_URL"))
        p_op.add_argument("--token", default=os.environ.get("SWARM_SIDECAR_HOOK_TOKEN") or os.environ.get("SWARM_SIDECAR_TOKEN", ""))
        p_op.add_argument("--payload", default="{}", help="JSON object payload for the operation.")
        if cmd_name == "write":
            p_op.add_argument("--action", required=True)
        elif cmd_name == "lease":
            p_op.add_argument("--op", choices=("acquire", "renew", "release", "query"), default="acquire")

    return parser


def _cli_session_token_path(url: str, board_id: str, mode: str, agent_id: str) -> Path:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    base = cache_home / "swarm-sidecar-tokens"
    if base.is_symlink():
        raise PermissionError(f"refusing symlinked token cache dir: {base}")
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(base)
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise PermissionError(f"token cache dir not owned by current user: {base}")
    if (st.st_mode & 0o077) != 0:
        os.chmod(base, 0o700)
    digest = hashlib.sha256(f"{url.rstrip('/')}|{board_id}|{mode}|{agent_id}".encode("utf-8")).hexdigest()[:24]
    return base / f"{digest}.tok"


def sidecar_cli_main(argv: Sequence[str] | None = None) -> int:
    parser = build_sidecar_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "init":
        cfg = build_sidecar_mcp_config(
            mode=args.mode,
            url=args.url,
            board_id=args.board_id,
            repo=args.repo,
        )
        print(json.dumps(cfg, indent=2))
        return 0

    if args.command == "serve":
        if not args.unix_socket and args.host not in LOOPBACK_HOSTS and not (args.token and args.token.strip()):
            parser.error("Non-loopback bind requires --token / SWARM_SIDECAR_TOKEN")
        if args.hook_token and not (args.token and args.token.strip()):
            parser.error("--hook-token requires --token / SWARM_SIDECAR_TOKEN")
        effective_repo = args.repo or os.getcwd()
        stop_requested = False
        prev_handlers: dict[int, Any] = {}

        def _handle_shutdown_signal(_signum: int, _frame: Any) -> None:
            nonlocal stop_requested
            stop_requested = True

        if threading.current_thread() is threading.main_thread():
            for sig_name in ("SIGTERM", "SIGINT"):
                sig = getattr(signal, sig_name, None)
                if sig is not None:
                    try:
                        prev_handlers[int(sig)] = signal.getsignal(sig)
                        signal.signal(sig, _handle_shutdown_signal)
                    except (OSError, ValueError):
                        pass
        try:
            with SwarmSidecarServer(
                mode=args.mode,
                profile=args.profile,
                board_id=args.board_id,
                repo_path=effective_repo,
                db_path=args.db,
                rcu_dir=args.rcu_dir,
                host=args.host,
                port=args.port,
                unix_socket=args.unix_socket,
                pid_file=args.pid_file,
                port_file=args.port_file,
                expected_workers=args.expected_workers,
                admin_token=args.token,
                hook_token=args.hook_token,
                auto_tokens=False,
                enable_smat_lifecycle=bool(args.enable_smat_lifecycle),
            ) as srv:
                health_snap = srv.service.health() if srv.service is not None else {}
                print(
                    json.dumps({
                        "ok": True,
                        "pid": os.getpid(),
                        "url": srv.base_url,
                        "port": srv.bound_port,
                        "unix_socket": str(srv.unix_socket) if srv.unix_socket is not None else "",
                        "profile": srv.profile,
                        "mode": srv.mode,
                        "board_id": srv.board_id,
                        "rcu_gen": int(health_snap.get("rcu_gen", 0)),
                        "neural_encoder_enabled": bool(health_snap.get("neural_encoder_enabled", False)),
                        "gemini_enabled": bool(health_snap.get("gemini_enabled", False)),
                        "mcp_endpoint": f"{srv.base_url}/mcp",
                    }),
                    flush=True,
                )
                try:
                    while not stop_requested:
                        time.sleep(0.05)
                except KeyboardInterrupt:
                    pass
                return 0
        finally:
            for sig_num, prev in prev_handlers.items():
                try:
                    signal.signal(sig_num, prev)
                except (OSError, ValueError):
                    pass

    if args.command == "mcp-stdio":
        if args.url:
            serve_sidecar_stdio(
                remote_url=args.url,
                token=args.token,
                default_board_id=args.board_id,
                default_mode=args.mode,
            )
            return 0
        rcu_store = (
            RCUOverlayStore(Path(args.rcu_dir).resolve())
            if args.rcu_dir
            else (RCUOverlayStore.for_worktree(args.repo) if args.repo else None)
        )
        factory = _build_sidecar_slot_factory(
            profile=args.profile,
            repo_path=Path(args.repo).resolve() if args.repo else None,
            db_path=None,
            rcu_store=rcu_store,
        )
        pool = CloudBoardPool(use_torch=False, decision_factory=factory)
        pool.get(args.board_id)
        service = SidecarService(
            pool,
            mode=args.mode,
            default_board_id=args.board_id,
            repo_path=args.repo,
            rcu_store=rcu_store,
            profile=args.profile,
            enable_smat_lifecycle=bool(args.enable_smat_lifecycle),
        )
        serve_sidecar_stdio(service)
        return 0

    if not args.url:
        parser.error("--url or SWARM_SIDECAR_URL is required")
    client = SidecarClient(args.url, token=args.token, board_id=args.board_id, mode=args.mode)

    if args.command == "hook":
        raw_stdin = ""
        if not sys.stdin.isatty():
            raw_stdin = sys.stdin.read().strip()
        hook_data = json.loads(raw_stdin) if raw_stdin else {}
        if not isinstance(hook_data, dict):
            hook_data = {}
        hook_data.setdefault("cwd", os.getcwd())
        effective_agent = (
            str(args.agent or "").strip()
            or str(os.environ.get("SWARM_AGENT_ID") or "").strip()
            or str(os.environ.get("CLAUDE_SESSION_ID") or "").strip()
            or str(hook_data.get("session_id") or "").strip()
            or "worker"
        )
        tok_path = _cli_session_token_path(args.url, args.board_id, args.mode, effective_agent)
        if args.event in ("Stop", "SessionEnd") and not hook_data.get("session_token"):
            sess_tok = ""
            if tok_path.is_file() and not tok_path.is_symlink():
                try:
                    st = os.lstat(tok_path)
                    if not hasattr(os, "getuid") or st.st_uid == os.getuid():
                        sess_tok = tok_path.read_text(encoding="utf-8").strip()
                except OSError:
                    sess_tok = ""
            if not sess_tok:
                sess_tok = str(args.session_token or os.environ.get("SWARM_SIDECAR_SESSION_TOKEN") or "").strip()
            if sess_tok:
                hook_data["session_token"] = sess_tok
        elif not hook_data.get("session_token"):
            env_session_tok = str(os.environ.get("SWARM_SIDECAR_SESSION_TOKEN") or "").strip()
            if env_session_tok:
                hook_data["session_token"] = env_session_tok
        res = client.hook(args.event, effective_agent, mode=args.mode, **hook_data)
        if args.event in ("SessionStart", "PreToolUse") and res.get("ok"):
            issued = str((res.get("worker") or {}).get("session_token") or "").strip()
            if issued:
                try:
                    if tok_path.is_symlink():
                        tok_path.unlink()
                    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
                    fd = os.open(str(tok_path), flags, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(issued)
                except OSError:
                    pass
        elif args.event in ("Stop", "SessionEnd") and res.get("ok"):
            try:
                tok_path.unlink(missing_ok=True)
            except OSError:
                pass
        print(json.dumps(res))
        return 0 if res.get("ok", True) else 1

    payload = json.loads(args.payload) if args.payload else {}
    if not isinstance(payload, dict):
        parser.error("--payload must decode to a JSON object")

    if args.command == "read":
        res = client.read(args.agent, mode=args.mode, **payload)
    elif args.command == "write":
        res = client.write(args.agent, args.action, payload, mode=args.mode)
    elif args.command == "lease":
        res = client.lease(args.agent, args.op, payload, mode=args.mode)
    elif args.command == "check":
        res = client.check(args.agent, mode=args.mode, **payload)
    else:  # pragma: no cover
        parser.error(f"unknown command: {args.command}")

    print(json.dumps(res, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(sidecar_cli_main())
