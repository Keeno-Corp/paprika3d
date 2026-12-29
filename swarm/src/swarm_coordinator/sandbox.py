"""Pluggable worker sandbox encapsulation (`LocalWorktreeSandbox` + cloud backends).

Keeps local dogfooding and cloud microVM execution on the exact same interface:
- `SandboxPolicy`: strict secret allowlist (never leaks host bucket/cloud keys),
  explicit `max_sandboxes`, `max_lifetime_s`, and `idle_timeout_s` safety caps.
- `LocalWorktreeSandbox`: zero-dependency Git worktree isolation for local dogfooding.
- Cloud backends (e.g., `ModalSandboxBackend` in `sandbox_modal.py`) implement the
  same `SandboxBackend` protocol with active-CPU microVM billing.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Mapping, Protocol, runtime_checkable
from urllib.parse import urlparse

from swarm_coordinator.git_snoop import resolve_repo_context

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

DEFAULT_ENV_ALLOWLIST: tuple[str, ...] = (
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "SWARM_COORDINATOR_URL",
    "SWARM_COORDINATOR_TOKEN",
    "SWARM_COORDINATOR_DB",
    "SWARM_ALLOW_INSECURE_HTTP",
    "SWARM_AGENT_ID",
    "SWARM_TASK",
    "SWARM_MERGE_MODE",
    "SWARM_RESOLVER_MODEL",
    "SWARM_SIDECAR_URL",
    "SWARM_SIDECAR_HOOK_TOKEN",
    "SWARM_SIDECAR_SESSION_TOKEN",
    "SWARM_SIDECAR_MODE",
    "SWARM_SIDECAR_PROFILE",
    "SWARM_BOARD_ID",
)

_FORBIDDEN_ENV_RE = re.compile(
    r"(HETZNER_S3|^S3_|AWS_SECRET|AWS_ACCESS_KEY|RUNPOD_API_KEY|VASTAI_KEY|GITHUB_AUTO_RESUME|DEVIN_API_KEY)",
    re.IGNORECASE,
)
_STRIP_HOST_EDITOR_VARS = frozenset({"VISUAL", "EDITOR", "GIT_EDITOR", "PAGER"})
_SAFE_AGENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class SandboxPolicy:
    """Explicit safety, resource, and LLM-budget guardrails enforced by every sandbox backend."""

    max_sandboxes: int = 8
    max_lifetime_s: int = 3600
    idle_timeout_s: int = 600
    cpu: float = 0.5
    memory_mb: int = 1024
    env_allowlist: tuple[str, ...] = DEFAULT_ENV_ALLOWLIST
    block_network: bool = False
    allow_insecure_http: bool = False
    # T2b LLM budget & thrash circuit-breaker caps (0 disables an individual cap)
    max_agent_usd: float = 5.0
    max_swarm_usd: float = 40.0
    max_turns_per_agent: int = 40
    max_consecutive_failures: int = 3

    def __post_init__(self) -> None:
        if self.max_sandboxes < 1:
            raise ValueError("max_sandboxes must be >= 1")
        if self.max_lifetime_s < 30:
            raise ValueError("max_lifetime_s must be >= 30")
        if self.idle_timeout_s < 10:
            raise ValueError("idle_timeout_s must be >= 10")
        if self.cpu <= 0:
            raise ValueError("cpu must be > 0")
        if self.memory_mb < 128:
            raise ValueError("memory_mb must be >= 128")
        if self.max_agent_usd < 0:
            raise ValueError("max_agent_usd must be >= 0")
        if self.max_swarm_usd < 0:
            raise ValueError("max_swarm_usd must be >= 0")
        if self.max_turns_per_agent < 0:
            raise ValueError("max_turns_per_agent must be >= 0")
        if self.max_consecutive_failures < 0:
            raise ValueError("max_consecutive_failures must be >= 0")


def validate_coordinator_url(url: str, *, allow_insecure_http: bool = False) -> str:
    """Refuse plain `http://` non-loopback coordinator URLs so bearer tokens never cross networks in cleartext."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https":
        return raw
    if scheme == "http":
        if host in LOOPBACK_HOSTS or allow_insecure_http:
            return raw
        raise ValueError(
            f"Refusing plain http:// non-loopback SWARM_COORDINATOR_URL ({raw!r}): "
            "bearer tokens must not traverse the network in cleartext. Use https:// "
            "(e.g. Tailscale Serve / Modal / Fly TLS) or set allow_insecure_http=True only inside a private VPC."
        )
    raise ValueError(f"Unsupported SWARM_COORDINATOR_URL scheme {scheme!r} in {raw!r}; expected https:// or http://localhost.")


@dataclass
class SandboxHandle:
    """Serializable handle representing one encapsulated worker sandbox."""

    sandbox_id: str
    backend: str
    agent_id: str
    branch: str
    workdir: str
    status: str = "running"
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SandboxHandle":
        return cls(
            sandbox_id=str(data["sandbox_id"]),
            backend=str(data["backend"]),
            agent_id=str(data["agent_id"]),
            branch=str(data["branch"]),
            workdir=str(data["workdir"]),
            status=str(data.get("status") or "running"),
            created_at=float(data.get("created_at") or 0.0),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass(frozen=True)
class ExecResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


@runtime_checkable
class SandboxBackend(Protocol):
    """Uniform lifecycle contract shared by local worktrees and cloud microVM providers."""

    backend_name: str
    policy: SandboxPolicy

    def spawn(
        self,
        agent_id: str,
        *,
        branch: str | None = None,
        base_ref: str = "HEAD",
        extra_env: Mapping[str, str] | None = None,
    ) -> SandboxHandle: ...

    def exec(
        self,
        handle: SandboxHandle,
        command: str,
        *,
        timeout: float = 120.0,
        extra_env: Mapping[str, str] | None = None,
    ) -> ExecResult: ...

    def suspend(self, handle: SandboxHandle) -> dict[str, Any]: ...

    def destroy(self, handle: SandboxHandle) -> dict[str, Any]: ...

    def list_active(self) -> list[SandboxHandle]: ...


def filter_sandbox_env(
    source_env: Mapping[str, str] | None,
    policy: SandboxPolicy,
    *,
    agent_id: str = "",
    extra_env: Mapping[str, str] | None = None,
    include_base_path: bool = True,
) -> dict[str, str]:
    """Build a strictly allowlisted environment, blocking infrastructure/bucket secrets."""
    allow = set(policy.env_allowlist)
    base_src = source_env if source_env is not None else os.environ
    out: dict[str, str] = {}
    if include_base_path:
        for k in ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "SECURITYSESSIONID", "XPC_SERVICE_NAME", "XPC_FLAGS"):
            if k in base_src and base_src[k]:
                out[k] = str(base_src[k])

    for src in (base_src, extra_env or {}):
        for k, v in src.items():
            if k in _STRIP_HOST_EDITOR_VARS:
                continue
            if _FORBIDDEN_ENV_RE.search(k):
                continue
            if k in allow and v is not None:
                out[k] = str(v)

    if agent_id:
        out["SWARM_AGENT_ID"] = agent_id
    return out


def _sanitize_id(raw: str) -> str:
    clean = _SAFE_AGENT_RE.sub("-", str(raw).strip()).strip("-.")
    return clean or "worker"


def _git(repo_dir: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=check,
    )


class SandboxRegistry:
    """Tiny JSON file registry persisted under `<git-common-dir>/swarm-coordinator/sandboxes.json`."""

    _lock = threading.Lock()

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, SandboxHandle]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(raw, dict):
            return {}
        return {k: SandboxHandle.from_dict(v) for k, v in raw.items() if isinstance(v, dict)}

    def save(self, handles: Mapping[str, SandboxHandle]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {k: v.to_dict() for k, v in handles.items()}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    def put(self, handle: SandboxHandle) -> None:
        with self._lock:
            data = self.load()
            data[handle.sandbox_id] = handle
            self.save(data)

    def remove(self, sandbox_id: str) -> SandboxHandle | None:
        with self._lock:
            data = self.load()
            removed = data.pop(sandbox_id, None)
            if removed is not None:
                self.save(data)
        return removed


class LocalWorktreeSandbox:
    """Local zero-dependency sandbox using isolated Git worktrees + allowlisted env."""

    backend_name = "local"

    def __init__(
        self,
        repo_root: Path | str,
        *,
        policy: SandboxPolicy | None = None,
        sandboxes_dir: Path | str | None = None,
        registry_path: Path | str | None = None,
    ) -> None:
        ctx = resolve_repo_context(repo_root)
        if ctx is None:
            raise ValueError(f"Not a git repository: {repo_root}")
        self.repo_root = ctx.toplevel
        self.common_dir = ctx.common_dir
        self.policy = policy or SandboxPolicy()
        self.sandboxes_dir = (
            Path(sandboxes_dir).resolve()
            if sandboxes_dir is not None
            else (self.common_dir / "swarm-coordinator" / "sandboxes").resolve()
        )
        self.registry = SandboxRegistry(
            Path(registry_path).resolve()
            if registry_path is not None
            else (self.common_dir / "swarm-coordinator" / "sandboxes.json").resolve()
        )

    def list_active(self) -> list[SandboxHandle]:
        items = [
            h
            for h in self.registry.load().values()
            if h.backend == self.backend_name and h.status != "destroyed" and Path(h.workdir).is_dir()
        ]
        return sorted(items, key=lambda h: h.created_at)

    def spawn(
        self,
        agent_id: str,
        *,
        branch: str | None = None,
        base_ref: str = "HEAD",
        extra_env: Mapping[str, str] | None = None,
    ) -> SandboxHandle:
        active = self.list_active()
        if len(active) >= self.policy.max_sandboxes:
            raise RuntimeError(
                f"Sandbox cap reached ({len(active)}/{self.policy.max_sandboxes}); destroy an existing sandbox first."
            )

        safe_agent = _sanitize_id(agent_id)
        eff_branch = branch or f"swarm/{safe_agent}"
        wt_path = (self.sandboxes_dir / safe_agent).resolve()
        self.sandboxes_dir.mkdir(parents=True, exist_ok=True)
        if wt_path.exists():
            _git(self.repo_root, "worktree", "remove", "--force", str(wt_path))
            if wt_path.exists():
                shutil.rmtree(wt_path, ignore_errors=True)

        branch_exists = _git(self.repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{eff_branch}").returncode == 0
        if branch_exists:
            res = _git(self.repo_root, "worktree", "add", str(wt_path), eff_branch)
        else:
            res = _git(self.repo_root, "worktree", "add", "-b", eff_branch, str(wt_path), base_ref)
        if res.returncode != 0:
            raise RuntimeError(f"Failed to create worktree sandbox for {agent_id}: {res.stderr.strip()}")

        filtered_keys = sorted(filter_sandbox_env(None, self.policy, agent_id=agent_id, extra_env=extra_env).keys())
        handle = SandboxHandle(
            sandbox_id=f"local:{safe_agent}",
            backend=self.backend_name,
            agent_id=agent_id,
            branch=eff_branch,
            workdir=str(wt_path),
            status="running",
            metadata={"base_ref": base_ref, "env_keys": filtered_keys},
        )
        self.registry.put(handle)
        return handle

    @staticmethod
    def _latest_activity_mtime(wt: Path, db_path: str) -> float:
        latest = 0.0
        try:
            latest = max(latest, wt.stat().st_mtime)
        except OSError:
            pass
        seen = 0
        for root_dir, dirs, files in os.walk(wt):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "paprika3d")]
            for name in files:
                seen += 1
                if seen > 250:
                    break
                try:
                    m = os.stat(os.path.join(root_dir, name)).st_mtime
                    if m > latest:
                        latest = m
                except OSError:
                    pass
            if seen > 250:
                break
        if db_path:
            for suffix in ("", "-wal", "-shm"):
                try:
                    m = os.stat(f"{db_path}{suffix}").st_mtime
                    if m > latest:
                        latest = m
                except OSError:
                    pass
        return latest

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass

    def exec(
        self,
        handle: SandboxHandle,
        command: str,
        *,
        timeout: float = 120.0,
        idle_timeout: float | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> ExecResult:
        wt = Path(handle.workdir)
        if not wt.is_dir():
            return ExecResult(returncode=1, stdout="", stderr=f"Sandbox workdir missing: {wt}")
        env = filter_sandbox_env(os.environ, self.policy, agent_id=handle.agent_id, extra_env=extra_env)
        eff_idle = float(self.policy.idle_timeout_s) if idle_timeout is None else float(idle_timeout)
        db_path = env.get("SWARM_COORDINATOR_DB", "")

        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=str(wt),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        )
        out_chunks: list[str] = []
        err_chunks: list[str] = []
        now0 = time.monotonic()
        last_activity = [now0]
        act_lock = threading.Lock()

        def _pump(stream: Any, sink: list[str]) -> None:
            if stream is None:
                return
            try:
                while True:
                    chunk = stream.read(4096)
                    if not chunk:
                        break
                    sink.append(chunk)
                    with act_lock:
                        last_activity[0] = time.monotonic()
            except Exception:
                pass

        t_out = threading.Thread(target=_pump, args=(proc.stdout, out_chunks), daemon=True)
        t_err = threading.Thread(target=_pump, args=(proc.stderr, err_chunks), daemon=True)
        t_out.start()
        t_err.start()

        last_fs_mtime = self._latest_activity_mtime(wt, db_path)
        poll_s = min(0.5, max(0.05, (eff_idle / 6.0) if eff_idle > 0 else 0.25))
        timed_out_reason: str | None = None

        while True:
            if proc.poll() is not None:
                break
            now = time.monotonic()
            cur_fs_mtime = self._latest_activity_mtime(wt, db_path)
            if cur_fs_mtime > last_fs_mtime:
                last_fs_mtime = cur_fs_mtime
                with act_lock:
                    last_activity[0] = now
            with act_lock:
                idle_s = now - last_activity[0]
            if timeout > 0 and (now - now0) >= timeout:
                timed_out_reason = f"Command timed out after {timeout}s (hard wall cap)"
                break
            if eff_idle > 0 and idle_s >= eff_idle:
                timed_out_reason = f"Command timed out after {eff_idle:.1f}s of inactivity (idle deadman)"
                break
            time.sleep(poll_s)

        if timed_out_reason is not None:
            self._kill_process_tree(proc)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        stdout_text = "".join(out_chunks)
        stderr_text = "".join(err_chunks)
        if timed_out_reason is not None:
            return ExecResult(
                returncode=124,
                stdout=stdout_text,
                stderr=f"{stderr_text}\n{timed_out_reason}".strip() if stderr_text else timed_out_reason,
                timed_out=True,
            )
        return ExecResult(returncode=int(proc.returncode or 0), stdout=stdout_text, stderr=stderr_text)

    def suspend(self, handle: SandboxHandle) -> dict[str, Any]:
        handle.status = "suspended"
        self.registry.put(handle)
        return {"sandbox_id": handle.sandbox_id, "status": "suspended", "note": "local worktree preserved on disk"}

    def destroy(self, handle: SandboxHandle) -> dict[str, Any]:
        wt = Path(handle.workdir)
        if wt.exists():
            _git(self.repo_root, "worktree", "remove", "--force", str(wt))
            if wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
        _git(self.repo_root, "worktree", "prune")
        handle.status = "destroyed"
        self.registry.remove(handle.sandbox_id)
        return {"sandbox_id": handle.sandbox_id, "destroyed": True}
