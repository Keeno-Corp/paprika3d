"""Periodic checkpoint integration (Merge Train) for long-running BYOA swarms.

Prevents big-bang end-of-task divergence on multi-hour runs:
1. Workers stay on isolated branches and enqueue small, verified checkpoint commits
   onto a serialized SQLite WAL `merge_queue`.
2. `CheckpointMergeTrain` integrates each commit onto a dedicated hidden `integration`
   worktree via the proven 3-stage pipeline:
   - Stage 1: `git merge --no-ff --no-commit -X diff3` + zero-LLM AST pre-merge
   - Stage 2: zero-LLM `verify_merged_tree` (`py_compile` + targeted `pytest`)
   - Stage 3: optional pluggable single-pass resolver on *just* the small checkpoint delta
   If integration fails, the worktree aborts cleanly so `integration` always stays green,
   and a concise rejection claim is posted to the board.
3. `sync_worker_worktree` safely brings a worker's branch up to the latest green
   `integration_head` ONLY at clean boundaries (refuses dirty worktrees so in-flight
   edits and prompt caches are never disturbed).
"""

from __future__ import annotations

from dataclasses import asdict
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable, Mapping

from swarm_coordinator.board import DeterministicBoard, _path_matches_pattern
from swarm_coordinator.git_snoop import (
    is_ancestor,
    list_head_commit_paths,
    resolve_repo_context,
    snoop_git_state,
)
from swarm_coordinator.merge_resolver import (
    build_merge_resolution_brief,
    discover_relevant_tests,
    find_conflict_hunks,
    list_conflict_marker_paths,
    try_ast_disjoint_merge,
    verify_merged_tree,
)
from swarm_coordinator.symbols import extract_file_surface

ResolverCallback = Callable[..., Any]
RejectionRepairCallback = Callable[[dict[str, Any]], Any]

_TS_SIGNATURE_ERROR_RE = re.compile(
    r"\b(TS2554|TS2555|TS2345|TS2339|TS2305|TS2551|TS2741|TS2322|TS2769|TS2353|TS2614|TS2304|TS2307)\b"
)
_TS_ERROR_PATH_RE = re.compile(
    r"^\s*([^\s:(][^:(\n]*?\.(?:tsx?|jsx?|mjs|cjs))(?:\(\d+,\d+\)|:\d+:\d+)\s*[-:]?\s*error\s+(TS\d+)",
    re.MULTILINE,
)
_PY_SIGNATURE_ERROR_RE = re.compile(
    r"\b(TypeError|ImportError|AttributeError|NameError)\b"
)
_PY_ERROR_PATH_RE = re.compile(r'File "([^"]+\.py)", line \d+')
_OPERATOR_BLOCK_STRATEGIES = frozenset({"operator_blocked", "tombstone_blocked", "sealed_path_blocked"})


def classify_rejection_error(error: str, *, worktree: Path | None = None) -> dict[str, Any]:
    """Classify a merge-train verification failure and extract signature error codes & failing paths."""
    text = str(error or "")
    codes: set[str] = set(_TS_SIGNATURE_ERROR_RE.findall(text))
    for py_err in _PY_SIGNATURE_ERROR_RE.findall(text):
        codes.add(py_err)

    raw_paths: list[str] = []
    for match in _TS_ERROR_PATH_RE.finditer(text):
        raw_paths.append(match.group(1).strip())
        codes.add(match.group(2).strip())
    for match in _PY_ERROR_PATH_RE.finditer(text):
        raw_paths.append(match.group(1).strip())

    wt_resolved = worktree.resolve() if worktree is not None else None
    failing_paths: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        norm = raw.replace("\\", "/").lstrip("./")
        if wt_resolved is not None and os.path.isabs(raw):
            try:
                norm = Path(raw).resolve().relative_to(wt_resolved).as_posix()
            except ValueError:
                continue
        if norm and norm not in seen:
            seen.add(norm)
            failing_paths.append(norm)

    return {
        "is_signature_error": bool(codes),
        "error_codes": sorted(codes),
        "failing_paths": failing_paths,
    }


def _abort_merge_preserve_untracked(wt: Path, orig_head: str) -> None:
    """Abort an in-progress merge and restore tracked files without deleting untracked worker files."""
    _git(wt, "merge", "--abort")
    if orig_head:
        _git(wt, "reset", "--hard", orig_head)


def _rebase_worktree_onto_target(wt: Path, target_sha: str) -> tuple[bool, str]:
    """Sync a clean worker worktree with ``target_sha`` via a fast-forward-preserving merge (with AST fallback)."""
    if _git(wt, "status", "--porcelain", "-uno").stdout.strip():
        return False, "dirty_worktree"
    cur_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
    if cur_head == target_sha or is_ancestor(wt, target_sha, cur_head):
        return True, "already_based"

    mg = _git(wt, "-c", "merge.conflictStyle=diff3", "merge", "--no-commit", "--no-ff", target_sha)
    conflicting = [
        p.strip()
        for p in _git(wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
        if p.strip()
    ]
    strategy = "merged"
    if conflicting:
        ast_res = try_ast_disjoint_merge(wt, conflicting)
        if ast_res.get("all_resolved") and not list_conflict_marker_paths(wt):
            strategy = "ast_merged"
        else:
            _abort_merge_preserve_untracked(wt, cur_head)
            return False, "rebase_conflict"
    elif mg.returncode != 0 or list_conflict_marker_paths(wt):
        _abort_merge_preserve_untracked(wt, cur_head)
        return False, "rebase_conflict"

    _stage_worktree(wt)
    c_proc = _git_commit_no_edit(wt, f"swarm-rebase: sync integration@{target_sha[:8]}")
    if c_proc.returncode != 0:
        _abort_merge_preserve_untracked(wt, cur_head)
        return False, "rebase_commit_failed"
    return True, strategy


def _run_custom_test_cmd(
    wt: Path,
    test_cmd: str,
    *,
    python_bin: str = sys.executable,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Run a user-supplied verification command (`bun test`, `cargo test`, `go test ./...`, `pytest ...`)."""
    env = dict(os.environ)
    for leaked_var in ("VISUAL", "EDITOR", "GIT_EDITOR", "PAGER"):
        env.pop(leaked_var, None)
    py_dir = str(Path(python_bin).parent)
    env["PATH"] = f"{py_dir}{os.pathsep}{env.get('PATH', '')}"
    try:
        res = subprocess.run(
            test_cmd,
            shell=True,
            cwd=str(wt),
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
        out = ((res.stdout or "") + ("\n" + res.stderr if res.stderr else "")).strip()
        return {
            "passed": res.returncode == 0,
            "stage": "custom_test_cmd",
            "cmd": test_cmd,
            "returncode": res.returncode,
            "output": out[-2500:],
        }
    except subprocess.TimeoutExpired:
        return {
            "passed": False,
            "stage": "custom_test_cmd",
            "cmd": test_cmd,
            "returncode": 124,
            "output": f"test_cmd timed out after {int(timeout)}s",
        }


def _invoke_resolver_callback(
    resolver_fn: ResolverCallback,
    wt: Path,
    brief: str,
    merge_state: dict[str, Any],
    verification_failure: str | None,
    verify_fn: Callable[[], dict[str, Any]],
) -> Any:
    """Support both 4-arg callbacks and 5-arg callbacks accepting `verify_fn`."""
    try:
        sig = inspect.signature(resolver_fn)
        params = list(sig.parameters.values())
        accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        if accepts_varargs or len(params) >= 5:
            return resolver_fn(wt, brief, merge_state, verification_failure, verify_fn)
    except (TypeError, ValueError):
        pass
    return resolver_fn(wt, brief, merge_state, verification_failure)


def _git(repo_dir: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=check,
    )


def _git_commit_no_edit(wt: Path, message: str) -> subprocess.CompletedProcess[str]:
    """Commit staged changes in `wt`, supplying a fallback author only if repo git config lacks one."""
    name_ok = _git(wt, "config", "user.name").returncode == 0
    email_ok = _git(wt, "config", "user.email").returncode == 0
    prefix: list[str] = []
    if not name_ok:
        prefix.extend(["-c", "user.name=Swarm Merge Train"])
    if not email_ok:
        prefix.extend(["-c", "user.email=swarm-train@local"])
    return _git(wt, *prefix, "commit", "-m", message)


def _abort_and_clean(wt: Path) -> None:
    if _git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        _git(wt, "merge", "--abort")
    if _git(wt, "rev-parse", "-q", "--verify", "REVERT_HEAD").returncode == 0:
        _git(wt, "revert", "--abort")
    _git(wt, "reset", "--hard", "HEAD")
    _git(wt, "clean", "-fd")


def _compute_patch_id(wt: Path, commit_sha: str, base_ref: str | None = None) -> str:
    """Compute a stable Git patch-id for a commit (works across merge commits and worker re-submissions)."""
    if base_ref:
        diff_proc = _git(wt, "diff", f"{base_ref}..{commit_sha}")
    else:
        parents = _git(wt, "rev-list", "--parents", "-n", "1", commit_sha).stdout.strip().split()
        if len(parents) >= 2:
            diff_proc = _git(wt, "diff", f"{parents[1]}..{commit_sha}")
        else:
            diff_proc = _git(wt, "show", "--format=", commit_sha)
    if diff_proc.returncode != 0 or not diff_proc.stdout.strip():
        return ""
    pid = subprocess.run(
        ["git", "patch-id", "--stable"],
        cwd=str(wt),
        input=diff_proc.stdout,
        capture_output=True,
        text=True,
        check=False,
    )
    if pid.returncode != 0 or not pid.stdout.strip():
        return ""
    return pid.stdout.strip().split()[0]


def _git_revert_no_edit(wt: Path, commit_sha: str) -> subprocess.CompletedProcess[str]:
    """Forward-revert `commit_sha` (`-m 1` for merge commits) without prompting."""
    parents = _git(wt, "rev-list", "--parents", "-n", "1", commit_sha).stdout.strip().split()
    name_ok = _git(wt, "config", "user.name").returncode == 0
    email_ok = _git(wt, "config", "user.email").returncode == 0
    prefix: list[str] = []
    if not name_ok:
        prefix.extend(["-c", "user.name=Swarm Merge Train"])
    if not email_ok:
        prefix.extend(["-c", "user.email=swarm-train@local"])
    args = [*prefix, "revert", "--no-edit"]
    if len(parents) >= 3:
        args.extend(["-m", "1"])
    args.append(commit_sha)
    return _git(wt, *args)


def _check_contract_pins(
    wt: Path,
    delta_paths: list[str],
    contract_pins: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify merge-time `pin_contract` AST signature/contract hashes on touched files."""
    if not contract_pins or not delta_paths:
        return {"passed": True, "stage": "pin_contract", "output": ""}
    violations: list[str] = []
    for rule in contract_pins:
        pat = str(rule.get("pattern") or "")
        sym = str(rule.get("symbol") or "").strip()
        want_sig = str(rule.get("pinned_sig_hash") or "").strip()
        want_con = str(rule.get("pinned_contract_hash") or "").strip()
        if not pat:
            continue
        for rel in delta_paths:
            if not _path_matches_pattern(rel, pat):
                continue
            fp = wt / rel
            if not fp.is_file():
                violations.append(f"Pinned contract file deleted: {rel}")
                continue
            surf = extract_file_surface(rel, fp.read_text(encoding="utf-8", errors="replace"))
            if sym:
                s_obj = surf.symbol_map().get(sym)
                if s_obj is None:
                    violations.append(f"Pinned symbol removed: {rel}::{sym}")
                    continue
                if want_sig and s_obj.sig_hash != want_sig:
                    violations.append(
                        f"Pinned signature drifted on {rel}::{sym} (expected {want_sig}, got {s_obj.sig_hash}: {s_obj.signature})"
                    )
                if want_con and s_obj.contract_hash != want_con:
                    violations.append(
                        f"Pinned contract drifted on {rel}::{sym} (expected {want_con}, got {s_obj.contract_hash})"
                    )
            else:
                if want_sig and surf.api_hash != want_sig:
                    violations.append(f"Pinned file API hash drifted on {rel} (expected {want_sig}, got {surf.api_hash})")
    if violations:
        return {
            "passed": False,
            "stage": "pin_contract",
            "cmd": "pin_contract",
            "returncode": 1,
            "output": "Contract pin violation:\n" + "\n".join(f"- {v}" for v in violations),
        }
    return {"passed": True, "stage": "pin_contract", "output": ""}


def _stage_worktree(wt: Path) -> None:
    _git(
        wt,
        "add",
        "-A",
        "--",
        ".",
        ":!*__pycache__*",
        ":!*.pyc",
        ":!*.pytest_cache*",
        ":!paprika3d",
        ":!paprika-loop",
        ":!paprika-swarm",
        ":!node_modules",
        ":!.mcp.json",
        ":!.claude/settings.local.json",
        ":!.claude/swarm-sidecar.mcp.json",
    )


class CheckpointMergeTrain:
    """Serialized checkpoint integrator backed by a hidden integration worktree + SQLite WAL board."""

    def __init__(
        self,
        repo_root: Path | str,
        *,
        db_path: Path | str | None = None,
        board: DeterministicBoard | None = None,
        integration_branch: str = "swarm/integration",
        integration_worktree: Path | str | None = None,
        remote: str | None = None,
        trace_path: Path | str | None = None,
        enable_trace: bool = True,
    ) -> None:
        ctx = resolve_repo_context(repo_root)
        if ctx is None:
            raise ValueError(f"Not a git repository: {repo_root}")
        self.repo_root = ctx.toplevel
        self.git_common_dir = ctx.common_dir
        self.db_path = Path(db_path) if db_path is not None else ctx.default_db_path
        self._owns_board = board is None
        self.board = board if board is not None else DeterministicBoard(db_path=self.db_path)
        self.restricted_paths: tuple[str, ...] | None = None
        self.integration_branch = integration_branch
        self.remote = remote.strip() if remote and remote.strip() else None
        self.integration_worktree = (
            Path(integration_worktree).resolve()
            if integration_worktree is not None
            else (self.git_common_dir / "swarm-coordinator" / "integration-wt").resolve()
        )
        if trace_path is not None:
            self.trace_path: Path | None = Path(trace_path).resolve()
        elif enable_trace and self.db_path is not None and str(self.db_path) != ":memory:":
            self.trace_path = (self.db_path.parent / "session_traces.jsonl").resolve()
        else:
            self.trace_path = None
        self._trace_lock = threading.Lock()
        self._worktree_lock = threading.Lock()

    def _emit_train_trace(self, record: dict[str, Any]) -> None:
        """Append durable server-side V1 training trace row (merge outcome, diff summary, resolver, test pass/fail)."""
        if self.trace_path is None:
            return
        payload = {"source": "merge_train", "timestamp": time.time(), **record}
        try:
            with self._trace_lock:
                self.trace_path.parent.mkdir(parents=True, exist_ok=True)
                with self.trace_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(payload, sort_keys=True) + "\n")
        except Exception:
            return

    def close(self) -> None:
        if self._owns_board:
            self.board.close()

    def ensure_worktree(self, *, base_ref: str = "HEAD") -> Path:
        """Ensure the integration branch and isolated integration worktree exist and are registered on the board."""
        self.integration_worktree.parent.mkdir(parents=True, exist_ok=True)
        branch_exists = _git(self.repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{self.integration_branch}").returncode == 0

        if not self.integration_worktree.exists():
            if branch_exists:
                res = _git(self.repo_root, "worktree", "add", str(self.integration_worktree), self.integration_branch)
            else:
                res = _git(
                    self.repo_root,
                    "worktree",
                    "add",
                    "-b",
                    self.integration_branch,
                    str(self.integration_worktree),
                    base_ref,
                )
            if res.returncode != 0:
                raise RuntimeError(f"Failed to create integration worktree: {res.stderr.strip()}")
        else:
            cur_br = _git(self.integration_worktree, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            if cur_br != self.integration_branch:
                if branch_exists:
                    _git(self.integration_worktree, "checkout", self.integration_branch, check=True)
                else:
                    _git(self.integration_worktree, "checkout", "-b", self.integration_branch, base_ref, check=True)

        head_sha = _git(self.integration_worktree, "rev-parse", "HEAD").stdout.strip()
        if self.remote:
            _git(self.integration_worktree, "push", self.remote, f"HEAD:refs/heads/{self.integration_branch}")
        self.board.set_integration_meta(self.integration_branch, head_sha)
        return self.integration_worktree

    def ensure_lane_worktree(self, lane: str) -> tuple[Path, str]:
        """Ensure an isolated worktree and branch `swarm/lane-<name>` exist for non-root lanes."""
        clean_lane = str(lane or "root").strip()
        if clean_lane in ("", "root", "barrier"):
            return self.ensure_worktree(), self.integration_branch

        root_wt = self.ensure_worktree()
        root_head = _git(root_wt, "rev-parse", "HEAD").stdout.strip()
        lane_branch = f"swarm/lane-{clean_lane}"
        lane_wt = (self.git_common_dir / "swarm-coordinator" / f"lane-{clean_lane}-wt").resolve()
        lane_wt.parent.mkdir(parents=True, exist_ok=True)
        branch_exists = (
            _git(self.repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{lane_branch}").returncode == 0
        )

        if not lane_wt.exists():
            if branch_exists:
                res = _git(self.repo_root, "worktree", "add", str(lane_wt), lane_branch)
            else:
                res = _git(
                    self.repo_root,
                    "worktree",
                    "add",
                    "-b",
                    lane_branch,
                    str(lane_wt),
                    root_head,
                )
            if res.returncode != 0:
                raise RuntimeError(f"Failed to create lane worktree {lane_branch}: {res.stderr.strip()}")
        else:
            cur_br = _git(lane_wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            if cur_br != lane_branch:
                if branch_exists:
                    _git(lane_wt, "checkout", lane_branch, check=True)
                else:
                    _git(lane_wt, "checkout", "-b", lane_branch, root_head, check=True)

        lane_head = _git(lane_wt, "rev-parse", "HEAD").stdout.strip()
        if lane_head and clean_lane not in self.board.get_lane_heads():
            self.board.set_lane_head(clean_lane, lane_head)
        return lane_wt, lane_branch

    def enqueue(
        self,
        agent_id: str,
        worktree: Path | str,
        *,
        require_clean: bool = True,
        push: bool = False,
        lane: str | None = None,
    ) -> dict[str, Any]:
        """Enqueue the current HEAD commit of `worktree` as a verified checkpoint on the merge train."""
        wt = Path(worktree).resolve()
        snap = snoop_git_state(wt)
        if snap is None or not snap.head_sha:
            return {"queued": False, "error": "not_a_git_worktree"}
        if snap.branch == self.integration_branch or snap.branch.startswith("swarm/lane-"):
            return {"queued": False, "error": "cannot_enqueue_integration_branch"}
        if require_clean:
            dirty = _git(wt, "status", "--porcelain", "-uno").stdout.strip()
            if dirty:
                return {"queued": False, "error": "dirty_worktree", "dirty": dirty[:400]}
        commit_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
        if not commit_sha:
            return {"queued": False, "error": "no_head_commit"}
        # A HEAD already contained in the integration branch with no queue row is the worker's unmodified fork base
        # (e.g. a denied edit left only seed code); never let it land as `already_merged`.
        if self.board.find_checkpoint(snap.branch, commit_sha) is None and is_ancestor(wt, commit_sha, self.integration_branch):
            return {"queued": False, "error": "no_new_commit", "branch": snap.branch, "commit_sha": commit_sha}
        if push and self.remote:
            p_res = _git(wt, "push", self.remote, f"HEAD:refs/heads/{snap.branch}")
            if p_res.returncode != 0:
                return {"queued": False, "error": f"git push failed: {(p_res.stderr or p_res.stdout).strip()[:300]}"}
        paths = list_head_commit_paths(wt)
        res, _ = self.board.enqueue_checkpoint(agent_id, snap.branch, commit_sha, paths=paths, lane=lane)
        return res

    def enqueue_remote_ref(
        self,
        agent_id: str,
        branch: str,
        commit_sha: str,
        *,
        paths: list[str] | tuple[str, ...] = (),
        lane: str | None = None,
    ) -> dict[str, Any]:
        """Enqueue a checkpoint already pushed to `self.remote` by a remote cloud VM worker."""
        if branch == self.integration_branch or branch.startswith("swarm/lane-"):
            return {"queued": False, "error": "cannot_enqueue_integration_branch"}
        res, _ = self.board.enqueue_checkpoint(agent_id, branch, commit_sha, paths=paths, lane=lane)
        return res

    def _read_changed_contents(self, wt: Path, paths: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for rel in paths[:24]:
            fp = wt / rel
            if fp.is_file() and fp.stat().st_size <= 256_000:
                try:
                    out[rel] = fp.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    continue
        return out

    def _verify_tree(
        self,
        wt: Path,
        delta_paths: list[str],
        *,
        python_bin: str = sys.executable,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        relevant_tests: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run normal tests, sticky tombstone invariants, and merge-time `pin_contract` AST checks."""
        if run_tests:
            if test_cmd:
                res = _run_custom_test_cmd(wt, test_cmd, python_bin=python_bin, timeout=test_timeout)
                if not res.get("passed"):
                    return res
            else:
                rel_tests = (
                    list(relevant_tests)
                    if relevant_tests is not None
                    else discover_relevant_tests(wt, delta_paths, db_path=self.db_path)
                )
                has_py = any(p.endswith(".py") for p in delta_paths) or bool(rel_tests)
                if has_py:
                    res = verify_merged_tree(wt, delta_paths, python_bin, test_files=rel_tests, timeout=test_timeout)
                    if not res.get("passed"):
                        return res

        # Sticky invariants attached to active tombstones run on every subsequent merge.
        for tomb in self.board.list_tombstones(limit=100):
            inv_cmd = str(tomb.get("invariant_cmd") or "").strip()
            if not inv_cmd:
                continue
            inv_res = _run_custom_test_cmd(wt, inv_cmd, python_bin=python_bin, timeout=test_timeout)
            if not inv_res.get("passed"):
                inv_res["stage"] = "tombstone_invariant"
                inv_res["tombstone_id"] = tomb.get("id")
                inv_res["output"] = (
                    f"Sticky tombstone invariant #{tomb.get('id')} failed ({inv_cmd}):\n"
                    + str(inv_res.get("output") or "")
                )[-2500:]
                return inv_res

        # Merge-time `pin_contract` AST signature/contract check (never blocks pre-edit source editing).
        contract_pins = self.board.list_operator_rules(kind="pin_contract")
        if contract_pins:
            pin_res = _check_contract_pins(wt, delta_paths, contract_pins)
            if not pin_res.get("passed"):
                return pin_res

        return {"passed": True, "stage": "verified", "cmd": "", "returncode": 0, "output": ""}

    def _check_premerge_guards(
        self,
        wt: Path,
        commit_sha: str,
        merge_base: str,
    ) -> tuple[str | None, str | None]:
        """Check tombstone patch-id resurrection and sealed test/spec path edits before merging.

        Returns `(strategy, error_message)` if blocked, else `(None, None)`.
        """
        if self.restricted_paths is not None:
            from swarm_coordinator.baseline import within_scope
            if not within_scope(wt, merge_base, commit_sha, self.restricted_paths):
                return "sealed_path", "Out-of-scope change in restricted task"
        pid_base = _compute_patch_id(wt, commit_sha, base_ref=merge_base)
        pid_commit = _compute_patch_id(wt, commit_sha)
        tomb = (
            (self.board.find_tombstone_by_patch_id(pid_base) if pid_base else None)
            or (self.board.find_tombstone_by_patch_id(pid_commit) if pid_commit else None)
        )
        if tomb is not None:
            return (
                "tombstone_blocked",
                f"Blocked tombstoned patch-id {str(tomb.get('patch_id') or '')[:12]} "
                f"(checkpoint #{tomb.get('queue_id')}: {tomb.get('reason') or 'reverted by operator'})",
            )

        worker_paths = [
            p.strip()
            for p in _git(wt, "diff", "--name-only", f"{merge_base}..{commit_sha}").stdout.splitlines()
            if p.strip()
        ]
        sealed_hits: list[str] = []
        for p in worker_paths:
            rule = self.board.match_sealed_path(p, record_deny=True)
            if rule is not None:
                sealed_hits.append(f"{p} (rule #{rule['id']}: {rule.get('pattern')})")
        if sealed_hits:
            return (
                "sealed_path",
                f"Sealed test/spec path modified (edit blocked): {', '.join(sealed_hits[:5])}",
            )
        return None, None

    def _build_operator_brief_prefix(self, delta_paths: list[str]) -> tuple[str, list[str], list[dict[str, Any]]]:
        """Build concise operator constraints + intersecting datums prefix for the merge resolver."""
        datums = self.board.get_intersecting_operator_datums(delta_paths)
        seal_rules = self.board.list_operator_rules(kind="seal_test")
        pin_rules = self.board.list_operator_rules(kind="pin_contract")
        lines: list[str] = []
        for d in datums[:6]:
            tag = " [TAINTED — verify against failing tests]" if d.get("tainted") else ""
            lines.append(f"- Operator datum [{d['topic']}]{tag}: {d['claim']}")
        if seal_rules:
            pats = ", ".join(str(r["pattern"]) for r in seal_rules[:8])
            lines.append(f"- Sealed test/spec paths (DO NOT EDIT): {pats}")
        if pin_rules:
            pins = ", ".join(
                f"{r['pattern']}::{r['symbol']}" if r.get("symbol") else str(r["pattern"])
                for r in pin_rules[:8]
            )
            lines.append(f"- Pinned contracts (DO NOT CHANGE SIGNATURE): {pins}")
        prefix = ""
        if lines:
            prefix = "## Operator Constraints & Datums\n" + "\n".join(lines) + "\n\n"
        return prefix, [str(r["pattern"]) for r in seal_rules], pin_rules

    def tombstone(
        self,
        queue_id: int,
        *,
        reason: str = "",
        invariant_cmd: str = "",
        push: bool = True,
    ) -> dict[str, Any]:
        """Monotonically revert a merged checkpoint via forward `git revert -m 1` and record a sticky tombstone."""
        with self._worktree_lock:
            item = self.board.get_checkpoint(queue_id)
            if item is None:
                return {"tombstoned": False, "error": f"checkpoint #{queue_id} not found"}
            if item.get("status") != "merged":
                return {
                    "tombstoned": False,
                    "error": f"checkpoint #{queue_id} has status={item.get('status')!r} (expected 'merged')",
                }
            result_sha = str(item.get("result_sha") or "").strip()
            if not result_sha:
                return {"tombstoned": False, "error": f"checkpoint #{queue_id} has no result_sha"}

            wt = self.ensure_worktree()
            target_branch = self.integration_branch
            reverted_lane: str | None = None
            root_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
            if not is_ancestor(wt, result_sha, root_head):
                item_lane = str(item.get("lane") or "root")
                if item_lane not in ("root", "barrier", ""):
                    lane_wt, lane_branch = self.ensure_lane_worktree(item_lane)
                    lane_head = _git(lane_wt, "rev-parse", "HEAD").stdout.strip()
                    if is_ancestor(lane_wt, result_sha, lane_head):
                        wt = lane_wt
                        target_branch = lane_branch
                        reverted_lane = item_lane
                    else:
                        return {
                            "tombstoned": False,
                            "error": f"result_sha {result_sha[:10]} is not on {self.integration_branch} or {lane_branch}",
                        }
                else:
                    return {
                        "tombstoned": False,
                        "error": f"result_sha {result_sha[:10]} is not an ancestor of {self.integration_branch}",
                    }

            if _git(wt, "status", "--porcelain", "-uno").stdout.strip():
                _abort_and_clean(wt)

            pre_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
            patch_id = _compute_patch_id(wt, result_sha) or _compute_patch_id(wt, str(item.get("commit_sha") or ""))
            rev_proc = _git_revert_no_edit(wt, result_sha)
            if rev_proc.returncode != 0:
                conflicting = [
                    p.strip()
                    for p in _git(wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
                    if p.strip()
                ]
                _abort_and_clean(wt)
                return {
                    "tombstoned": False,
                    "conflict": True,
                    "queue_id": int(queue_id),
                    "result_sha": result_sha,
                    "conflicting_paths": conflicting,
                    "error": (rev_proc.stderr or rev_proc.stdout or "git revert conflicted").strip()[:400],
                }

            revert_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
            reverted_paths = [
                p.strip()
                for p in _git(wt, "diff", "--name-only", f"{pre_head}..{revert_sha}").stdout.splitlines()
                if p.strip()
            ]
            if push and self.remote:
                p_proc = _git(wt, "push", self.remote, f"HEAD:refs/heads/{target_branch}")
                if p_proc.returncode != 0:
                    _git(wt, "reset", "--hard", pre_head)
                    return {
                        "tombstoned": False,
                        "error": f"git push {self.remote} {target_branch} failed: {(p_proc.stderr or p_proc.stdout).strip()[:300]}",
                    }

            rec, _ = self.board.record_tombstone(
                queue_id,
                result_sha=result_sha,
                revert_sha=revert_sha,
                patch_id=patch_id,
                invariant_cmd=invariant_cmd,
                reason=reason,
                reverted_paths=reverted_paths,
            )
            if reverted_lane:
                self.board.set_lane_head(reverted_lane, revert_sha)
            self._emit_train_trace(
                {
                    "kind": "checkpoint_tombstoned",
                    "queue_id": int(queue_id),
                    "result_sha": result_sha,
                    "revert_sha": revert_sha,
                    "patch_id": patch_id,
                    "invariant_cmd": invariant_cmd,
                    "reason": reason[:300],
                    "reverted_paths": reverted_paths,
                }
            )
            return {"tombstoned": True, **rec}

    def _sync_lanes_from_root_locked(self, root_head: str) -> dict[str, str]:
        """Advance clean existing lane worktrees to `root_head` after a root promotion or barrier."""
        updated: dict[str, str] = {}
        lane_heads = self.board.get_lane_heads()
        for lane_name in sorted(lane_heads.keys()):
            if lane_name in ("", "root", "barrier"):
                continue
            lane_wt, lane_branch = self.ensure_lane_worktree(lane_name)
            if _git(lane_wt, "status", "--porcelain", "-uno").stdout.strip():
                continue
            cur = _git(lane_wt, "rev-parse", "HEAD").stdout.strip()
            if cur == root_head or is_ancestor(lane_wt, root_head, cur):
                updated[lane_name] = cur
                continue
            ff = _git(lane_wt, "merge", "--ff-only", root_head)
            if ff.returncode != 0:
                mg = _git(lane_wt, "-c", "merge.conflictStyle=diff3", "merge", "--no-ff", "--no-commit", root_head)
                conflicting = [
                    p.strip()
                    for p in _git(lane_wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
                    if p.strip()
                ]
                if conflicting:
                    ast_res = try_ast_disjoint_merge(lane_wt, conflicting)
                    if not (ast_res.get("all_resolved") and not list_conflict_marker_paths(lane_wt)):
                        _abort_and_clean(lane_wt)
                        continue
                elif mg.returncode != 0:
                    _abort_and_clean(lane_wt)
                    continue
                _stage_worktree(lane_wt)
                c_proc = _git_commit_no_edit(lane_wt, f"swarm-lane: sync {lane_branch} to {self.integration_branch}@{root_head[:8]}")
                if c_proc.returncode != 0:
                    _abort_and_clean(lane_wt)
                    continue
            new_lane_head = _git(lane_wt, "rev-parse", "HEAD").stdout.strip()
            self.board.set_lane_head(lane_name, new_lane_head)
            updated[lane_name] = new_lane_head
        return updated

    def _merge_lanes_to_root_locked(
        self,
        *,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        sync_lanes_after: bool = True,
    ) -> dict[str, Any]:
        """Promote any green non-root lane heads onto `swarm/integration`."""
        root_wt = self.ensure_worktree()
        if _git(root_wt, "status", "--porcelain", "-uno").stdout.strip():
            _abort_and_clean(root_wt)

        lane_heads = self.board.get_lane_heads()
        promoted: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        root_head = _git(root_wt, "rev-parse", "HEAD").stdout.strip()

        for lane_name, lane_sha in sorted(lane_heads.items()):
            if lane_name in ("", "root", "barrier") or not lane_sha:
                continue
            if lane_sha == root_head or is_ancestor(root_wt, lane_sha, root_head):
                continue
            merge_base = _git(root_wt, "merge-base", root_head, lane_sha).stdout.strip() or root_head
            delta_paths = sorted(
                {
                    p.strip()
                    for p in _git(root_wt, "diff", "--name-only", f"{merge_base}..{lane_sha}").stdout.splitlines()
                    if p.strip()
                }
            )
            m_proc = _git(root_wt, "-c", "merge.conflictStyle=diff3", "merge", "--no-ff", "--no-commit", lane_sha)
            conflicting = [
                p.strip()
                for p in _git(root_wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
                if p.strip()
            ]
            strategy = "lane_promote"
            if m_proc.returncode != 0 and not conflicting:
                err = (m_proc.stderr or m_proc.stdout or "lane promote merge failed").strip()[:300]
                _abort_and_clean(root_wt)
                failed.append({"lane": lane_name, "lane_sha": lane_sha, "error": err})
                continue
            if conflicting:
                ast_res = try_ast_disjoint_merge(root_wt, conflicting)
                if ast_res.get("all_resolved") and not list_conflict_marker_paths(root_wt):
                    conflicting = []
                    strategy = "lane_promote_ast"
                else:
                    _abort_and_clean(root_wt)
                    failed.append({"lane": lane_name, "lane_sha": lane_sha, "error": f"conflict: {', '.join(conflicting)}"})
                    continue

            v_res = self._verify_tree(
                root_wt,
                delta_paths,
                python_bin=python_bin,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
            )
            if not v_res.get("passed"):
                _abort_and_clean(root_wt)
                failed.append(
                    {
                        "lane": lane_name,
                        "lane_sha": lane_sha,
                        "error": str(v_res.get("output") or "lane promotion verify failed")[:300],
                    }
                )
                continue

            _stage_worktree(root_wt)
            c_proc = _git_commit_no_edit(root_wt, f"swarm-train: promote lane-{lane_name}@{lane_sha[:8]} ({strategy})")
            if c_proc.returncode != 0:
                _abort_and_clean(root_wt)
                failed.append({"lane": lane_name, "lane_sha": lane_sha, "error": (c_proc.stderr or c_proc.stdout).strip()[:300]})
                continue
            new_root = _git(root_wt, "rev-parse", "HEAD").stdout.strip()
            if self.remote:
                p_proc = _git(root_wt, "push", self.remote, f"HEAD:refs/heads/{self.integration_branch}")
                if p_proc.returncode != 0:
                    _git(root_wt, "reset", "--hard", root_head)
                    failed.append({"lane": lane_name, "lane_sha": lane_sha, "error": "git push failed"})
                    continue
            root_head = new_root
            self.board.set_integration_meta(self.integration_branch, root_head)
            promoted.append({"lane": lane_name, "lane_sha": lane_sha, "result_sha": root_head, "strategy": strategy})

        synced_lanes = self._sync_lanes_from_root_locked(root_head) if (sync_lanes_after and promoted) else {}
        return {
            "promoted": promoted,
            "failed": failed,
            "integration_head": root_head,
            "synced_lanes": synced_lanes,
        }

    def merge_lanes_to_root(
        self,
        *,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        sync_lanes_after: bool = True,
    ) -> dict[str, Any]:
        """Public locked entry point to promote green lane heads onto `swarm/integration`."""
        with self._worktree_lock:
            return self._merge_lanes_to_root_locked(
                python_bin=python_bin,
                resolver_fn=resolver_fn,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
                sync_lanes_after=sync_lanes_after,
            )

    def _integrate_single_item(
        self,
        item: dict[str, Any],
        *,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        spec_by_agent: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Integrate one already-claimed `merge_queue` item on its lane (or root barrier)."""
        qid = int(item["id"])
        agent_id = str(item["agent_id"])
        branch = str(item["branch"])
        commit_sha = str(item["commit_sha"])
        lane = str(item.get("lane") or "root")
        is_lane = lane not in ("", "root", "barrier")

        # Cross-lane barrier: promote all green lane heads onto root before integrating the barrier commit.
        if lane == "barrier":
            self._merge_lanes_to_root_locked(
                python_bin=python_bin,
                resolver_fn=resolver_fn,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
                sync_lanes_after=False,
            )

        wt, target_branch = self.ensure_lane_worktree(lane) if is_lane else (self.ensure_worktree(), self.integration_branch)

        if _git(wt, "status", "--porcelain", "-uno").stdout.strip():
            _abort_and_clean(wt)

        # In remote mode (cloud VM workers), fetch the worker branch/commit from the shared Git remote first
        if self.remote:
            f_proc = _git(wt, "fetch", self.remote, branch)
            if f_proc.returncode != 0:
                f_proc = _git(wt, "fetch", self.remote, commit_sha)
            if f_proc.returncode != 0 and _git(wt, "cat-file", "-e", f"{commit_sha}^{{commit}}").returncode != 0:
                err_msg = f"git fetch {self.remote} {branch} failed: {(f_proc.stderr or f_proc.stdout).strip()[:300]}"
                res, _ = self.board.finish_checkpoint(
                    qid,
                    status="failed",
                    error=err_msg,
                    changed_paths=item.get("paths") or [],
                    update_integration_head=not is_lane,
                )
                self._post_rejection(agent_id, branch, commit_sha, list(item.get("paths") or []), err_msg)
                damper, _ = self.board.evaluate_sync_triggers(
                    queue_id=qid, status="failed", changed_paths=list(item.get("paths") or [])
                )
                if damper.get("held"):
                    res["sync_damper"] = damper
                return res

        int_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
        if is_ancestor(wt, commit_sha, int_head):
            res, _ = self.board.finish_checkpoint(
                qid,
                status="skipped",
                result_sha=int_head,
                strategy="already_merged",
                changed_paths=item.get("paths") or [],
                update_integration_head=not is_lane,
            )
            return res

        merge_base = _git(wt, "merge-base", int_head, commit_sha).stdout.strip() or int_head
        delta_paths = sorted(
            {
                p.strip()
                for p in (
                    _git(wt, "diff", "--name-only", f"{merge_base}..{commit_sha}").stdout.splitlines()
                    + _git(wt, "diff", "--name-only", f"{merge_base}..{int_head}").stdout.splitlines()
                )
                if p.strip()
            }
        )

        # Pre-merge operator guards: tombstone patch-id resurrection + sealed test/spec edits.
        guard_strategy, guard_err = self._check_premerge_guards(wt, commit_sha, merge_base)
        if guard_err is not None:
            res, _ = self.board.finish_checkpoint(
                qid,
                status="failed",
                strategy=guard_strategy or "operator_blocked",
                error=guard_err,
                changed_paths=delta_paths,
                update_integration_head=not is_lane,
            )
            self._emit_train_trace(
                {
                    "kind": "checkpoint_failed",
                    "queue_id": qid,
                    "agent_id": agent_id,
                    "branch": branch,
                    "commit_sha": commit_sha,
                    "lane": lane,
                    "epoch": res.get("epoch", 0),
                    "strategy": guard_strategy or "operator_blocked",
                    "test_passed": False,
                    "paths": delta_paths,
                    "error": guard_err[:400],
                }
            )
            self._post_rejection(agent_id, branch, commit_sha, delta_paths, guard_err)
            damper, _ = self.board.evaluate_sync_triggers(
                queue_id=qid, status="failed", changed_paths=delta_paths
            )
            if damper.get("held"):
                res["sync_damper"] = damper
            return res

        relevant_tests = discover_relevant_tests(wt, delta_paths, db_path=self.db_path)

        def _verify() -> dict[str, Any]:
            return self._verify_tree(
                wt,
                delta_paths,
                python_bin=python_bin,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
                relevant_tests=relevant_tests,
            )

        # Stage 1: git merge --no-ff --no-commit (diff3) + deterministic AST pre-merge
        m_proc = _git(wt, "-c", "merge.conflictStyle=diff3", "merge", "--no-ff", "--no-commit", commit_sha)
        conflicting = [
            p.strip()
            for p in _git(wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
            if p.strip()
        ]
        strategy = "git_clean"
        if m_proc.returncode != 0 and not conflicting:
            err_msg = (m_proc.stderr or m_proc.stdout or "git merge failed").strip()[:400]
            _abort_and_clean(wt)
            res, _ = self.board.finish_checkpoint(
                qid,
                status="failed",
                error=err_msg,
                changed_paths=delta_paths,
                update_integration_head=not is_lane,
            )
            self._post_rejection(agent_id, branch, commit_sha, delta_paths, err_msg)
            damper, _ = self.board.evaluate_sync_triggers(
                queue_id=qid, status="failed", changed_paths=delta_paths
            )
            if damper.get("held"):
                res["sync_damper"] = damper
            return res

        if conflicting:
            ast_res = try_ast_disjoint_merge(wt, conflicting)
            if ast_res.get("all_resolved"):
                conflicting = []
                strategy = "ast_premerge"
            else:
                conflicting = list(ast_res.get("remaining_paths") or conflicting)

        # Stage 2: zero-LLM semantic verification gate (when zero conflict markers remain)
        verification_failure: str | None = None
        verified = False
        resolver_stats: dict[str, Any] | None = None
        rem_markers = list_conflict_marker_paths(wt)
        if not conflicting and not rem_markers:
            v_res = _verify()
            if v_res.get("passed"):
                verified = True
            else:
                verification_failure = str(v_res.get("output") or f"verify failed (exit {v_res.get('returncode')})")

        # Stage 3: optional pluggable single-pass resolver on ONLY this small checkpoint delta
        if not verified and resolver_fn is not None:
            hunk_objs = find_conflict_hunks(wt, conflicting or rem_markers)
            op_prefix, sealed_pats, pin_rules = self._build_operator_brief_prefix(delta_paths)
            merge_state = {
                "clean": not hunk_objs,
                "conflicted_branch": branch,
                "conflicting_paths": sorted({h.path for h in hunk_objs} | set(conflicting)),
                "hunks": [asdict(h) for h in hunk_objs],
                "sealed_patterns": sealed_pats,
                "contract_pins": pin_rules,
            }
            brief = op_prefix + build_merge_resolution_brief(
                wt,
                base_commit=merge_base,
                branch_a=target_branch,
                branch_b=commit_sha,
                merge_state=merge_state,
                python_bin=python_bin,
                db_path=self.db_path,
                spec_a=(spec_by_agent or {}).get("integration"),
                spec_b=(spec_by_agent or {}).get(agent_id),
                test_files=relevant_tests,
                verification_failure=verification_failure,
            )
            try:
                cb_ret = _invoke_resolver_callback(
                    resolver_fn, wt, brief, merge_state, verification_failure, _verify
                )
                if isinstance(cb_ret, dict):
                    resolver_stats = cb_ret
            except Exception as exc:  # noqa: BLE001
                verification_failure = f"resolver callback raised {exc!r}"
            else:
                # Re-check that the resolver itself did not mutate any sealed path
                post_mod = [
                    p.strip()
                    for p in _git(wt, "diff", "--name-only", "HEAD").stdout.splitlines()
                    if p.strip()
                ]
                sealed_after = [
                    p for p in post_mod if self.board.match_sealed_path(p, record_deny=True) is not None
                ]
                if sealed_after:
                    verification_failure = f"Resolver modified sealed test/spec path(s): {', '.join(sealed_after)}"
                else:
                    rem_after = list_conflict_marker_paths(wt)
                    if not rem_after:
                        v_after = _verify()
                        if v_after.get("passed"):
                            verified = True
                            strategy = "llm_resolver"
                        else:
                            verification_failure = str(
                                v_after.get("output") or f"post-resolver verify failed (exit {v_after.get('returncode')})"
                            )
                    else:
                        verification_failure = f"Unresolved conflict markers remain in: {', '.join(rem_after)}"

        if verified:
            _stage_worktree(wt)
            c_proc = _git_commit_no_edit(wt, f"swarm-train: integrate {branch}@{commit_sha[:8]} ({strategy})")
            if c_proc.returncode == 0:
                new_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
                if self.remote:
                    push_proc = _git(wt, "push", self.remote, f"HEAD:refs/heads/{target_branch}")
                    if push_proc.returncode != 0:
                        _git(wt, "reset", "--hard", int_head)
                        verification_failure = (
                            f"git push {self.remote} {target_branch} failed: "
                            f"{(push_proc.stderr or push_proc.stdout).strip()[:300]}"
                        )
                        new_head = ""
                if new_head:
                    contents = self._read_changed_contents(wt, delta_paths)
                    diff_stat = _git(wt, "diff", "--shortstat", f"{int_head}..{new_head}").stdout.strip()
                    res, _ = self.board.finish_checkpoint(
                        qid,
                        status="merged",
                        result_sha=new_head,
                        strategy=strategy,
                        changed_paths=delta_paths,
                        file_contents=contents,
                        update_integration_head=not is_lane,
                        lane_head_name=lane if is_lane else None,
                    )
                    if lane == "barrier":
                        res["synced_lanes"] = self._sync_lanes_from_root_locked(new_head)
                    if resolver_stats is not None:
                        res["resolver"] = resolver_stats
                    damper, _ = self.board.evaluate_sync_triggers(
                        queue_id=qid,
                        status="merged",
                        used_llm_resolver=(strategy == "llm_resolver"),
                        changed_paths=delta_paths,
                    )
                    if damper.get("held"):
                        res["sync_damper"] = damper
                    self._emit_train_trace(
                        {
                            "kind": "checkpoint_merged",
                            "queue_id": qid,
                            "agent_id": agent_id,
                            "branch": branch,
                            "commit_sha": commit_sha,
                            "lane": lane,
                            "result_sha": new_head,
                            "epoch": res.get("epoch", 0),
                            "strategy": strategy,
                            "test_passed": True,
                            "paths": delta_paths,
                            "diff_summary": diff_stat,
                            "resolver": resolver_stats or {},
                            "sync_held": bool(damper.get("held")),
                            "queue_wait_s": round(max(0.0, time.time() - float(item.get("enqueued_at") or time.time())), 3),
                        }
                    )
                    return res
            else:
                verification_failure = f"git commit failed: {(c_proc.stderr or c_proc.stdout).strip()[:300]}"

        # Keep integration 100% green: abort cleanly and report exact reason back to worker on board
        _abort_and_clean(wt)
        err_reason = verification_failure or f"Unresolved merge conflicts in: {', '.join(conflicting or rem_markers)}"
        res, _ = self.board.finish_checkpoint(
            qid,
            status="failed",
            strategy=strategy,
            error=err_reason,
            changed_paths=delta_paths,
            update_integration_head=not is_lane,
        )
        if resolver_stats is not None:
            res["resolver"] = resolver_stats
        damper, _ = self.board.evaluate_sync_triggers(
            queue_id=qid,
            status="failed",
            used_llm_resolver=(strategy == "llm_resolver"),
            changed_paths=delta_paths,
        )
        if damper.get("held"):
            res["sync_damper"] = damper
        self._emit_train_trace(
            {
                "kind": "checkpoint_failed",
                "queue_id": qid,
                "agent_id": agent_id,
                "branch": branch,
                "commit_sha": commit_sha,
                "lane": lane,
                "epoch": res.get("epoch", 0),
                "strategy": strategy,
                "test_passed": False,
                "paths": delta_paths,
                "error": err_reason[:400],
                "resolver": resolver_stats or {},
                "guardrail": res.get("guardrail") or {},
                "sync_held": bool(damper.get("held")),
                "queue_wait_s": round(max(0.0, time.time() - float(item.get("enqueued_at") or time.time())), 3),
            }
        )
        self._post_rejection(agent_id, branch, commit_sha, delta_paths, err_reason)
        return res

    def _integrate_batch_locked(
        self,
        items: list[dict[str, Any]],
        *,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        spec_by_agent: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Speculatively merge `k >= 2` same-lane checkpoints with 1 tip verify, bisecting on failure."""
        if not items:
            return []
        if len(items) == 1 or str(items[0].get("lane") or "root") == "barrier":
            return [
                self._integrate_single_item(
                    items[0],
                    python_bin=python_bin,
                    resolver_fn=resolver_fn,
                    run_tests=run_tests,
                    test_cmd=test_cmd,
                    test_timeout=test_timeout,
                    spec_by_agent=spec_by_agent,
                )
            ]

        lane = str(items[0].get("lane") or "root")
        is_lane = lane not in ("", "root", "barrier")
        wt, target_branch = self.ensure_lane_worktree(lane) if is_lane else (self.ensure_worktree(), self.integration_branch)
        if _git(wt, "status", "--porcelain", "-uno").stdout.strip():
            _abort_and_clean(wt)

        start_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
        batch_ok = True
        applied: list[tuple[dict[str, Any], str, list[str], str]] = []
        union_paths: set[str] = set()

        for item in items:
            branch = str(item["branch"])
            commit_sha = str(item["commit_sha"])
            if self.remote:
                f_proc = _git(wt, "fetch", self.remote, branch)
                if f_proc.returncode != 0:
                    f_proc = _git(wt, "fetch", self.remote, commit_sha)
                if f_proc.returncode != 0 and _git(wt, "cat-file", "-e", f"{commit_sha}^{{commit}}").returncode != 0:
                    batch_ok = False
                    break

            cur_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
            if is_ancestor(wt, commit_sha, cur_head):
                applied.append((item, cur_head, list(item.get("paths") or []), "already_merged"))
                continue

            merge_base = _git(wt, "merge-base", cur_head, commit_sha).stdout.strip() or cur_head
            guard_strategy, guard_err = self._check_premerge_guards(wt, commit_sha, merge_base)
            if guard_err is not None:
                batch_ok = False
                break

            item_delta = sorted(
                {
                    p.strip()
                    for p in _git(wt, "diff", "--name-only", f"{merge_base}..{commit_sha}").stdout.splitlines()
                    if p.strip()
                }
            )
            m_proc = _git(wt, "-c", "merge.conflictStyle=diff3", "merge", "--no-ff", "--no-commit", commit_sha)
            conflicting = [
                p.strip()
                for p in _git(wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
                if p.strip()
            ]
            if m_proc.returncode != 0 and not conflicting:
                batch_ok = False
                break
            if conflicting:
                ast_res = try_ast_disjoint_merge(wt, conflicting)
                if not (ast_res.get("all_resolved") and not list_conflict_marker_paths(wt)):
                    batch_ok = False
                    break
            elif list_conflict_marker_paths(wt):
                batch_ok = False
                break

            _stage_worktree(wt)
            c_proc = _git_commit_no_edit(wt, f"swarm-train: batch-integrate {branch}@{commit_sha[:8]}")
            if c_proc.returncode != 0:
                batch_ok = False
                break
            step_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
            union_paths.update(item_delta)
            applied.append((item, step_head, item_delta, "speculative_batch"))

        if batch_ok:
            v_res = self._verify_tree(
                wt,
                sorted(union_paths),
                python_bin=python_bin,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
            )
            if v_res.get("passed"):
                push_ok = True
                if self.remote:
                    p_proc = _git(wt, "push", self.remote, f"HEAD:refs/heads/{target_branch}")
                    push_ok = p_proc.returncode == 0
                if push_ok:
                    results: list[dict[str, Any]] = []
                    for item, step_head, item_delta, strat in applied:
                        qid = int(item["id"])
                        if strat == "already_merged":
                            res, _ = self.board.finish_checkpoint(
                                qid,
                                status="skipped",
                                result_sha=step_head,
                                strategy=strat,
                                changed_paths=item_delta,
                                update_integration_head=not is_lane,
                            )
                            results.append(res)
                            continue
                        contents = self._read_changed_contents(wt, item_delta)
                        res, _ = self.board.finish_checkpoint(
                            qid,
                            status="merged",
                            result_sha=step_head,
                            strategy=strat,
                            changed_paths=item_delta,
                            file_contents=contents,
                            update_integration_head=not is_lane,
                            lane_head_name=lane if is_lane else None,
                        )
                        damper, _ = self.board.evaluate_sync_triggers(
                            queue_id=qid,
                            status="merged",
                            used_llm_resolver=False,
                            changed_paths=item_delta,
                        )
                        if damper.get("held"):
                            res["sync_damper"] = damper
                        self._emit_train_trace(
                            {
                                "kind": "checkpoint_merged",
                                "queue_id": qid,
                                "agent_id": str(item["agent_id"]),
                                "branch": str(item["branch"]),
                                "commit_sha": str(item["commit_sha"]),
                                "lane": lane,
                                "result_sha": step_head,
                                "epoch": res.get("epoch", 0),
                                "strategy": strat,
                                "batch_size": len(items),
                                "test_passed": True,
                                "paths": item_delta,
                                "sync_held": bool(damper.get("held")),
                            }
                        )
                        results.append(res)
                    return results

        # Speculative batch failed: roll back cleanly to `start_head` and binary-bisect!
        _abort_and_clean(wt)
        _git(wt, "reset", "--hard", start_head)
        mid = len(items) // 2
        left = items[:mid]
        right = items[mid:]
        left_res = self._integrate_batch_locked(
            left,
            python_bin=python_bin,
            resolver_fn=resolver_fn,
            run_tests=run_tests,
            test_cmd=test_cmd,
            test_timeout=test_timeout,
            spec_by_agent=spec_by_agent,
        )
        right_res = self._integrate_batch_locked(
            right,
            python_bin=python_bin,
            resolver_fn=resolver_fn,
            run_tests=run_tests,
            test_cmd=test_cmd,
            test_timeout=test_timeout,
            spec_by_agent=spec_by_agent,
        )
        return left_res + right_res

    def process_one(
        self,
        *,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        spec_by_agent: dict[str, str] | None = None,
        lane: str | None = None,
    ) -> dict[str, Any] | None:
        """Claim and integrate the next queued checkpoint commit onto its lane or `integration_branch`.

        Returns `None` if the queue is empty. Guarantees worktrees stay clean and green even
        when a checkpoint fails conflict resolution, operator rules, or post-merge tests.
        """
        with self._worktree_lock:
            item = self.board.claim_next_checkpoint(lane=lane)
            if item is None:
                return None
            return self._integrate_single_item(
                item,
                python_bin=python_bin,
                resolver_fn=resolver_fn,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
                spec_by_agent=spec_by_agent,
            )

    def process_batch(
        self,
        *,
        batch_size: int = 2,
        lane: str | None = None,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        spec_by_agent: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Claim up to `batch_size` same-lane queued checkpoints and integrate speculatively with bisect."""
        lim = max(1, int(batch_size))
        with self._worktree_lock:
            items = self.board.claim_checkpoint_batch(lane=lane, max_items=lim)
            if not items:
                return []
            if lim == 1 or len(items) == 1:
                return [
                    self._integrate_single_item(
                        items[0],
                        python_bin=python_bin,
                        resolver_fn=resolver_fn,
                        run_tests=run_tests,
                        test_cmd=test_cmd,
                        test_timeout=test_timeout,
                        spec_by_agent=spec_by_agent,
                    )
                ]
            return self._integrate_batch_locked(
                items,
                python_bin=python_bin,
                resolver_fn=resolver_fn,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
                spec_by_agent=spec_by_agent,
            )

    def _post_rejection(
        self,
        agent_id: str,
        branch: str,
        commit_sha: str,
        paths: list[str],
        reason: str,
    ) -> None:
        self.board.record_claim(
            "merge-train",
            f"merge_train_rejection:{agent_id}",
            f"Checkpoint {branch}@{commit_sha[:8]} rejected (integration kept green): {reason[:240]}",
            paths=paths[:6],
            evidence=f"branch={branch} sha={commit_sha[:12]}",
        )

    def drain(
        self,
        *,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        max_items: int = 32,
        spec_by_agent: dict[str, str] | None = None,
        stop_event: threading.Event | None = None,
        batch_size: int = 1,
        lane: str | None = None,
    ) -> list[dict[str, Any]]:
        """Process currently queued checkpoints in FIFO order (optionally per-lane and/or batched)."""
        results: list[dict[str, Any]] = []
        eff_batch = max(1, int(batch_size))
        while len(results) < max_items:
            if stop_event is not None and stop_event.is_set():
                break
            rem = max_items - len(results)
            if eff_batch >= 2:
                batch_res = self.process_batch(
                    batch_size=min(eff_batch, rem),
                    lane=lane,
                    python_bin=python_bin,
                    resolver_fn=resolver_fn,
                    run_tests=run_tests,
                    test_cmd=test_cmd,
                    test_timeout=test_timeout,
                    spec_by_agent=spec_by_agent,
                )
                if not batch_res:
                    break
                results.extend(batch_res)
            else:
                r = self.process_one(
                    python_bin=python_bin,
                    resolver_fn=resolver_fn,
                    run_tests=run_tests,
                    test_cmd=test_cmd,
                    test_timeout=test_timeout,
                    spec_by_agent=spec_by_agent,
                    lane=lane,
                )
                if r is None:
                    break
                results.append(r)
        return results

    def watch(
        self,
        *,
        interval_s: float = 1.5,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        sync_worktrees: Iterable[tuple[str, Path | str]] = (),
        auto_sync_registered: bool = True,
        stop_event: threading.Event | None = None,
        max_cycles: int | None = None,
        on_cycle: Callable[[dict[str, Any]], None] | None = None,
        batch_size: int = 1,
        promote_lanes: bool = True,
    ) -> dict[str, Any]:
        """Continuously drain queued checkpoints and sync clean worker worktrees until stopped.

        Honors the Oscilloscope Sync Damper (`train_hold_sync=1`): continues draining and
        verifying queued commits onto integration, but skips `sync_worker_worktree` fan-out
        until the operator releases the hold.
        """
        total_merged = 0
        total_failed = 0
        total_synced = 0
        cycles = 0
        last_head = ""
        explicit_wts = [(aid, Path(wt).resolve()) for aid, wt in sync_worktrees]
        last_damper = self.board.get_sync_damper_state()

        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if max_cycles is not None and cycles >= max_cycles:
                break
            cycles += 1
            items = self.drain(
                python_bin=python_bin,
                resolver_fn=resolver_fn,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
                stop_event=stop_event,
                batch_size=batch_size,
            )
            merged_now = sum(1 for i in items if i.get("status") == "merged")
            failed_now = sum(1 for i in items if i.get("status") == "failed")
            total_merged += merged_now
            total_failed += failed_now

            if promote_lanes and self.board.get_lane_heads():
                self.merge_lanes_to_root(
                    python_bin=python_bin,
                    resolver_fn=resolver_fn,
                    run_tests=run_tests,
                    test_cmd=test_cmd,
                    test_timeout=test_timeout,
                )

            synced_now: list[dict[str, Any]] = []
            st = self.board.get_integration_state(limit=1)
            cur_head = str(st.get("integration_head") or "")
            damper = st.get("sync_damper") or self.board.get_sync_damper_state()
            last_damper = damper
            sync_held = bool(damper.get("held"))
            hold_reason = str(damper.get("reason") or "")

            if not sync_held and cur_head and (cur_head != last_head or merged_now > 0):
                last_head = cur_head
                targets: dict[str, Path] = {aid: wt for aid, wt in explicit_wts}
                if auto_sync_registered:
                    snap = self.board.snapshot()
                    for aid, info in snap.get("agents", {}).items():
                        wt_str = str(info.get("worktree") or "").strip()
                        if wt_str and Path(wt_str).is_dir() and aid not in targets:
                            targets[aid] = Path(wt_str).resolve()
                for aid, wt_path in targets.items():
                    if wt_path == self.integration_worktree:
                        continue
                    s_res = self.sync_worker_worktree(aid, wt_path)
                    if s_res.get("synced") and s_res.get("strategy") != "up_to_date":
                        total_synced += 1
                        synced_now.append({"agent_id": aid, **s_res})

            if on_cycle is not None and (items or synced_now or sync_held):
                on_cycle(
                    {
                        "cycle": cycles,
                        "processed": items,
                        "synced": synced_now,
                        "integration_head": cur_head,
                        "sync_held": sync_held,
                        "hold_reason": hold_reason,
                    }
                )

            if max_cycles is not None and cycles >= max_cycles:
                break
            if stop_event is not None:
                if stop_event.wait(timeout=max(0.05, float(interval_s))):
                    break
            else:
                time.sleep(max(0.05, float(interval_s)))

        return {
            "cycles": cycles,
            "merged": total_merged,
            "failed": total_failed,
            "synced": total_synced,
            "sync_held": bool(last_damper.get("held")),
            "hold_reason": str(last_damper.get("reason") or ""),
            "status": self.status(),
        }

    def sync_worker_worktree(
        self,
        agent_id: str,
        worktree: Path | str,
    ) -> dict[str, Any]:
        """Safely advance a clean worker worktree to the latest green `integration_head`.

        Never touches a dirty worktree (so in-flight edits and prompt caches stay intact).
        Uses fast-forward -> clean merge -> deterministic AST pre-merge, aborting cleanly on conflict.
        """
        wt = Path(worktree).resolve()
        state = self.board.get_integration_state(limit=1)
        int_head = state.get("integration_head") or ""
        if not int_head:
            return {"synced": False, "reason": "no_integration_head"}

        dirty = _git(wt, "status", "--porcelain", "-uno").stdout.strip()
        if dirty:
            return {"synced": False, "reason": "dirty_worktree"}

        if self.remote:
            _git(wt, "fetch", self.remote, self.integration_branch)

        cur_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
        if cur_head == int_head or is_ancestor(wt, int_head, cur_head):
            self.board.sync_base_epoch(agent_id, head_sha=cur_head)
            return {"synced": True, "strategy": "up_to_date", "head_sha": cur_head, "epoch": state["epoch"]}

        # Fast-forward first
        ff = _git(wt, "merge", "--ff-only", int_head)
        if ff.returncode == 0:
            new_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
            self.board.sync_base_epoch(agent_id, head_sha=new_head)
            return {"synced": True, "strategy": "ff_only", "head_sha": new_head, "epoch": state["epoch"]}

        # Clean merge or deterministic AST pre-merge
        mg = _git(wt, "-c", "merge.conflictStyle=diff3", "merge", "--no-commit", int_head)
        conflicting = [
            p.strip()
            for p in _git(wt, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
            if p.strip()
        ]
        strategy = "merge_clean"
        if conflicting:
            ast_res = try_ast_disjoint_merge(wt, conflicting)
            if ast_res.get("all_resolved") and not list_conflict_marker_paths(wt):
                conflicting = []
                strategy = "ast_premerge"
            else:
                rem = list(ast_res.get("remaining_paths") or conflicting)
                _abort_and_clean(wt)
                return {"synced": False, "reason": "conflict", "conflicting_paths": rem, "integration_head": int_head}
        elif mg.returncode != 0:
            _abort_and_clean(wt)
            return {"synced": False, "reason": "merge_error", "error": (mg.stderr or mg.stdout).strip()[:300]}

        _stage_worktree(wt)
        c_proc = _git_commit_no_edit(wt, f"swarm-sync: merge {self.integration_branch}@{int_head[:8]}")
        if c_proc.returncode != 0:
            _abort_and_clean(wt)
            return {"synced": False, "reason": "commit_failed", "error": (c_proc.stderr or c_proc.stdout).strip()[:300]}
        new_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
        self.board.sync_base_epoch(agent_id, head_sha=new_head)
        return {"synced": True, "strategy": strategy, "head_sha": new_head, "epoch": state["epoch"]}

    def status(self) -> dict[str, Any]:
        return self.board.get_integration_state()

    def _try_mechanical_caller_repair(
        self,
        wt: Path,
        *,
        wave_base: str | None,
        cur_head: str,
        agent_id: str,
        delta_paths: list[str],
        python_bin: str,
        run_tests: bool,
        test_cmd: str | None,
        test_timeout: float,
    ) -> tuple[bool, list[str]]:
        """Attempt zero-LLM mechanical AST caller repair in ``wt`` and commit only if verification passes."""
        if not wave_base:
            return False, []
        try:
            from swarm_coordinator.caller_repair import (
                _try_mechanical_js_repair,
                _try_mechanical_python_repair,
            )
            from swarm_coordinator.import_graph import is_structural_js
            from swarm_coordinator.structural_contract import reconcile_landed_contracts
        except Exception:
            return False, []

        try:
            mismatches = reconcile_landed_contracts(wt, wave_base, cur_head)
        except Exception:
            return False, []
        if not mismatches:
            return False, []

        by_caller: dict[str, list[dict[str, Any]]] = {}
        for item in mismatches:
            caller = str(item.get("caller") or "").strip()
            if not caller or self.board.match_sealed_path(caller) is not None:
                continue
            by_caller.setdefault(caller, []).append(item)

        modified: list[str] = []
        for caller, caller_mismatches in by_caller.items():
            repaired_src: str | None = None
            try:
                if is_structural_js(caller):
                    js_res = _try_mechanical_js_repair(wt, caller, caller_mismatches, cur_head, wave_base=wave_base)
                    if js_res is not None:
                        repaired_src = js_res[0]
                elif caller.endswith(".py"):
                    repaired_src = _try_mechanical_python_repair(
                        wt, caller, caller_mismatches, wave_base=wave_base
                    )
            except Exception:
                repaired_src = None
            if repaired_src is not None:
                target_file = wt / caller
                try:
                    if target_file.is_file() and target_file.read_text(encoding="utf-8") != repaired_src:
                        target_file.write_text(repaired_src, encoding="utf-8")
                        modified.append(caller)
                except OSError:
                    continue

        if not modified:
            return False, []

        v_res = self._verify_tree(
            wt,
            sorted(set(delta_paths) | set(modified)),
            python_bin=python_bin,
            run_tests=run_tests,
            test_cmd=test_cmd,
            test_timeout=test_timeout,
        )
        if not v_res.get("passed"):
            _git(wt, "checkout", "--", *modified)
            return False, []

        _git(wt, "add", "--", *modified)
        c_proc = _git_commit_no_edit(wt, f"swarm-train: mechanical caller-repair ({agent_id})")
        if c_proc.returncode != 0:
            _git(wt, "reset", "--hard", cur_head)
            return False, []
        return True, modified

    def recover_rejected_checkpoints(
        self,
        *,
        worker_worktrees: Mapping[str, Path | str] | None = None,
        wave_base: str | None = None,
        repair_fn: RejectionRepairCallback | None = None,
        python_bin: str = sys.executable,
        resolver_fn: ResolverCallback | None = None,
        run_tests: bool = True,
        test_cmd: str | None = None,
        test_timeout: float = 300.0,
        max_rounds: int = 2,
    ) -> dict[str, Any]:
        """Bounded post-rejection rebase-and-recheck + caller-repair loop for failed checkpoints.

        Recovers two real-world concurrent-edit breakages without loosening the merge-train gate:
        1. Out-of-order commits (consumer landed before provider): rebasing onto the updated
           ``integration_head`` makes ``tsc``/tests pass with zero edits.
        2. Concurrent API signature changes (e.g. ``TS2554``): rebases the rejected worktree onto
           ``integration_head``, attempts zero-LLM mechanical AST caller repair, then falls back
           to the pluggable ``repair_fn`` callback, re-verifies, commits, re-enqueues, and drains.
        """
        cap = max(0, int(max_rounds))
        wt_map: dict[str, Path] = {}
        if worker_worktrees:
            for aid, path_val in worker_worktrees.items():
                p = Path(path_val).resolve()
                if p.is_dir():
                    wt_map[str(aid)] = p
        snap = self.board.snapshot() if worker_worktrees is None else {}
        for aid, info in (snap.get("agents") or {}).items():
            if str(aid) in wt_map:
                continue
            wt_str = str(info.get("worktree") or "").strip()
            if wt_str and Path(wt_str).is_dir():
                wt_map[str(aid)] = Path(wt_str).resolve()

        events: list[dict[str, Any]] = []
        attempted_keys: set[tuple[str, str, str]] = set()
        rounds_run = 0
        total_attempted = 0
        total_recovered = 0

        for round_idx in range(1, cap + 1):
            st = self.board.get_integration_state(limit=200)
            int_head = str(st.get("integration_head") or "").strip()
            if not int_head:
                break

            latest_by_agent: dict[str, dict[str, Any]] = {}
            for row in st.get("recent_items") or []:
                aid = str(row.get("agent_id") or "").strip()
                if aid and aid not in latest_by_agent:
                    latest_by_agent[aid] = row

            failed_items = [
                (aid, row)
                for aid, row in latest_by_agent.items()
                if str(row.get("status") or "") == "failed"
                and str(row.get("strategy") or "") not in _OPERATOR_BLOCK_STRATEGIES
                and aid in wt_map
            ]
            if not failed_items:
                break

            rounds_run = round_idx
            requeued_any = False

            for aid, row in failed_items:
                wt = wt_map[aid]
                item_lane = str(row.get("lane") or "").strip()
                target_head = int_head
                if item_lane:
                    try:
                        lane_wt, _lane_br = self.ensure_lane_worktree(item_lane)
                        lane_head = _git(lane_wt, "rev-parse", "HEAD").stdout.strip()
                        if lane_head:
                            target_head = lane_head
                    except Exception:  # noqa: BLE001
                        target_head = int_head

                pre_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
                if not pre_sha or is_ancestor(wt, pre_sha, target_head):
                    continue
                attempt_key = (aid, pre_sha, target_head)
                if attempt_key in attempted_keys:
                    continue
                attempted_keys.add(attempt_key)
                total_attempted += 1

                rejection_error = str(row.get("error") or "")
                branch = str(row.get("branch") or "")
                delta_paths = list(row.get("paths") or [])

                ok_rebase, rebase_strategy = _rebase_worktree_onto_target(wt, target_head)
                if not ok_rebase:
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": rebase_strategy,
                        "rebased": False,
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                rebased_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
                rebased_delta = sorted(
                    {
                        p.strip()
                        for p in _git(wt, "diff", "--name-only", f"{target_head}..{rebased_head}").stdout.splitlines()
                        if p.strip()
                    }
                    | set(delta_paths)
                )

                # Step 1: Recheck after sync — handles out-of-order commits with zero edits.
                v_recheck = self._verify_tree(
                    wt,
                    rebased_delta,
                    python_bin=python_bin,
                    run_tests=run_tests,
                    test_cmd=test_cmd,
                    test_timeout=test_timeout,
                )
                if v_recheck.get("passed"):
                    enq = self.enqueue(aid, wt, require_clean=True, push=bool(self.remote), lane=item_lane)
                    requeued = bool(enq.get("queued"))
                    requeued_any = requeued_any or requeued
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": "rebased_green",
                        "rebase_strategy": rebase_strategy,
                        "commit_sha": rebased_head,
                        "requeued": requeued,
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                recheck_err = str(
                    v_recheck.get("output") or f"post-rebase verify failed (exit {v_recheck.get('returncode')})"
                )
                recheck_cls = classify_rejection_error(recheck_err, worktree=wt)

                # Step 2: Zero-LLM mechanical AST caller repair.
                mech_ok, mech_paths = self._try_mechanical_caller_repair(
                    wt,
                    wave_base=wave_base or target_head,
                    cur_head=rebased_head,
                    agent_id=aid,
                    delta_paths=rebased_delta,
                    python_bin=python_bin,
                    run_tests=run_tests,
                    test_cmd=test_cmd,
                    test_timeout=test_timeout,
                )
                if mech_ok:
                    new_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
                    enq = self.enqueue(aid, wt, require_clean=True, push=bool(self.remote), lane=item_lane)
                    requeued = bool(enq.get("queued"))
                    requeued_any = requeued_any or requeued
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": "mechanical_repaired",
                        "rebase_strategy": rebase_strategy,
                        "repaired_paths": mech_paths,
                        "error_codes": recheck_cls["error_codes"],
                        "commit_sha": new_sha,
                        "requeued": requeued,
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                # Step 3: Pluggable caller-repair callback (e.g. focused TS2554 worker repair pass).
                if repair_fn is None:
                    _git(wt, "reset", "--hard", pre_sha)
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": "recheck_failed_no_repair_fn",
                        "rebase_strategy": rebase_strategy,
                        "error_codes": recheck_cls["error_codes"],
                        "failing_paths": recheck_cls["failing_paths"],
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                repair_ctx: dict[str, Any] = {
                    "agent_id": aid,
                    "branch": branch,
                    "worktree": wt,
                    "integration_head": target_head,
                    "commit_sha": rebased_head,
                    "rejection_error": rejection_error,
                    "recheck_error": recheck_err,
                    "error_codes": list(recheck_cls["error_codes"]),
                    "failing_paths": list(recheck_cls["failing_paths"]),
                    "delta_paths": list(rebased_delta),
                    "round": round_idx,
                }
                try:
                    repair_fn(repair_ctx)
                except Exception as exc:  # noqa: BLE001
                    _git(wt, "reset", "--hard", pre_sha)
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": "repair_callback_error",
                        "error": repr(exc)[:300],
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                # Check sealed paths across both committed and uncommitted changes since rebased_head.
                changed_since = {
                    p.strip()
                    for p in _git(wt, "diff", "--name-only", rebased_head).stdout.splitlines()
                    if p.strip()
                }
                sealed_hit = [
                    p for p in sorted(changed_since) if self.board.match_sealed_path(p, record_deny=True) is not None
                ]
                if sealed_hit:
                    _git(wt, "reset", "--hard", pre_sha)
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": "repair_sealed_violation",
                        "sealed_paths": sealed_hit,
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                if _git(wt, "status", "--porcelain", "-uno").stdout.strip():
                    _stage_worktree(wt)
                    c_proc = _git_commit_no_edit(wt, f"swarm-train: caller-repair {aid} (round {round_idx})")
                    if c_proc.returncode != 0:
                        _git(wt, "reset", "--hard", pre_sha)
                        ev = {
                            "round": round_idx,
                            "agent_id": aid,
                            "branch": branch,
                            "outcome": "repair_commit_failed",
                        }
                        events.append(ev)
                        self._emit_train_trace({"kind": "rejection_recovery", **ev})
                        continue

                after_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
                if after_head == rebased_head:
                    _git(wt, "reset", "--hard", pre_sha)
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": "repair_no_change",
                        "error_codes": recheck_cls["error_codes"],
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                v_after = self._verify_tree(
                    wt,
                    sorted(set(rebased_delta) | changed_since),
                    python_bin=python_bin,
                    run_tests=run_tests,
                    test_cmd=test_cmd,
                    test_timeout=test_timeout,
                )
                if not v_after.get("passed"):
                    _git(wt, "reset", "--hard", pre_sha)
                    ev = {
                        "round": round_idx,
                        "agent_id": aid,
                        "branch": branch,
                        "outcome": "repair_verify_failed",
                        "error_codes": recheck_cls["error_codes"],
                    }
                    events.append(ev)
                    self._emit_train_trace({"kind": "rejection_recovery", **ev})
                    continue

                enq = self.enqueue(aid, wt, require_clean=True, push=bool(self.remote), lane=item_lane)
                requeued = bool(enq.get("queued"))
                requeued_any = requeued_any or requeued
                ev = {
                    "round": round_idx,
                    "agent_id": aid,
                    "branch": branch,
                    "outcome": "callback_repaired",
                    "rebase_strategy": rebase_strategy,
                    "repaired_paths": sorted(changed_since),
                    "error_codes": recheck_cls["error_codes"],
                    "commit_sha": after_head,
                    "requeued": requeued,
                }
                events.append(ev)
                self._emit_train_trace({"kind": "rejection_recovery", **ev})

            if not requeued_any:
                break

            drain_results = self.drain(
                python_bin=python_bin,
                resolver_fn=resolver_fn,
                run_tests=run_tests,
                test_cmd=test_cmd,
                test_timeout=test_timeout,
            )
            merged_in_round = sum(1 for r in drain_results if r.get("status") == "merged")
            total_recovered += merged_in_round
            if merged_in_round == 0:
                break

        final_st = self.board.get_integration_state(limit=200)
        if "unresolved_failed_agents" in final_st:
            remaining_failed = sorted(str(a) for a in (final_st.get("unresolved_failed_agents") or []))
        else:
            final_latest: dict[str, dict[str, Any]] = {}
            for row in final_st.get("recent_items") or []:
                aid = str(row.get("agent_id") or "").strip()
                if aid and aid not in final_latest:
                    final_latest[aid] = row
            remaining_failed = sorted(
                aid for aid, row in final_latest.items() if str(row.get("status") or "") == "failed"
            )
        return {
            "rounds": rounds_run,
            "attempted": total_attempted,
            "recovered": total_recovered,
            "remaining_failed": remaining_failed,
            "events": events,
        }
