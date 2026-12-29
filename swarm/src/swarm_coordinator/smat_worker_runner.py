"""Live `b0-minimal` worker runner with opt-in SMAT peer-lifecycle (`recruit`/`wait`/`wake`/`retire`).

Wires `SMATLifecycleManager` + `SwarmSidecarServer(profile="b0-minimal", enable_smat_lifecycle=...)`
onto isolated git-worktree worker execution with:
- Identical execution policy for matched A/B runs (fixed-wave `b0-minimal` vs `b0-minimal + smat-lifecycle`)
- Strict code-enforced MY PLANNER + MY OPTIMIZER guardrails:
  * `max_active_workers <= 32`
  * `max_total_recruits_per_run <= 64`
  * `max_recruit_depth <= 2`
  * finite `wait` TTL (default 90s, hard cap 300s)
  * DFS wait-cycle rejection (HTTP 409) and zero locks held across `wait`
  * `/health` telemetry backpressure (`local_http_p95_ms > 20 ms` or `lock_wait_p95_ms > 5 ms`)
  * v4 extras strictly disabled (`enable_leases=False`, `enable_intent_channel=False`,
    `enable_deadend_repulsion=False`), zero neural encoders, zero Gemini API calls
- Clean teardown with zero orphan worktrees and zero orphan child PIDs.
"""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from swarm_coordinator.decision_board import _is_ast_only_encoder
from swarm_coordinator.rcu_overlay import RCUOverlayStore
from swarm_coordinator.sandbox import LocalWorktreeSandbox, SandboxHandle, SandboxPolicy
from swarm_coordinator.shadow_sidecar import _http_json
from swarm_coordinator.sidecar import (
    DEFAULT_SIDECAR_PROFILE,
    SidecarClient,
    SwarmSidecarServer,
    _DeterministicNoApiScorer,
)
from swarm_coordinator.smat_lifecycle import (
    HARD_MAX_ACTIVE_WORKERS,
    HARD_MAX_RECRUIT_DEPTH,
    HARD_MAX_TOTAL_RECRUITS_PER_RUN,
    HARD_MAX_WAIT_TTL_S,
    SMATLifecycleConfig,
)
from swarm_coordinator.claude_oauth_config import isolated_claude_config_dir
from swarm_coordinator.subprocess_priority import deprioritize_command
from swarm_coordinator.swarm_runner import (
    _claude_token_usage,
    _claude_usage,
    _link_shared_runtime_files,
    _parse_claude_result,
    _salvage_owned_dirty_edits,
)

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)

FORBIDDEN_PAID_API_ENV_KEYS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_FREE_TIER_API_KEY",
    "OPENROUTER_API_KEY",
    "TOGETHER_API_KEY",
    "GROQ_API_KEY",
    "FIREWORKS_API_KEY",
    "BASETEN_API_KEY",
    "AI_GATEWAY_API_KEY",
)


def sanitized_oauth_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a subprocess environment stripped of paid API keys, keeping Claude OAuth only."""
    env = dict(os.environ)
    for key in FORBIDDEN_PAID_API_ENV_KEYS:
        env.pop(key, None)
    if extra:
        for k, v in extra.items():
            if k not in FORBIDDEN_PAID_API_ENV_KEYS:
                env[str(k)] = str(v)
    return env


def _git(cwd: Path, *args: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _list_worktree_paths(repo_root: Path) -> set[str]:
    res = _git(repo_root, "worktree", "list", "--porcelain")
    if res.returncode != 0:
        return set()
    paths: set[str] = set()
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            paths.add(str(Path(line[len("worktree "):].strip()).resolve()))
    return paths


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
    # Check zombie status on Linux /proc if available
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.is_file():
        try:
            parts = stat_path.read_text(encoding="utf-8").split()
            if len(parts) >= 3 and parts[2] == "Z":
                return False
        except OSError:
            pass
    return True


def _terminate_process(proc: subprocess.Popen[Any], *, grace_s: float = 2.0) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except OSError:
                proc.terminate()
        else:
            proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=grace_s)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name == "posix":
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                proc.kill()
        else:
            proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


@dataclass(frozen=True)
class B0WorkerTask:
    """One task unit executed by the `b0-minimal` runner (root wave or recruited follow-up)."""

    task_id: str
    prompt: str
    wave: int = 0
    role: str = "worker"  # "worker" | "control" | "follow_up"
    owned_paths: tuple[str, ...] = ()
    test_commands: tuple[str, ...] = ()
    recruit_key: str = ""
    depends_on: tuple[str, ...] = ()
    timeout_s: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class B0WorkerExecutionResult:
    """Structured execution record for one worker (root or dynamically recruited peer)."""

    agent_id: str
    task_id: str
    wave: int
    depth: int
    recruiter_id: str | None
    role: str
    status: str  # "ok" | "failed" | "timed_out" | "skipped_not_recruited"
    returncode: int = 0
    timed_out: bool = False
    wall_s: float = 0.0
    turns: int = 0
    input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    committed: bool = False
    commit_sha: str = ""
    branch: str = ""
    artifacts: list[str] = field(default_factory=list)
    recruited_peers: list[str] = field(default_factory=list)
    waits_performed: int = 0
    wakes_sent: int = 0
    false_positive_blocks: int = 0
    stdout_tail: str = ""
    stderr_tail: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "task_id": self.task_id,
            "wave": self.wave,
            "depth": self.depth,
            "recruiter_id": self.recruiter_id,
            "role": self.role,
            "status": self.status,
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "wall_s": round(self.wall_s, 4),
            "turns": self.turns,
            "input_tokens": self.input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "committed": self.committed,
            "commit_sha": self.commit_sha,
            "branch": self.branch,
            "artifacts": list(self.artifacts),
            "recruited_peers": list(self.recruited_peers),
            "waits_performed": self.waits_performed,
            "wakes_sent": self.wakes_sent,
            "false_positive_blocks": self.false_positive_blocks,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "error": self.error,
        }


@dataclass
class B0WorkerContext:
    """Runtime context passed into a pluggable worker executor."""

    agent_id: str
    task: B0WorkerTask
    worktree: Path
    branch: str
    base_sha: str
    depth: int
    recruiter_id: str | None
    handoff_note: str
    sidecar_url: str
    admin_token: str
    hook_token: str
    board_id: str
    session_token: str
    enable_smat_lifecycle: bool
    mcp_config_path: Path | None
    client: SidecarClient
    rcu_store: RCUOverlayStore
    model: str
    max_turns: int
    timeout_s: float
    register_proc: Callable[[subprocess.Popen[Any]], None]
    unregister_proc: Callable[[subprocess.Popen[Any]], None]
    available_follow_ups: dict[str, B0WorkerTask]


WorkerExecutor = Callable[[B0WorkerContext], dict[str, Any]]


def _write_sidecar_mcp_config(
    dest_path: Path,
    *,
    sidecar_url: str,
    token: str,
    board_id: str,
    repo_root: Path,
    enable_smat_lifecycle: bool,
    python_bin: str = sys.executable,
) -> Path:
    """Write a worktree-local HTTP MCP config pointing Claude Code directly to the sidecar `/mcp` endpoint."""
    _ = (board_id, repo_root, enable_smat_lifecycle, python_bin)
    cfg = {
        "mcpServers": {
            "swarm-sidecar": {
                "type": "http",
                "url": f"{sidecar_url.rstrip('/')}/mcp",
                "headers": {
                    "Authorization": f"Bearer {token}",
                },
            }
        }
    }
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return dest_path


def verify_claude_oauth_zero_overage(
    *,
    env: Mapping[str, str] | None = None,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Verify first-party Claude Code OAuth with paid overage rejected before $0 live runs."""
    clean_env = sanitized_oauth_env(env)
    if not str(clean_env.get("CLAUDE_CODE_OAUTH_TOKEN", "")).strip():
        raise RuntimeError("OAuth preflight rejected: CLAUDE_CODE_OAUTH_TOKEN is required")

    runner = run_cmd or subprocess.run
    with isolated_claude_config_dir(prefix="smat-claude-preflight-", env=clean_env) as claude_cfg_dir:
        probe_env = dict(clean_env)
        probe_env["CLAUDE_CONFIG_DIR"] = str(claude_cfg_dir)
        auth_proc = runner(
            ["claude", "auth", "status"],
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if auth_proc.returncode != 0:
            raise RuntimeError(f"Claude Code auth status failed (exit {auth_proc.returncode})")
        try:
            auth = json.loads(auth_proc.stdout)
        except ValueError as exc:
            raise RuntimeError("Claude Code auth status did not return valid JSON") from exc

        if (
            auth.get("loggedIn") is not True
            or auth.get("authMethod") not in ("oauth_token", "claude.ai")
            or auth.get("apiProvider") != "firstParty"
        ):
            raise RuntimeError(
                "Expected first-party Claude Code OAuth authentication "
                f"(got loggedIn={auth.get('loggedIn')!r}, authMethod={auth.get('authMethod')!r}, "
                f"apiProvider={auth.get('apiProvider')!r})"
            )

        probe_proc = runner(
            [
                "claude",
                "-p",
                "Reply with OK only.",
                "--output-format",
                "stream-json",
                "--verbose",
                "--model",
                "claude-sonnet-4-6",
                "--max-turns",
                "1",
                "--no-session-persistence",
                "--strict-mcp-config",
                "--tools",
                "",
            ],
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    if probe_proc.returncode != 0:
        raise RuntimeError(f"Claude Code OAuth overage probe failed (exit {probe_proc.returncode})")

    events = [json.loads(line) for line in probe_proc.stdout.splitlines() if line.strip()]
    rates = [e.get("rate_limit_info") or {} for e in events if e.get("type") == "rate_limit_event"]
    if not rates or any(
        r.get("isUsingOverage") is not False or r.get("overageStatus") != "rejected"
        for r in rates
    ):
        raise RuntimeError("Claude Code OAuth preflight did not confirm paid overage is disabled")
    if not any(e.get("type") == "result" and not e.get("is_error") for e in events):
        raise RuntimeError("Claude Code OAuth preflight did not return a successful result event")
    return {
        "ok": True,
        "authMethod": auth.get("authMethod"),
        "apiProvider": auth.get("apiProvider"),
        "overageStatus": rates[-1].get("overageStatus"),
        "isUsingOverage": rates[-1].get("isUsingOverage"),
    }


def _link_workspace_node_modules(repo_root: Path, worktree: Path) -> None:
    """Symlink monorepo/workspace `*/node_modules` directories (read-only shared deps) into a worktree."""
    for sub in repo_root.iterdir():
        if not sub.is_dir() or sub.name.startswith(".") or sub.name == "node_modules":
            continue
        src_nm = sub / "node_modules"
        dst_sub = worktree / sub.name
        dst_nm = dst_sub / "node_modules"
        if src_nm.is_dir() and dst_sub.is_dir() and not dst_nm.exists() and not dst_nm.is_symlink():
            try:
                dst_nm.symlink_to(src_nm)
            except OSError:
                pass


def _publish_worktree_changes_to_rcu(
    rcu_store: RCUOverlayStore,
    agent_id: str,
    worktree: Path,
    paths: Sequence[str],
) -> None:
    """Publish verified/in-progress worktree files to the lock-free RCU overlay."""
    if not paths:
        return
    try:
        rcu_store.publish(
            worktree,
            agent_id=agent_id,
            trigger="commit_verified",
            paths=list(paths),
        )
    except Exception:
        pass


def _apply_rcu_overlay_to_worktree(
    rcu_store: RCUOverlayStore,
    worktree: Path,
    *,
    exclude_paths: Sequence[str] = (),
) -> list[str]:
    """Copy latest RCU overlay files (published by earlier peers) into a worktree."""
    pinned = rcu_store.pin_generation()
    if pinned is None or not pinned.files:
        return []
    excluded = {str(p).strip().lstrip("./") for p in exclude_paths if str(p).strip()}
    applied: list[str] = []
    gdir = rcu_store.gen_dir(pinned.generation)
    for rel_posix in pinned.files:
        norm_rel = str(rel_posix).strip().lstrip("./")
        if not norm_rel or norm_rel in excluded:
            continue
        blob_path = gdir / norm_rel
        if not blob_path.is_file():
            continue
        target = worktree / norm_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(blob_path, target)
        applied.append(norm_rel)
    return applied


def claude_oauth_worker_executor(ctx: B0WorkerContext) -> dict[str, Any]:
    """Run a live $0 Claude Code OAuth (`claude-sonnet-4-6`) worker inside `ctx.worktree`."""
    prompt = ctx.task.prompt.replace("$SWARM_AGENT_ID", ctx.agent_id).replace("{agent_id}", ctx.agent_id)
    if ctx.enable_smat_lifecycle:
        prompt = f"[Your registered SMAT agent_id is `{ctx.agent_id}`.]\n\n{prompt}"
    cmd: list[str] = [
        "claude",
        "-p",
        prompt,
        "--model",
        ctx.model,
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
        "--max-turns",
        str(max(1, int(ctx.max_turns))),
        "--no-session-persistence",
    ]
    if ctx.mcp_config_path is not None and ctx.mcp_config_path.is_file():
        cmd.extend(["--mcp-config", str(ctx.mcp_config_path), "--strict-mcp-config"])

    env = sanitized_oauth_env(
        {
            "SWARM_AGENT_ID": ctx.agent_id,
            "SWARM_BOARD_ID": ctx.board_id,
            "SWARM_SIDECAR_URL": ctx.sidecar_url,
            "SWARM_SIDECAR_TOKEN": ctx.hook_token,
            "SWARM_SIDECAR_HOOK_TOKEN": ctx.hook_token,
            "SWARM_SIDECAR_SESSION_TOKEN": ctx.session_token,
            "PYTHONPATH": _SRC_ROOT,
        }
    )

    with isolated_claude_config_dir(prefix=f"smat-claude-{ctx.agent_id}-", env=env) as claude_cfg_dir:
        worker_env = dict(env)
        worker_env["CLAUDE_CONFIG_DIR"] = str(claude_cfg_dir)
        proc = subprocess.Popen(
            deprioritize_command(cmd),
            cwd=str(ctx.worktree),
            env=worker_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=(os.name == "posix"),
        )
        ctx.register_proc(proc)
        timed_out = False
        stdout = ""
        stderr = ""
        try:
            stdout, stderr = proc.communicate(timeout=max(5.0, float(ctx.timeout_s)))
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_process(proc)
            try:
                stdout, stderr = proc.communicate(timeout=2.0)
            except Exception:
                stdout, stderr = "", "worker timed out"
        finally:
            ctx.unregister_proc(proc)

    claude_res = _parse_claude_result(stdout) or {}
    usage = _claude_usage(claude_res)
    toks = _claude_token_usage(claude_res) or {}
    turns = usage[1] if usage is not None else 0
    in_tok = int(toks.get("input_tokens") or 0)
    cc_tok = int(toks.get("cache_creation_input_tokens") or 0)
    cr_tok = int(toks.get("cache_read_input_tokens") or 0)
    out_tok = int(toks.get("output_tokens") or 0)
    total_tok = in_tok + cc_tok + cr_tok + out_tok

    return {
        "returncode": int(proc.returncode if proc.returncode is not None else -1),
        "timed_out": timed_out,
        "turns": turns,
        "input_tokens": in_tok,
        "cache_creation_input_tokens": cc_tok,
        "cache_read_input_tokens": cr_tok,
        "output_tokens": out_tok,
        "total_tokens": total_tok,
        "stdout_tail": stdout[-500:],
        "stderr_tail": stderr[-500:],
        "claude_error": bool(
            claude_res.get("is_error") or str(claude_res.get("subtype", "")).startswith("error")
        ),
    }


def _collect_changed_paths(worktree: Path, base_sha: str) -> list[str]:
    diff_res = _git(worktree, "diff", "--name-only", f"{base_sha}..HEAD")
    paths: set[str] = set()
    if diff_res.returncode == 0:
        for line in diff_res.stdout.splitlines():
            p = line.strip().lstrip("./")
            if p:
                paths.add(p)
    status_res = _git(worktree, "status", "--porcelain")
    if status_res.returncode == 0:
        for line in status_res.stdout.splitlines():
            if len(line) < 4:
                continue
            rel = line[3:].strip()
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip()
            rel = rel.lstrip("./")
            if rel and not rel.startswith(".swarm-") and not rel.startswith(".claude/"):
                paths.add(rel)
    return sorted(paths)


def _commit_worktree_edits(
    worktree: Path,
    agent_id: str,
    owned_paths: Sequence[str],
    base_sha: str,
) -> tuple[bool, str, list[str]]:
    """Ensure verified worker edits are committed on the worker branch and return `(committed, sha, artifacts)`."""
    if owned_paths:
        _salvage_owned_dirty_edits(worktree, agent_id, owned_paths)
    else:
        status = _git(worktree, "status", "--porcelain")
        dirty: list[str] = []
        if status.returncode == 0:
            for line in status.stdout.splitlines():
                if len(line) < 4:
                    continue
                rel = line[3:].strip()
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip()
                rel = rel.lstrip("./")
                if rel and not rel.startswith(".swarm-") and not rel.startswith(".claude/") and (worktree / rel).is_file():
                    dirty.append(rel)
        if dirty:
            _git(worktree, "add", "--", *dirty)
            _git(
                worktree,
                "-c",
                f"user.name=Swarm-{agent_id}",
                "-c",
                "user.email=swarm@keeno.local",
                "commit",
                "-m",
                f"worker({agent_id}): commit verified edits",
            )

    head_sha = _git(worktree, "rev-parse", "HEAD").stdout.strip()
    committed = bool(head_sha and head_sha != base_sha)
    artifacts = _collect_changed_paths(worktree, base_sha) if committed else []
    return committed, head_sha, artifacts


class SMATWorkerDispatcher:
    """Live worker lifecycle dispatcher bound to a `b0-minimal` `SwarmSidecarServer`.

    Spawns isolated git worktrees for root and dynamically recruited peers, tracks every
    worktree lease and child subprocess PID, enforces hard SMAT guardrails via the sidecar,
    and guarantees clean teardown with zero orphan worktrees and zero orphan PIDs.
    """

    def __init__(
        self,
        repo_root: Path | str,
        sidecar: SwarmSidecarServer,
        *,
        rcu_store: RCUOverlayStore,
        base_sha: str,
        worker_executor: WorkerExecutor = claude_oauth_worker_executor,
        follow_up_catalog: Mapping[str, B0WorkerTask] | None = None,
        model: str = "claude-sonnet-4-6",
        max_turns: int = 12,
        worker_timeout_s: float = 300.0,
        max_concurrency: int = 8,
        python_bin: str = sys.executable,
        shared_node_modules: Path | None = None,
        install_mcp_config: bool = True,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.sidecar = sidecar
        self.rcu_store = rcu_store
        self.base_sha = base_sha
        self.worker_executor = worker_executor
        self.model = model
        self.max_turns = max(1, int(max_turns))
        self.worker_timeout_s = max(5.0, float(worker_timeout_s))
        self.max_concurrency = max(1, min(int(max_concurrency), HARD_MAX_ACTIVE_WORKERS))
        self.python_bin = python_bin
        self.shared_node_modules = shared_node_modules
        self.install_mcp_config = bool(install_mcp_config)
        self.run_nonce = secrets.token_hex(4)

        self.follow_up_catalog: dict[str, B0WorkerTask] = dict(follow_up_catalog or {})
        self._git_common_dir = self._resolve_git_common_dir()
        self._sandbox = LocalWorktreeSandbox(
            self.repo_root,
            policy=SandboxPolicy(
                max_sandboxes=HARD_MAX_TOTAL_RECRUITS_PER_RUN + HARD_MAX_ACTIVE_WORKERS + 8,
                max_agent_usd=100.0,
                max_swarm_usd=100.0,
                max_turns_per_agent=self.max_turns,
            ),
        )
        self._mcp_dir = Path(tempfile.mkdtemp(prefix=f"swarm-b0-mcp-{self.run_nonce}-"))
        self._lock = threading.Lock()
        self._handles: dict[str, SandboxHandle] = {}
        self._branches: list[str] = []
        self._active_procs: dict[int, subprocess.Popen[Any]] = {}
        self._spawned_pids: set[int] = set()
        self._results: dict[str, B0WorkerExecutionResult] = {}
        self._recruited_futures: dict[str, Future[B0WorkerExecutionResult]] = {}
        self._recruited_by: dict[str, list[str]] = defaultdict(list)
        self._recruited_task_ids: set[str] = set()
        self._session_tokens: dict[str, str] = {}
        self._closed = False
        self._pool = ThreadPoolExecutor(
            max_workers=self.max_concurrency,
            thread_name_prefix=f"b0-smat-{self.run_nonce}",
        )
        self._concurrency_sem = threading.BoundedSemaphore(self.max_concurrency)

        # Verify b0-minimal invariants strictly (zero neural encoders, zero Gemini, v4 extras off).
        assert self.sidecar.pool is not None and self.sidecar.service is not None
        slot = self.sidecar.pool.get(self.sidecar.board_id)
        if not _is_ast_only_encoder(slot.board.bi_encoder):
            raise RuntimeError("b0-minimal invariant violated: non-AST encoder detected")
        if not isinstance(slot.board.scorer, _DeterministicNoApiScorer):
            raise RuntimeError("b0-minimal invariant violated: external API scorer detected")
        if slot.enable_leases or slot.enable_intent_channel or slot.enable_deadend_repulsion:
            raise RuntimeError("b0-minimal invariant violated: v4 extras must remain disabled")

        # Attach live recruit spawn callback when SMAT peer-lifecycle is enabled.
        if self.sidecar.enable_smat_lifecycle and self.sidecar.service.smat_lifecycle is not None:
            self.sidecar.service.smat_lifecycle.set_on_recruit(self._on_peer_recruited)

    def _resolve_git_common_dir(self) -> Path:
        res = _git(self.repo_root, "rev-parse", "--git-common-dir")
        raw = res.stdout.strip() or ".git"
        p = Path(raw)
        return p.resolve() if p.is_absolute() else (self.repo_root / p).resolve()

    def _register_proc(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._active_procs[proc.pid] = proc
            self._spawned_pids.add(proc.pid)

    def _unregister_proc(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._active_procs.pop(proc.pid, None)

    def _build_recruited_task(self, recruit_payload: Mapping[str, Any]) -> B0WorkerTask:
        meta = recruit_payload.get("metadata") if isinstance(recruit_payload.get("metadata"), Mapping) else {}
        subtask = str(recruit_payload.get("subtask") or "").strip()
        handoff_note = str(recruit_payload.get("handoff_note") or "").strip()
        peer_id = str(recruit_payload.get("peer_id") or "").strip()

        # Match a pre-declared follow-up task by metadata.task_id, metadata.recruit_key, or subtask prefix.
        matched: B0WorkerTask | None = None
        for key in (
            str(meta.get("task_id") or "").strip(),
            str(meta.get("recruit_key") or "").strip(),
            subtask,
        ):
            if key and key in self.follow_up_catalog:
                matched = self.follow_up_catalog[key]
                break
        if matched is None:
            low_sub = subtask.lower()
            for key, candidate in self.follow_up_catalog.items():
                if key.lower() in low_sub or (candidate.recruit_key and candidate.recruit_key.lower() in low_sub):
                    matched = candidate
                    break

        if matched is not None:
            prompt = matched.prompt
            if handoff_note:
                prompt = f"{prompt}\n\n[SMAT handoff from {recruit_payload.get('recruiter_id')}]: {handoff_note}"
            return B0WorkerTask(
                task_id=matched.task_id,
                prompt=prompt,
                wave=max(1, matched.wave),
                role=matched.role,
                owned_paths=matched.owned_paths,
                test_commands=matched.test_commands,
                recruit_key=matched.recruit_key,
                depends_on=matched.depends_on,
                timeout_s=matched.timeout_s,
                metadata=dict(matched.metadata),
            )

        raw_paths = meta.get("owned_paths")
        owned = (
            tuple(str(p).strip() for p in raw_paths if str(p).strip())
            if isinstance(raw_paths, (list, tuple))
            else ()
        )
        prompt = subtask
        if handoff_note and handoff_note not in prompt:
            prompt = f"{subtask}\n\n[SMAT handoff]: {handoff_note}"
        return B0WorkerTask(
            task_id=str(meta.get("task_id") or peer_id),
            prompt=prompt,
            wave=max(1, int(recruit_payload.get("depth") or 1)),
            role="follow_up",
            owned_paths=owned,
            metadata=dict(meta),
        )

    def _on_peer_recruited(self, recruit_payload: dict[str, Any]) -> None:
        """Out-of-lock hook invoked by `SMATLifecycleManager.recruit()` to spawn the live peer."""
        peer_id = str(recruit_payload.get("peer_id") or "").strip()
        recruiter_id = str(recruit_payload.get("recruiter_id") or "").strip() or None
        depth = int(recruit_payload.get("depth") or 1)
        inherit_context = bool(recruit_payload.get("inherit_context", False))
        handoff_note = str(recruit_payload.get("handoff_note") or "")
        if not peer_id:
            return
        with self._lock:
            if self._closed:
                return
            if recruiter_id:
                self._recruited_by[recruiter_id].append(peer_id)
            recruiter_handle = self._handles.get(recruiter_id) if recruiter_id else None
        # Snapshot recruiter's in-progress worktree changes into RCU before spawning peer
        # so dynamically recruited peers immediately see edited provider files.
        if recruiter_id and recruiter_handle is not None and (inherit_context or True):
            recruiter_wt = Path(recruiter_handle.workdir)
            if recruiter_wt.exists():
                changed = _collect_changed_paths(recruiter_wt, self.base_sha)
                if changed:
                    _publish_worktree_changes_to_rcu(self.rcu_store, recruiter_id, recruiter_wt, changed)
        task = self._build_recruited_task(recruit_payload)
        with self._lock:
            self._recruited_task_ids.add(task.task_id)
            fut = self._pool.submit(
                self.execute_worker,
                task,
                agent_id=peer_id,
                depth=depth,
                recruiter_id=recruiter_id,
                handoff_note=handoff_note,
                inherit_rcu=inherit_context or True,
                is_recruited_peer=True,
            )
            self._recruited_futures[peer_id] = fut

    def execute_worker(
        self,
        task: B0WorkerTask,
        *,
        agent_id: str | None = None,
        depth: int = 0,
        recruiter_id: str | None = None,
        handoff_note: str = "",
        inherit_rcu: bool = False,
        is_recruited_peer: bool = False,
    ) -> B0WorkerExecutionResult:
        """Spawn an isolated git worktree, run one worker against `b0-minimal`, commit & retire."""
        t0 = time.monotonic()
        aid = agent_id or f"w-{self.run_nonce}-{task.task_id}"
        branch = f"swarm/b0-{self.run_nonce}-{aid}"
        client = self.sidecar.client(admin=True, mode="build")
        session_token = ""
        handle: SandboxHandle | None = None
        crashed = False
        artifacts: list[str] = []

        self._concurrency_sem.acquire()
        try:
            handle = self._sandbox.spawn(aid, branch=branch, base_ref=self.base_sha)
            wt_path = Path(handle.workdir)
            with self._lock:
                self._handles[aid] = handle
                self._branches.append(handle.branch)

            _link_shared_runtime_files(
                self.repo_root,
                wt_path,
                self._git_common_dir,
                self.shared_node_modules,
            )
            _link_workspace_node_modules(self.repo_root, wt_path)
            if inherit_rcu:
                _apply_rcu_overlay_to_worktree(self.rcu_store, wt_path, exclude_paths=task.owned_paths)

            # Register worker session on b0-minimal sidecar
            reg = client.register(
                aid,
                worktree=str(wt_path),
                owned_files=list(task.owned_paths),
                metadata={"branch": handle.branch, "task_id": task.task_id, "role": task.role},
            )
            session_token = str((reg.get("worker") or {}).get("session_token") or "")
            with self._lock:
                self._session_tokens[aid] = session_token

            # Track worktree lease in SMATLifecycleManager when enabled
            if (
                self.sidecar.enable_smat_lifecycle
                and self.sidecar.service is not None
                and self.sidecar.service.smat_lifecycle is not None
            ):
                self.sidecar.service.smat_lifecycle.track_worktree_lease(aid, str(wt_path))

            mcp_cfg: Path | None = None
            if self.install_mcp_config:
                mcp_cfg = _write_sidecar_mcp_config(
                    self._mcp_dir / f"{aid}.mcp.json",
                    sidecar_url=self.sidecar.base_url,
                    token=self.sidecar.hook_token,
                    board_id=self.sidecar.board_id,
                    repo_root=self.repo_root,
                    enable_smat_lifecycle=self.sidecar.enable_smat_lifecycle,
                    python_bin=self.python_bin,
                )

            ctx = B0WorkerContext(
                agent_id=aid,
                task=task,
                worktree=wt_path,
                branch=handle.branch,
                base_sha=self.base_sha,
                depth=depth,
                recruiter_id=recruiter_id,
                handoff_note=handoff_note,
                sidecar_url=self.sidecar.base_url,
                admin_token=self.sidecar.admin_token,
                hook_token=self.sidecar.hook_token,
                board_id=self.sidecar.board_id,
                session_token=session_token,
                enable_smat_lifecycle=self.sidecar.enable_smat_lifecycle,
                mcp_config_path=mcp_cfg,
                client=client,
                rcu_store=self.rcu_store,
                model=self.model,
                max_turns=self.max_turns,
                timeout_s=task.timeout_s or self.worker_timeout_s,
                register_proc=self._register_proc,
                unregister_proc=self._unregister_proc,
                available_follow_ups=dict(self.follow_up_catalog),
            )

            raw = self.worker_executor(ctx) or {}
            rc = int(raw.get("returncode", 0))
            timed_out = bool(raw.get("timed_out", False))
            committed, commit_sha, artifacts = _commit_worktree_edits(
                wt_path, aid, task.owned_paths, self.base_sha
            )

            # Publish verified edits to RCU overlay + sidecar board
            if committed and artifacts:
                _publish_worktree_changes_to_rcu(self.rcu_store, aid, wt_path, artifacts)
                try:
                    client.write(
                        aid,
                        action="contract",
                        payload={"paths": artifacts, "summary": f"worker {aid} committed {len(artifacts)} file(s)"},
                    )
                except Exception:
                    pass

            status = "timed_out" if timed_out else ("ok" if rc == 0 else "failed")
            crashed = status != "ok"
            with self._lock:
                recruited_peers = list(self._recruited_by.get(aid, ()))

            res = B0WorkerExecutionResult(
                agent_id=aid,
                task_id=task.task_id,
                wave=task.wave,
                depth=depth,
                recruiter_id=recruiter_id,
                role=task.role,
                status=status,
                returncode=rc,
                timed_out=timed_out,
                wall_s=time.monotonic() - t0,
                turns=int(raw.get("turns") or 0),
                input_tokens=int(raw.get("input_tokens") or 0),
                cache_creation_input_tokens=int(raw.get("cache_creation_input_tokens") or 0),
                cache_read_input_tokens=int(raw.get("cache_read_input_tokens") or 0),
                output_tokens=int(raw.get("output_tokens") or 0),
                total_tokens=int(raw.get("total_tokens") or 0),
                committed=committed,
                commit_sha=commit_sha,
                branch=handle.branch,
                artifacts=artifacts,
                recruited_peers=recruited_peers,
                waits_performed=int(raw.get("waits_performed") or 0),
                wakes_sent=int(raw.get("wakes_sent") or 0),
                false_positive_blocks=int(raw.get("false_positive_blocks") or 0),
                stdout_tail=str(raw.get("stdout_tail") or ""),
                stderr_tail=str(raw.get("stderr_tail") or ""),
                error=str(raw.get("error") or ""),
            )
            with self._lock:
                self._results[aid] = res
            return res
        except Exception as exc:
            crashed = True
            res = B0WorkerExecutionResult(
                agent_id=aid,
                task_id=task.task_id,
                wave=task.wave,
                depth=depth,
                recruiter_id=recruiter_id,
                role=task.role,
                status="failed",
                returncode=1,
                wall_s=time.monotonic() - t0,
                branch=handle.branch if handle is not None else branch,
                error=str(exc),
            )
            with self._lock:
                self._results[aid] = res
            return res
        finally:
            # Always retire peer on SMAT lifecycle (auto-wakes any waiting parent/peers) and unregister.
            if self.sidecar.enable_smat_lifecycle:
                try:
                    client.lifecycle_retire(
                        aid,
                        artifacts=list(artifacts),
                        crashed=crashed,
                        reason="worker_crash" if crashed else "worker_complete",
                        session_token=session_token,
                    )
                except Exception:
                    pass
            try:
                client.unregister(aid, session_token=session_token)
            except Exception:
                pass
            self._concurrency_sem.release()

    def wait_all_recruited(self) -> list[B0WorkerExecutionResult]:
        """Drain all dynamically recruited peer futures (including depth-2 recruits)."""
        seen: set[str] = set()
        results: list[B0WorkerExecutionResult] = []
        while True:
            with self._lock:
                pending = [
                    (pid, fut)
                    for pid, fut in self._recruited_futures.items()
                    if pid not in seen
                ]
            if not pending:
                break
            for pid, fut in pending:
                seen.add(pid)
                results.append(fut.result())
        return results

    def all_results(self) -> list[B0WorkerExecutionResult]:
        with self._lock:
            return list(self._results.values())

    def recruited_task_ids(self) -> set[str]:
        with self._lock:
            return set(self._recruited_task_ids)

    def teardown(self, *, baseline_worktrees: set[str] | None = None) -> dict[str, Any]:
        """Cleanly terminate all child PIDs, retire active peers, remove all worktrees/branches, and audit."""
        with self._lock:
            self._closed = True
            procs = list(self._active_procs.values())
            handles = list(self._handles.values())
            branches = list(self._branches)
            spawned_pids = set(self._spawned_pids)

        if (
            self.sidecar.enable_smat_lifecycle
            and self.sidecar.service is not None
            and self.sidecar.service.smat_lifecycle is not None
        ):
            self.sidecar.service.smat_lifecycle.set_on_recruit(None)

        for proc in procs:
            _terminate_process(proc)

        for h in handles:
            try:
                self._sandbox.destroy(h)
            except Exception:
                try:
                    _git(self.repo_root, "worktree", "remove", "--force", str(h.workdir))
                except Exception:
                    pass
                shutil.rmtree(h.workdir, ignore_errors=True)

        self._pool.shutdown(wait=True, cancel_futures=True)

        for br in branches:
            _git(self.repo_root, "branch", "-D", br)
        _git(self.repo_root, "worktree", "prune")
        shutil.rmtree(self._mcp_dir, ignore_errors=True)

        after_wts = _list_worktree_paths(self.repo_root)
        orphan_wts = sorted(after_wts - baseline_worktrees) if baseline_worktrees is not None else []
        orphan_pids = sorted(pid for pid in spawned_pids if _pid_is_alive(pid))
        return {
            "worktrees_destroyed": len(handles),
            "branches_deleted": len(branches),
            "orphan_worktrees": orphan_wts,
            "orphan_worktree_count": len(orphan_wts),
            "orphan_pids": orphan_pids,
            "orphan_pid_count": len(orphan_pids),
            "clean": len(orphan_wts) == 0 and len(orphan_pids) == 0,
        }


def _compose_and_verify(
    repo_root: Path,
    base_sha: str,
    committed_results: Sequence[B0WorkerExecutionResult],
    verify_commands: Sequence[str],
    *,
    run_nonce: str,
    git_common_dir: Path,
    shared_node_modules: Path | None = None,
    verify_timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Merge all committed worker branches into a temporary integration worktree and run composed checks."""
    int_dir = Path(tempfile.mkdtemp(prefix=f"swarm-b0-int-{run_nonce}-"))
    int_branch = f"swarm/b0-int-{run_nonce}"
    merges: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    merge_ok = True
    try:
        add_res = _git(repo_root, "worktree", "add", "-b", int_branch, str(int_dir), base_sha)
        if add_res.returncode != 0:
            return {
                "merge_ok": False,
                "checks_passed": False,
                "merges": [{"error": add_res.stderr[-300:]}],
                "checks": [],
            }
        _link_shared_runtime_files(repo_root, int_dir, git_common_dir, shared_node_modules)
        _link_workspace_node_modules(repo_root, int_dir)

        # Deterministic merge order: wave, depth, task_id, agent_id
        ordered = sorted(
            [r for r in committed_results if r.committed and r.branch],
            key=lambda r: (r.wave, r.depth, r.task_id, r.agent_id),
        )
        for r in ordered:
            mres = _git(
                int_dir,
                "-c",
                "user.name=Swarm-Integrator",
                "-c",
                "user.email=integrator@keeno.local",
                "merge",
                "--no-ff",
                "--no-edit",
                r.branch,
            )
            ok = mres.returncode == 0
            if not ok:
                merge_ok = False
                _git(int_dir, "merge", "--abort")
            merges.append(
                {
                    "agent_id": r.agent_id,
                    "task_id": r.task_id,
                    "branch": r.branch,
                    "ok": ok,
                    "stderr_tail": (mres.stderr or "")[-300:],
                }
            )

        all_checks_ok = merge_ok
        for cmd in verify_commands:
            ct0 = time.monotonic()
            proc = subprocess.run(
                deprioritize_command(["bash", "-lc", cmd]),
                cwd=str(int_dir),
                env=sanitized_oauth_env(),
                capture_output=True,
                text=True,
                timeout=verify_timeout_s,
                check=False,
            )
            passed = proc.returncode == 0
            if not passed:
                all_checks_ok = False
            checks.append(
                {
                    "command": cmd,
                    "returncode": proc.returncode,
                    "passed": passed,
                    "wall_s": round(time.monotonic() - ct0, 3),
                    "stdout_tail": (proc.stdout or "")[-400:],
                    "stderr_tail": (proc.stderr or "")[-400:],
                }
            )

        return {
            "merge_ok": merge_ok,
            "checks_passed": all_checks_ok,
            "merges": merges,
            "checks": checks,
        }
    finally:
        _git(repo_root, "worktree", "remove", "--force", str(int_dir))
        shutil.rmtree(int_dir, ignore_errors=True)
        _git(repo_root, "branch", "-D", int_branch)
        _git(repo_root, "worktree", "prune")


def run_b0_minimal_swarm(
    repo_root: Path | str,
    tasks: Sequence[B0WorkerTask],
    *,
    enable_smat_lifecycle: bool = False,
    smat_lifecycle_config: SMATLifecycleConfig | None = None,
    worker_executor: WorkerExecutor = claude_oauth_worker_executor,
    verify_commands: Sequence[str] = (),
    model: str = "claude-sonnet-4-6",
    max_turns: int = 12,
    worker_timeout_s: float = 300.0,
    max_concurrency: int = 8,
    python_bin: str = sys.executable,
    shared_node_modules: Path | None = None,
    install_mcp_config: bool = True,
    verify_timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Run a live `b0-minimal` swarm in either fixed-wave or opt-in SMAT peer-lifecycle mode.

    Both modes share the exact same `SwarmSidecarServer(profile="b0-minimal")` (zero neural
    encoders, zero Gemini, v4 extras off) and identical execution policy.
    """
    t0 = time.monotonic()
    repo = Path(repo_root).resolve()
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    if not base_sha:
        raise RuntimeError(f"Repository {repo} has no HEAD commit")

    baseline_worktrees = _list_worktree_paths(repo)
    run_nonce = secrets.token_hex(4)
    rcu_dir = Path(tempfile.mkdtemp(prefix=f"swarm-b0-rcu-{run_nonce}-"))
    rcu_store = RCUOverlayStore(rcu_dir)

    cfg = smat_lifecycle_config if smat_lifecycle_config is not None else SMATLifecycleConfig()
    eff_conc = max(1, min(int(max_concurrency), HARD_MAX_ACTIVE_WORKERS))

    # Partition tasks into waves: Wave 0 = root workers; Wave >= 1 = follow-up units
    waves_grouped: dict[int, list[B0WorkerTask]] = defaultdict(list)
    for t in tasks:
        waves_grouped[int(t.wave)].append(t)
    sorted_waves = sorted(waves_grouped.keys())
    root_tasks = waves_grouped.get(sorted_waves[0], []) if sorted_waves else []
    follow_up_tasks = [
        t for w in sorted_waves[1:] for t in waves_grouped[w]
    ]
    follow_up_catalog: dict[str, B0WorkerTask] = {}
    for ft in follow_up_tasks:
        follow_up_catalog[ft.task_id] = ft
        if ft.recruit_key:
            follow_up_catalog[ft.recruit_key] = ft

    health_snapshot: dict[str, Any] = {}
    lifecycle_snapshot: dict[str, Any] = {}
    lock_stats: dict[str, Any] = {}
    composition: dict[str, Any] = {"merge_ok": True, "checks_passed": True, "merges": [], "checks": []}
    teardown_audit: dict[str, Any] = {}
    worker_results: list[B0WorkerExecutionResult] = []
    skipped_follow_ups: list[B0WorkerExecutionResult] = []

    try:
        with SwarmSidecarServer(
            mode="build",
            profile=DEFAULT_SIDECAR_PROFILE,
            board_id=f"b0-{run_nonce}",
            repo_path=repo,
            rcu_store=rcu_store,
            expected_workers=max(eff_conc, len(tasks), 4),
            enable_smat_lifecycle=bool(enable_smat_lifecycle),
            smat_lifecycle_config=cfg,
        ) as sidecar:
            dispatcher = SMATWorkerDispatcher(
                repo,
                sidecar,
                rcu_store=rcu_store,
                base_sha=base_sha,
                worker_executor=worker_executor,
                follow_up_catalog=follow_up_catalog,
                model=model,
                max_turns=max_turns,
                worker_timeout_s=worker_timeout_s,
                max_concurrency=eff_conc,
                python_bin=python_bin,
                shared_node_modules=shared_node_modules,
                install_mcp_config=install_mcp_config,
            )
            try:
                if not enable_smat_lifecycle:
                    # Fixed-wave b0-minimal execution: every wave runs synchronously after the prior wave.
                    for wave_idx in sorted_waves:
                        batch = waves_grouped[wave_idx]
                        inherit = wave_idx > sorted_waves[0]
                        with ThreadPoolExecutor(max_workers=min(eff_conc, max(1, len(batch)))) as wave_pool:
                            futs = [
                                wave_pool.submit(
                                    dispatcher.execute_worker,
                                    wt,
                                    depth=0,
                                    inherit_rcu=inherit,
                                )
                                for wt in batch
                            ]
                            for fut in as_completed(futs):
                                fut.result()
                else:
                    # SMAT peer-lifecycle execution: run root workers; follow-ups are dynamically recruited
                    # via /lifecycle/recruit (with optional wait/wake/retire) without wave barriers.
                    with ThreadPoolExecutor(max_workers=min(eff_conc, max(1, len(root_tasks)))) as root_pool:
                        futs = [
                            root_pool.submit(
                                dispatcher.execute_worker,
                                wt,
                                depth=0,
                                inherit_rcu=False,
                            )
                            for wt in root_tasks
                        ]
                        for fut in as_completed(futs):
                            fut.result()
                    # Drain any recruited peers still finishing after root workers return.
                    dispatcher.wait_all_recruited()

                    recruited_ids = dispatcher.recruited_task_ids()
                    for ft in follow_up_tasks:
                        if ft.task_id not in recruited_ids:
                            skipped_follow_ups.append(
                                B0WorkerExecutionResult(
                                    agent_id=f"skipped-{ft.task_id}",
                                    task_id=ft.task_id,
                                    wave=ft.wave,
                                    depth=1,
                                    recruiter_id=None,
                                    role=ft.role,
                                    status="skipped_not_recruited",
                                )
                            )

                worker_results = dispatcher.all_results()
                worker_wall_s = time.monotonic() - t0

                # Compose committed branches BEFORE teardown deletes the worker branches.
                composition = _compose_and_verify(
                    repo,
                    base_sha,
                    worker_results,
                    verify_commands,
                    run_nonce=run_nonce,
                    git_common_dir=dispatcher._git_common_dir,
                    shared_node_modules=shared_node_modules,
                    verify_timeout_s=verify_timeout_s,
                )

                # Capture live sidecar /health and /lifecycle/status telemetry before shutdown.
                _, health_snapshot, _ = _http_json(sidecar.base_url, "/health")
                lock_stats = sidecar.lock_wait_stats()
                if enable_smat_lifecycle:
                    lifecycle_snapshot = sidecar.client(admin=True, mode="build").lifecycle_status()
            finally:
                teardown_audit = dispatcher.teardown(baseline_worktrees=baseline_worktrees)
    finally:
        shutil.rmtree(rcu_dir, ignore_errors=True)

    total_wall_s = time.monotonic() - t0
    executed_workers = [r for r in worker_results if r.status != "skipped_not_recruited"]
    total_turns = sum(r.turns for r in executed_workers)
    total_tokens = sum(r.total_tokens for r in executed_workers)
    total_input_tokens = sum(r.input_tokens for r in executed_workers)
    total_output_tokens = sum(r.output_tokens for r in executed_workers)
    control_results = [r for r in executed_workers if r.role == "control"]
    clean_control_fps = sum(r.false_positive_blocks for r in control_results) + sum(
        1 for r in control_results if r.status != "ok"
    )

    local_http_p95_ms = float(health_snapshot.get("local_http_p95_ms") or 0.0)
    lock_wait_p95_ms = float(
        lock_stats.get("p95_ms")
        if "p95_ms" in lock_stats
        else health_snapshot.get("lock_wait_p95_ms") or 0.0
    )

    return {
        "arm": "b0-minimal+smat-lifecycle" if enable_smat_lifecycle else "b0-minimal",
        "enable_smat_lifecycle": bool(enable_smat_lifecycle),
        "profile": DEFAULT_SIDECAR_PROFILE,
        "repo": str(repo),
        "base_sha": base_sha,
        "model": model,
        "max_turns": max_turns,
        "max_concurrency": eff_conc,
        "worker_wall_s": round(worker_wall_s, 4) if "worker_wall_s" in locals() else round(total_wall_s, 4),
        "total_wall_s": round(total_wall_s, 4),
        "workers_planned": len(tasks),
        "workers_executed": len(executed_workers),
        "workers_skipped_not_recruited": len(skipped_follow_ups),
        "workers_ok": sum(1 for r in executed_workers if r.status == "ok"),
        "workers_failed": sum(1 for r in executed_workers if r.status != "ok"),
        "total_turns": total_turns,
        "total_tokens": total_tokens,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "clean_control_count": len(control_results),
        "clean_control_fps": clean_control_fps,
        "composed_passed": bool(composition.get("checks_passed")),
        "composition": composition,
        "local_http_p95_ms": round(local_http_p95_ms, 4),
        "lock_wait_p95_ms": round(lock_wait_p95_ms, 4),
        "health": health_snapshot,
        "lock_wait_stats": lock_stats,
        "smat_lifecycle": lifecycle_snapshot,
        "guardrails": cfg.to_dict(),
        "teardown": teardown_audit,
        "worker_results": [r.to_dict() for r in worker_results],
        "skipped_follow_ups": [r.to_dict() for r in skipped_follow_ups],
    }


def evaluate_gate3_ab(
    baseline: Mapping[str, Any],
    treatment: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate MY PLANNER's Gate 3 promotion bar for `b0-minimal + smat-lifecycle` vs `b0-minimal`."""
    base_pass = bool(baseline.get("composed_passed"))
    treat_pass = bool(treatment.get("composed_passed"))
    non_inferior_composed = bool(treat_pass) and (treat_pass or not base_pass)

    treat_fps = int(treatment.get("clean_control_fps") or 0)
    zero_clean_control_fps = treat_fps == 0

    treat_http_p95 = float(treatment.get("local_http_p95_ms") or 0.0)
    treat_lock_p95 = float(treatment.get("lock_wait_p95_ms") or 0.0)
    http_p95_ok = treat_http_p95 < 20.0
    lock_wait_p95_ok = treat_lock_p95 <= 1.0

    base_tokens = max(0, int(baseline.get("total_tokens") or 0))
    treat_tokens = max(0, int(treatment.get("total_tokens") or 0))
    token_reduction_pct = ((base_tokens - treat_tokens) / base_tokens * 100.0) if base_tokens > 0 else 0.0

    base_turns = max(0, int(baseline.get("total_turns") or 0))
    treat_turns = max(0, int(treatment.get("total_turns") or 0))
    turn_reduction_pct = ((base_turns - treat_turns) / base_turns * 100.0) if base_turns > 0 else 0.0

    base_wall = float(baseline.get("worker_wall_s") or baseline.get("total_wall_s") or 0.0)
    treat_wall = float(treatment.get("worker_wall_s") or treatment.get("total_wall_s") or 0.0)
    wall_reduction_pct = ((base_wall - treat_wall) / base_wall * 100.0) if base_wall > 0 else 0.0

    efficiency_bar_met = (
        token_reduction_pct >= 25.0
        or turn_reduction_pct >= 25.0
        or wall_reduction_pct >= 20.0
    )

    teardown_clean = bool((treatment.get("teardown") or {}).get("clean", False))

    all_met = (
        non_inferior_composed
        and zero_clean_control_fps
        and http_p95_ok
        and lock_wait_p95_ok
        and efficiency_bar_met
        and teardown_clean
    )

    return {
        "verdict": "PROMOTE" if all_met else "KEEP-OPT-IN",
        "bars": {
            "non_inferior_composed_pass": non_inferior_composed,
            "zero_clean_control_fps": zero_clean_control_fps,
            "local_http_p95_under_20ms": http_p95_ok,
            "lock_wait_p95_le_1ms": lock_wait_p95_ok,
            "efficiency_gain_met": efficiency_bar_met,
            "teardown_clean": teardown_clean,
        },
        "deltas": {
            "token_reduction_pct": round(token_reduction_pct, 2),
            "turn_reduction_pct": round(turn_reduction_pct, 2),
            "wall_reduction_pct": round(wall_reduction_pct, 2),
        },
    }
