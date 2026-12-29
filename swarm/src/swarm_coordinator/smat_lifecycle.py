"""Opt-in SMAT peer-lifecycle control-plane module (recruit / wait / wake / retire).

Inspired by arXiv:2612.34628, implemented strictly as an isolated +1 module on top of
the `b0-minimal` sidecar (`enable_smat_lifecycle=False` by default) with hard,
code-enforced guardrails:
- max_active_workers <= 32 (hard ceiling 32)
- max_total_recruits_per_run <= 64 (hard ceiling 64)
- max_recruit_depth <= 2 (hard ceiling 2)
- recruit rate limit <= 8 recruits per 10s sliding window
- < 30s zero-artifact churn cooldown/backoff per recruiter
- coordinator-side wait-graph DFS cycle rejection (HTTP 409) with zero locks held across wait
- mandatory finite wait TTL (default 90s, hard cap 300s) + auto-wake on retire/crash/timeout
- /health telemetry backpressure: 2 consecutive breach windows (local_http_p95_ms > 20ms or
  lock_wait_p95_ms > 5ms) reject new recruits with retryable HTTP 429.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math
import secrets
import threading
import time
from typing import Any, Callable, Mapping, Sequence

HARD_MAX_ACTIVE_WORKERS: int = 32
HARD_MAX_TOTAL_RECRUITS_PER_RUN: int = 64
HARD_MAX_RECRUIT_DEPTH: int = 2
HARD_MAX_RECRUITS_PER_WINDOW: int = 8
DEFAULT_RECRUIT_RATE_WINDOW_S: float = 10.0

DEFAULT_WAIT_TTL_S: float = 90.0
HARD_MAX_WAIT_TTL_S: float = 300.0

DEFAULT_CHURN_MIN_LIFETIME_S: float = 30.0
DEFAULT_CHURN_BASE_COOLDOWN_S: float = 15.0
DEFAULT_CHURN_MAX_COOLDOWN_S: float = 120.0

DEFAULT_BACKPRESSURE_HTTP_P95_MS: float = 20.0
DEFAULT_BACKPRESSURE_LOCK_WAIT_P95_MS: float = 5.0
DEFAULT_BACKPRESSURE_BREACH_WINDOWS: int = 2
DEFAULT_TELEMETRY_WINDOW_S: float = 1.0


class SMATLifecycleError(RuntimeError):
    """Structured error carrying an HTTP status code and machine-readable error code."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int = 400,
        code: str = "lifecycle_error",
        retryable: bool = False,
        retry_after_s: float | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = int(http_status)
        self.code = str(code)
        self.retryable = bool(retryable)
        self.retry_after_s = round(float(retry_after_s), 3) if retry_after_s is not None else None
        self.details = dict(details) if details else {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error": str(self),
            "code": self.code,
            "retryable": self.retryable,
            "http_status": self.http_status,
        }
        if self.retry_after_s is not None:
            out["retry_after_s"] = self.retry_after_s
        if self.details:
            out["details"] = dict(self.details)
        return out


class SMATInvalidRequestError(SMATLifecycleError):
    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message, http_status=400, code="invalid_request", retryable=False, details=details)


class SMATGuardrailError(SMATLifecycleError):
    pass


class SMATRateLimitError(SMATGuardrailError):
    def __init__(self, message: str, *, retry_after_s: float, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            message,
            http_status=429,
            code="recruit_rate_limited",
            retryable=True,
            retry_after_s=max(0.01, float(retry_after_s)),
            details=details,
        )


class SMATChurnCooldownError(SMATGuardrailError):
    def __init__(self, message: str, *, retry_after_s: float, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            message,
            http_status=429,
            code="churn_cooldown",
            retryable=True,
            retry_after_s=max(0.01, float(retry_after_s)),
            details=details,
        )


class SMATBackpressureError(SMATGuardrailError):
    def __init__(self, message: str, *, retry_after_s: float = 2.0, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            message,
            http_status=429,
            code="backpressure",
            retryable=True,
            retry_after_s=max(0.01, float(retry_after_s)),
            details=details,
        )


class SMATWaitCycleError(SMATGuardrailError):
    def __init__(self, message: str, *, cycle: Sequence[str]) -> None:
        super().__init__(
            message,
            http_status=409,
            code="wait_cycle_detected",
            retryable=False,
            details={"cycle": list(cycle)},
        )
        self.cycle = list(cycle)


@dataclass
class SMATLifecycleConfig:
    """Configuration for SMAT peer-lifecycle guardrails (clamped to hard ceilings)."""

    max_active_workers: int = HARD_MAX_ACTIVE_WORKERS
    max_total_recruits_per_run: int = HARD_MAX_TOTAL_RECRUITS_PER_RUN
    max_recruit_depth: int = HARD_MAX_RECRUIT_DEPTH
    max_recruits_per_window: int = HARD_MAX_RECRUITS_PER_WINDOW
    recruit_rate_window_s: float = DEFAULT_RECRUIT_RATE_WINDOW_S
    default_wait_ttl_s: float = DEFAULT_WAIT_TTL_S
    max_wait_ttl_s: float = HARD_MAX_WAIT_TTL_S
    churn_min_lifetime_s: float = DEFAULT_CHURN_MIN_LIFETIME_S
    churn_base_cooldown_s: float = DEFAULT_CHURN_BASE_COOLDOWN_S
    churn_max_cooldown_s: float = DEFAULT_CHURN_MAX_COOLDOWN_S
    backpressure_http_p95_ms: float = DEFAULT_BACKPRESSURE_HTTP_P95_MS
    backpressure_lock_wait_p95_ms: float = DEFAULT_BACKPRESSURE_LOCK_WAIT_P95_MS
    backpressure_breach_windows: int = DEFAULT_BACKPRESSURE_BREACH_WINDOWS
    telemetry_window_s: float = DEFAULT_TELEMETRY_WINDOW_S

    def __post_init__(self) -> None:
        if int(self.max_active_workers) < 1:
            raise ValueError("max_active_workers must be >= 1")
        if int(self.max_total_recruits_per_run) < 1:
            raise ValueError("max_total_recruits_per_run must be >= 1")
        if int(self.max_recruit_depth) < 0:
            raise ValueError("max_recruit_depth must be >= 0")
        if int(self.max_recruits_per_window) < 1:
            raise ValueError("max_recruits_per_window must be >= 1")
        if float(self.recruit_rate_window_s) <= 0:
            raise ValueError("recruit_rate_window_s must be > 0")
        if float(self.default_wait_ttl_s) <= 0 or not math.isfinite(float(self.default_wait_ttl_s)):
            raise ValueError("default_wait_ttl_s must be a positive finite number")
        if float(self.max_wait_ttl_s) <= 0 or not math.isfinite(float(self.max_wait_ttl_s)):
            raise ValueError("max_wait_ttl_s must be a positive finite number")
        if float(self.churn_min_lifetime_s) < 0:
            raise ValueError("churn_min_lifetime_s must be >= 0")
        if float(self.churn_base_cooldown_s) <= 0:
            raise ValueError("churn_base_cooldown_s must be > 0")
        if float(self.churn_max_cooldown_s) < float(self.churn_base_cooldown_s):
            self.churn_max_cooldown_s = float(self.churn_base_cooldown_s)
        if float(self.backpressure_http_p95_ms) <= 0:
            raise ValueError("backpressure_http_p95_ms must be > 0")
        if float(self.backpressure_lock_wait_p95_ms) <= 0:
            raise ValueError("backpressure_lock_wait_p95_ms must be > 0")
        if int(self.backpressure_breach_windows) < 1:
            raise ValueError("backpressure_breach_windows must be >= 1")
        if float(self.telemetry_window_s) <= 0:
            raise ValueError("telemetry_window_s must be > 0")

        # Enforce non-negotiable hard ceilings in code.
        self.max_active_workers = min(int(self.max_active_workers), HARD_MAX_ACTIVE_WORKERS)
        self.max_total_recruits_per_run = min(int(self.max_total_recruits_per_run), HARD_MAX_TOTAL_RECRUITS_PER_RUN)
        self.max_recruit_depth = min(int(self.max_recruit_depth), HARD_MAX_RECRUIT_DEPTH)
        self.max_recruits_per_window = min(int(self.max_recruits_per_window), HARD_MAX_RECRUITS_PER_WINDOW)
        self.max_wait_ttl_s = min(float(self.max_wait_ttl_s), HARD_MAX_WAIT_TTL_S)
        self.default_wait_ttl_s = min(float(self.default_wait_ttl_s), self.max_wait_ttl_s)
        self.backpressure_breach_windows = int(self.backpressure_breach_windows)

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_active_workers": self.max_active_workers,
            "max_total_recruits_per_run": self.max_total_recruits_per_run,
            "max_recruit_depth": self.max_recruit_depth,
            "max_recruits_per_window": self.max_recruits_per_window,
            "recruit_rate_window_s": self.recruit_rate_window_s,
            "default_wait_ttl_s": self.default_wait_ttl_s,
            "max_wait_ttl_s": self.max_wait_ttl_s,
            "churn_min_lifetime_s": self.churn_min_lifetime_s,
            "churn_base_cooldown_s": self.churn_base_cooldown_s,
            "churn_max_cooldown_s": self.churn_max_cooldown_s,
            "backpressure_http_p95_ms": self.backpressure_http_p95_ms,
            "backpressure_lock_wait_p95_ms": self.backpressure_lock_wait_p95_ms,
            "backpressure_breach_windows": self.backpressure_breach_windows,
            "telemetry_window_s": self.telemetry_window_s,
        }


@dataclass
class _WaitState:
    wait_id: str
    agent_id: str
    target_agent_id: str | None
    started_at: float
    ttl_s: float
    expires_at: float
    event: threading.Event = field(default_factory=threading.Event)
    woken: bool = False
    woke_by: str = ""
    wake_reason: str = ""
    woken_at: float | None = None

    def to_dict(self, *, now: float) -> dict[str, Any]:
        return {
            "wait_id": self.wait_id,
            "agent_id": self.agent_id,
            "target_agent_id": self.target_agent_id,
            "started_at": round(self.started_at, 4),
            "ttl_s": round(self.ttl_s, 4),
            "expires_at": round(self.expires_at, 4),
            "remaining_s": round(max(0.0, self.expires_at - now), 4),
            "woken": self.woken,
            "woke_by": self.woke_by,
            "wake_reason": self.wake_reason,
        }


@dataclass
class _PeerRecord:
    agent_id: str
    recruiter_id: str | None
    subtask: str
    depth: int
    inherit_context: bool
    handoff_note: str
    created_at: float
    status: str = "active"  # active | waiting | retired
    retired_at: float | None = None
    crashed: bool = False
    churn_counted: bool = False
    churn_streak_id: int | None = None
    artifacts: list[str] = field(default_factory=list)
    claims: set[str] = field(default_factory=set)
    worktree_leases: set[str] = field(default_factory=set)
    metadata: dict[str, Any] = field(default_factory=dict)
    last_wake_reason: str = ""
    last_woke_by: str = ""
    last_woken_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "recruiter_id": self.recruiter_id,
            "subtask": self.subtask,
            "depth": self.depth,
            "inherit_context": self.inherit_context,
            "handoff_note": self.handoff_note,
            "status": self.status,
            "crashed": self.crashed,
            "created_at": round(self.created_at, 4),
            "retired_at": round(self.retired_at, 4) if self.retired_at is not None else None,
            "artifacts": list(self.artifacts),
            "claims": sorted(self.claims),
            "worktree_leases": sorted(self.worktree_leases),
            "last_wake_reason": self.last_wake_reason,
            "last_woke_by": self.last_woke_by,
            "metadata": dict(self.metadata),
        }


@dataclass
class _ChurnState:
    consecutive_churns: int = 0
    total_churns: int = 0
    cooldown_until: float = 0.0
    last_churn_at: float | None = None
    streak_id: int = 0


class SMATLifecycleManager:
    """Thread-safe, lock-minimal SMAT peer-lifecycle coordinator state machine."""

    def __init__(
        self,
        config: SMATLifecycleConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
        health_provider: Callable[[], tuple[float, float] | None] | None = None,
        active_workers_provider: Callable[[], set[str] | int] | None = None,
        on_retire: Callable[[str, str], int] | None = None,
        on_recruit: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.config = config if config is not None else SMATLifecycleConfig()
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._health_provider = health_provider
        self._active_workers_provider = active_workers_provider
        self._on_retire = on_retire
        self._on_recruit = on_recruit

        self._lock = threading.Lock()
        self._peers: dict[str, _PeerRecord] = {}
        self._active_waits: dict[str, _WaitState] = {}
        self._recruit_timestamps: deque[float] = deque()
        self._churn: dict[str, _ChurnState] = {}
        self._peer_seq: int = 0
        self._wait_seq: int = 0
        self._total_recruits: int = 0
        self._total_retires: int = 0
        self._total_wakes: int = 0
        self._total_cycle_rejections: int = 0
        self._total_backpressure_rejections: int = 0
        self._total_rate_limit_rejections: int = 0
        self._total_churn_rejections: int = 0

        # Telemetry backpressure state
        self._consecutive_breach_windows: int = 0
        self._last_telemetry_at: float | None = None
        self._last_http_p95_ms: float = 0.0
        self._last_lock_wait_p95_ms: float = 0.0
        self._telemetry_windows_observed: int = 0

    def _now(self) -> float:
        return float(self._clock())

    def _external_active_workers(self) -> tuple[set[str], int]:
        if self._active_workers_provider is None:
            return set(), 0
        raw = self._active_workers_provider()
        if isinstance(raw, int):
            return set(), max(0, int(raw))
        return {str(x).strip() for x in raw if str(x).strip()}, 0

    def _active_worker_count_locked(self, ext_ids: set[str], ext_count: int) -> int:
        lifecycle_active = {
            aid for aid, rec in self._peers.items() if rec.status in ("active", "waiting")
        }
        if ext_ids:
            return len(lifecycle_active | ext_ids)
        return len(lifecycle_active) + ext_count

    def _sweep_expired_waits_locked(self, now: float) -> list[str]:
        expired_ids = [
            aid for aid, ws in self._active_waits.items() if now >= ws.expires_at
        ]
        for aid in expired_ids:
            ws = self._active_waits.pop(aid)
            ws.woken = True
            ws.woke_by = "coordinator:ttl"
            ws.wake_reason = "ttl_expired"
            ws.woken_at = now
            rec = self._peers.get(aid)
            if rec is not None and rec.status == "waiting":
                rec.status = "active"
                rec.last_wake_reason = "ttl_expired"
                rec.last_woke_by = "coordinator:ttl"
                rec.last_woken_at = now
            self._total_wakes += 1
            ws.event.set()
        return expired_ids

    def _prune_rate_window_locked(self, now: float) -> None:
        cutoff = now - self.config.recruit_rate_window_s
        while self._recruit_timestamps and self._recruit_timestamps[0] <= cutoff:
            self._recruit_timestamps.popleft()

    def _detect_wait_cycle_locked(self, agent_id: str, target_agent_id: str) -> list[str] | None:
        if target_agent_id == agent_id:
            return [agent_id, agent_id]
        path = [agent_id, target_agent_id]
        visited = {target_agent_id}
        cur = target_agent_id
        while True:
            ws = self._active_waits.get(cur)
            if ws is None or ws.target_agent_id is None:
                return None
            nxt = ws.target_agent_id
            if nxt == agent_id:
                path.append(agent_id)
                return path
            if nxt in visited:
                return None
            visited.add(nxt)
            path.append(nxt)
            cur = nxt

    def _sample_health_if_due(self, now: float) -> None:
        if self._health_provider is None:
            return
        with self._lock:
            last_ts = self._last_telemetry_at
        if last_ts is not None and (now - last_ts) < self.config.telemetry_window_s:
            return
        try:
            sample = self._health_provider()
        except Exception:
            return
        if sample is None:
            return
        http_p95, lock_p95 = sample
        self.record_telemetry_window(float(http_p95), float(lock_p95), now=now)

    def record_telemetry_window(
        self,
        local_http_p95_ms: float,
        lock_wait_p95_ms: float,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Record one /health telemetry window and update backpressure state."""
        ts = self._now() if now is None else float(now)
        http_val = max(0.0, float(local_http_p95_ms))
        lock_val = max(0.0, float(lock_wait_p95_ms))
        breached = (
            http_val > self.config.backpressure_http_p95_ms
            or lock_val > self.config.backpressure_lock_wait_p95_ms
        )
        with self._lock:
            self._telemetry_windows_observed += 1
            self._last_telemetry_at = ts
            self._last_http_p95_ms = http_val
            self._last_lock_wait_p95_ms = lock_val
            if breached:
                self._consecutive_breach_windows += 1
            else:
                self._consecutive_breach_windows = 0
            active = self._consecutive_breach_windows >= self.config.backpressure_breach_windows
            return {
                "breached": breached,
                "consecutive_breach_windows": self._consecutive_breach_windows,
                "backpressure_active": active,
                "local_http_p95_ms": round(http_val, 4),
                "lock_wait_p95_ms": round(lock_val, 4),
            }

    def set_on_recruit(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        """Attach or detach an out-of-lock callback invoked after each accepted recruit."""
        self._on_recruit = callback

    def track_claim(self, agent_id: str, claim_id: str) -> None:
        aid = str(agent_id or "").strip()
        cid = str(claim_id or "").strip()
        if not aid or not cid:
            return
        with self._lock:
            rec = self._peers.get(aid)
            if rec is not None and rec.status != "retired":
                rec.claims.add(cid)

    def track_worktree_lease(self, agent_id: str, lease_id: str) -> None:
        aid = str(agent_id or "").strip()
        lid = str(lease_id or "").strip()
        if not aid or not lid:
            return
        with self._lock:
            rec = self._peers.get(aid)
            if rec is not None and rec.status != "retired":
                rec.worktree_leases.add(lid)

    def recruit(
        self,
        recruiter_id: str,
        subtask: str,
        inherit_context: bool = False,
        *,
        handoff_note: str = "",
        context_summary: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Allocate a peer ID + handoff note subject to all hard SMAT guardrails."""
        rid = str(recruiter_id or "").strip()
        task_text = str(subtask or "").strip()
        if not rid:
            raise SMATInvalidRequestError("recruiter_id is required")
        if not task_text:
            raise SMATInvalidRequestError("subtask is required")

        now = self._now()
        self._sample_health_if_due(now)
        ext_ids, ext_count = self._external_active_workers()

        with self._lock:
            self._sweep_expired_waits_locked(now)
            self._prune_rate_window_locked(now)

            # 1. /health telemetry backpressure (2 consecutive breach windows -> 429)
            if self._consecutive_breach_windows >= self.config.backpressure_breach_windows:
                self._total_backpressure_rejections += 1
                raise SMATBackpressureError(
                    (
                        "Recruit rejected due to sidecar backpressure: "
                        f"{self._consecutive_breach_windows} consecutive telemetry breach windows "
                        f"(local_http_p95_ms={self._last_http_p95_ms:.2f}, "
                        f"lock_wait_p95_ms={self._last_lock_wait_p95_ms:.2f})"
                    ),
                    retry_after_s=max(1.0, self.config.telemetry_window_s),
                    details={
                        "consecutive_breach_windows": self._consecutive_breach_windows,
                        "local_http_p95_ms": round(self._last_http_p95_ms, 4),
                        "lock_wait_p95_ms": round(self._last_lock_wait_p95_ms, 4),
                        "http_p95_threshold_ms": self.config.backpressure_http_p95_ms,
                        "lock_wait_p95_threshold_ms": self.config.backpressure_lock_wait_p95_ms,
                    },
                )

            # 2. Recruiter validity & recruit depth cap (<= 2)
            recruiter = self._peers.get(rid)
            if recruiter is not None and recruiter.status == "retired":
                raise SMATGuardrailError(
                    f"Recruiter '{rid}' is already retired",
                    http_status=409,
                    code="recruiter_retired",
                    retryable=False,
                )
            recruiter_depth = recruiter.depth if recruiter is not None else 0
            new_depth = recruiter_depth + 1
            if new_depth > self.config.max_recruit_depth:
                raise SMATGuardrailError(
                    f"max_recruit_depth ({self.config.max_recruit_depth}) exceeded: "
                    f"recruiter '{rid}' is at depth {recruiter_depth}",
                    http_status=409,
                    code="max_recruit_depth_exceeded",
                    retryable=False,
                    details={
                        "recruiter_id": rid,
                        "recruiter_depth": recruiter_depth,
                        "requested_depth": new_depth,
                        "max_recruit_depth": self.config.max_recruit_depth,
                    },
                )

            # 3. < 30s zero-artifact churn cooldown per recruiter
            churn_state = self._churn.get(rid)
            if churn_state is not None and now < churn_state.cooldown_until:
                remaining = churn_state.cooldown_until - now
                self._total_churn_rejections += 1
                raise SMATChurnCooldownError(
                    f"Recruiter '{rid}' is in zero-artifact churn cooldown for {remaining:.2f}s",
                    retry_after_s=remaining,
                    details={
                        "recruiter_id": rid,
                        "consecutive_churns": churn_state.consecutive_churns,
                        "total_churns": churn_state.total_churns,
                        "cooldown_until": round(churn_state.cooldown_until, 4),
                    },
                )

            # 4. Total recruits per run cap (<= 64)
            if self._total_recruits >= self.config.max_total_recruits_per_run:
                raise SMATGuardrailError(
                    f"max_total_recruits_per_run ({self.config.max_total_recruits_per_run}) reached",
                    http_status=409,
                    code="max_total_recruits_exceeded",
                    retryable=False,
                    details={
                        "total_recruits": self._total_recruits,
                        "max_total_recruits_per_run": self.config.max_total_recruits_per_run,
                    },
                )

            # 5. Active workers cap (<= 32)
            active_now = self._active_worker_count_locked(ext_ids, ext_count)
            if active_now >= self.config.max_active_workers:
                raise SMATGuardrailError(
                    f"max_active_workers ({self.config.max_active_workers}) reached ({active_now} active)",
                    http_status=429,
                    code="max_active_workers_exceeded",
                    retryable=True,
                    retry_after_s=1.0,
                    details={
                        "active_workers": active_now,
                        "max_active_workers": self.config.max_active_workers,
                    },
                )

            # 6. Recruit rate limit (<= 8 recruits per 10s sliding window)
            if len(self._recruit_timestamps) >= self.config.max_recruits_per_window:
                oldest = self._recruit_timestamps[0]
                retry_after = max(0.01, (oldest + self.config.recruit_rate_window_s) - now)
                self._total_rate_limit_rejections += 1
                raise SMATRateLimitError(
                    f"Recruit rate limit exceeded ({self.config.max_recruits_per_window} per "
                    f"{self.config.recruit_rate_window_s:.1f}s window)",
                    retry_after_s=retry_after,
                    details={
                        "window_recruits": len(self._recruit_timestamps),
                        "max_recruits_per_window": self.config.max_recruits_per_window,
                        "recruit_rate_window_s": self.config.recruit_rate_window_s,
                    },
                )

            # Allocate peer ID & build compact handoff note
            self._peer_seq += 1
            peer_id = f"peer-{self._peer_seq:04d}-{secrets.token_hex(3)}"
            note_parts = [f"recruiter={rid}", f"depth={new_depth}", f"subtask={task_text}"]
            if handoff_note:
                note_parts.append(f"note={str(handoff_note).strip()}")
            inherited_ctx = ""
            if inherit_context:
                inherited_ctx = str(context_summary or "").strip()
                if not inherited_ctx and recruiter is not None and recruiter.handoff_note:
                    inherited_ctx = recruiter.handoff_note
                if inherited_ctx:
                    note_parts.append(f"inherited_context={inherited_ctx}")
            assembled_note = " | ".join(note_parts)

            rec = _PeerRecord(
                agent_id=peer_id,
                recruiter_id=rid,
                subtask=task_text,
                depth=new_depth,
                inherit_context=bool(inherit_context),
                handoff_note=assembled_note,
                created_at=now,
                status="active",
                metadata=dict(metadata) if isinstance(metadata, Mapping) else {},
            )
            self._peers[peer_id] = rec
            self._total_recruits += 1
            self._recruit_timestamps.append(now)
            active_after = self._active_worker_count_locked(ext_ids, ext_count)

            payload = {
                "ok": True,
                "peer_id": peer_id,
                "recruiter_id": rid,
                "subtask": task_text,
                "depth": new_depth,
                "inherit_context": bool(inherit_context),
                "handoff_note": assembled_note,
                "handoff": {
                    "peer_id": peer_id,
                    "recruiter_id": rid,
                    "depth": new_depth,
                    "subtask": task_text,
                    "inherit_context": bool(inherit_context),
                    "inherited_context": inherited_ctx,
                    "note": str(handoff_note or "").strip(),
                },
                "metadata": dict(rec.metadata),
                "active_workers": active_after,
                "total_recruits": self._total_recruits,
            }

        # Invoke recruit spawn hook strictly outside self._lock (zero locks held).
        on_recruit = self._on_recruit
        if on_recruit is not None:
            on_recruit(dict(payload))
        return payload

    def wait(
        self,
        agent_id: str,
        target_agent_id: str | None = None,
        ttl_s: float | None = None,
        *,
        block: bool = False,
    ) -> dict[str, Any]:
        """Suspend an agent with mandatory finite TTL and DFS cycle rejection, holding zero locks across wait."""
        aid = str(agent_id or "").strip()
        if not aid:
            raise SMATInvalidRequestError("agent_id is required")
        target = str(target_agent_id).strip() if target_agent_id is not None else ""
        target_norm: str | None = target or None

        if ttl_s is None:
            raw_ttl = self.config.default_wait_ttl_s
        else:
            try:
                raw_ttl = float(ttl_s)
            except (TypeError, ValueError) as exc:
                raise SMATInvalidRequestError("ttl_s must be a positive finite number") from exc
        if not math.isfinite(raw_ttl) or raw_ttl <= 0.0:
            raise SMATInvalidRequestError("ttl_s must be a positive finite number")
        effective_ttl = min(raw_ttl, self.config.max_wait_ttl_s)
        ttl_clamped = effective_ttl < raw_ttl

        now = self._now()
        ext_ids, ext_count = self._external_active_workers()
        wait_state: _WaitState | None = None

        with self._lock:
            self._sweep_expired_waits_locked(now)

            rec = self._peers.get(aid)
            if rec is not None and rec.status == "retired":
                raise SMATGuardrailError(
                    f"Agent '{aid}' is retired and cannot wait",
                    http_status=409,
                    code="agent_retired",
                    retryable=False,
                )

            # If waiting on a target that is already retired/crashed, wake immediately.
            if target_norm is not None:
                target_rec = self._peers.get(target_norm)
                if target_rec is not None and target_rec.status == "retired":
                    reason = "target_crashed" if target_rec.crashed else "target_retired"
                    return {
                        "ok": True,
                        "agent_id": aid,
                        "target_agent_id": target_norm,
                        "status": "active",
                        "waiting": False,
                        "woken": True,
                        "woke_by": target_norm,
                        "reason": reason,
                        "ttl_s": round(effective_ttl, 4),
                        "ttl_clamped": ttl_clamped,
                        "locks_held": 0,
                    }

                # Wait-graph DFS cycle rejection (HTTP 409)
                cycle = self._detect_wait_cycle_locked(aid, target_norm)
                if cycle is not None:
                    self._total_cycle_rejections += 1
                    raise SMATWaitCycleError(
                        f"Wait cycle detected: {' -> '.join(cycle)}",
                        cycle=cycle,
                    )

            # Ensure agent has a peer record (depth 0 if root worker), respecting active cap
            if rec is None:
                active_count = self._active_worker_count_locked(ext_ids, ext_count)
                if aid not in ext_ids and active_count >= self.config.max_active_workers:
                    raise SMATGuardrailError(
                        f"Active worker cap reached ({active_count}/{self.config.max_active_workers})",
                        http_status=429,
                        code="max_active_workers_exceeded",
                        retryable=True,
                        details={
                            "active_workers": active_count,
                            "max_active_workers": self.config.max_active_workers,
                        },
                    )
                rec = _PeerRecord(
                    agent_id=aid,
                    recruiter_id=None,
                    subtask="",
                    depth=0,
                    inherit_context=False,
                    handoff_note="",
                    created_at=now,
                    status="active",
                )
                self._peers[aid] = rec

            # Supersede any prior active wait for this agent
            prev_wait = self._active_waits.pop(aid, None)
            if prev_wait is not None and not prev_wait.woken:
                prev_wait.woken = True
                prev_wait.woke_by = aid
                prev_wait.wake_reason = "superseded"
                prev_wait.woken_at = now
                prev_wait.event.set()

            self._wait_seq += 1
            wait_state = _WaitState(
                wait_id=f"wait-{self._wait_seq:05d}",
                agent_id=aid,
                target_agent_id=target_norm,
                started_at=now,
                ttl_s=effective_ttl,
                expires_at=now + effective_ttl,
            )
            self._active_waits[aid] = wait_state
            rec.status = "waiting"

        # Lock is released here: ZERO locks held across wait.
        if not block:
            return {
                "ok": True,
                "agent_id": aid,
                "target_agent_id": target_norm,
                "wait_id": wait_state.wait_id,
                "status": "waiting",
                "waiting": True,
                "woken": False,
                "ttl_s": round(effective_ttl, 4),
                "ttl_clamped": ttl_clamped,
                "expires_at": round(wait_state.expires_at, 4),
                "locks_held": 0,
            }

        signaled = wait_state.event.wait(timeout=effective_ttl)
        done_now = self._now()
        with self._lock:
            if not signaled and not wait_state.woken:
                if self._active_waits.get(aid) is wait_state:
                    self._active_waits.pop(aid, None)
                wait_state.woken = True
                wait_state.woke_by = "coordinator:ttl"
                wait_state.wake_reason = "ttl_expired"
                wait_state.woken_at = done_now
                rec = self._peers.get(aid)
                if rec is not None and rec.status == "waiting":
                    rec.status = "active"
                    rec.last_wake_reason = "ttl_expired"
                    rec.last_woke_by = "coordinator:ttl"
                    rec.last_woken_at = done_now
                self._total_wakes += 1
            rec = self._peers.get(aid)
            final_status = rec.status if rec is not None else "active"
            return {
                "ok": True,
                "agent_id": aid,
                "target_agent_id": target_norm,
                "wait_id": wait_state.wait_id,
                "status": final_status,
                "waiting": False,
                "woken": True,
                "timed_out": wait_state.wake_reason == "ttl_expired",
                "woke_by": wait_state.woke_by,
                "reason": wait_state.wake_reason,
                "ttl_s": round(effective_ttl, 4),
                "ttl_clamped": ttl_clamped,
                "locks_held": 0,
            }

    def wake(
        self,
        waker_id: str,
        target_agent_id: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """Idempotently resume a waiting agent."""
        wid = str(waker_id or "").strip()
        tid = str(target_agent_id or "").strip()
        if not wid:
            raise SMATInvalidRequestError("waker_id is required")
        if not tid:
            raise SMATInvalidRequestError("target_agent_id is required")
        wake_reason = str(reason or "").strip() or "woken"
        now = self._now()

        with self._lock:
            self._sweep_expired_waits_locked(now)
            ws = self._active_waits.pop(tid, None)
            rec = self._peers.get(tid)

            if ws is not None:
                ws.woken = True
                ws.woke_by = wid
                ws.wake_reason = wake_reason
                ws.woken_at = now
                if rec is not None and rec.status == "waiting":
                    rec.status = "active"
                    rec.last_wake_reason = wake_reason
                    rec.last_woke_by = wid
                    rec.last_woken_at = now
                self._total_wakes += 1
                ws.event.set()
                return {
                    "ok": True,
                    "waker_id": wid,
                    "target_agent_id": tid,
                    "wait_id": ws.wait_id,
                    "woken": True,
                    "already_active": False,
                    "already_retired": False,
                    "status": rec.status if rec is not None else "active",
                    "reason": wake_reason,
                }

            if rec is not None and rec.status == "retired":
                return {
                    "ok": True,
                    "waker_id": wid,
                    "target_agent_id": tid,
                    "woken": False,
                    "already_active": False,
                    "already_retired": True,
                    "status": "retired",
                    "reason": "already_retired",
                }

            return {
                "ok": True,
                "waker_id": wid,
                "target_agent_id": tid,
                "woken": False,
                "already_active": True,
                "already_retired": False,
                "status": "active",
                "reason": rec.last_wake_reason if rec is not None and rec.last_wake_reason else "already_active",
            }

    def has_active_peer(self, agent_id: str) -> bool:
        """Return True when `agent_id` is currently tracked as active or waiting."""
        aid = str(agent_id or "").strip()
        if not aid:
            return False
        with self._lock:
            rec = self._peers.get(aid)
            return rec is not None and rec.status in ("active", "waiting")

    def retire(
        self,
        agent_id: str,
        artifacts: Sequence[str] | None = None,
        *,
        crashed: bool = False,
        reason: str = "",
        invoke_callback: bool = True,
    ) -> dict[str, Any]:
        """Permanently retire an agent, release claims/leases, auto-wake waiters, and track churn."""
        aid = str(agent_id or "").strip()
        if not aid:
            raise SMATInvalidRequestError("agent_id is required")
        norm_artifacts = [str(a).strip() for a in (artifacts or ()) if str(a).strip()]
        now = self._now()

        events_to_set: list[threading.Event] = []
        woken_waiters: list[str] = []
        claims_released: list[str] = []
        worktree_leases_released: list[str] = []
        churn_triggered = False
        churn_backoff_s = 0.0
        churn_cooldown_until: float | None = None

        with self._lock:
            self._sweep_expired_waits_locked(now)
            rec = self._peers.get(aid)
            if rec is None:
                rec = _PeerRecord(
                    agent_id=aid,
                    recruiter_id=None,
                    subtask="",
                    depth=0,
                    inherit_context=False,
                    handoff_note="",
                    created_at=now,
                    status="active",
                )
                self._peers[aid] = rec

            already_retired = rec.status == "retired"
            if not already_retired:
                rec.status = "retired"
                rec.retired_at = now
                rec.crashed = bool(crashed)
                rec.artifacts = norm_artifacts
                claims_released = sorted(rec.claims)
                worktree_leases_released = sorted(rec.worktree_leases)
                rec.claims.clear()
                rec.worktree_leases.clear()
                self._total_retires += 1

                # Wake self if waiting
                self_wait = self._active_waits.pop(aid, None)
                if self_wait is not None and not self_wait.woken:
                    self_wait.woken = True
                    self_wait.woke_by = aid
                    self_wait.wake_reason = "self_crashed" if crashed else "self_retired"
                    self_wait.woken_at = now
                    events_to_set.append(self_wait.event)

                # Track < 30s zero-artifact churn cooldown for the recruiter
                lifetime_s = max(0.0, now - rec.created_at)
                if rec.recruiter_id is not None:
                    if lifetime_s < self.config.churn_min_lifetime_s and len(norm_artifacts) == 0:
                        cs = self._churn.setdefault(rec.recruiter_id, _ChurnState())
                        cs.consecutive_churns += 1
                        cs.total_churns += 1
                        cs.last_churn_at = now
                        churn_backoff_s = min(
                            self.config.churn_max_cooldown_s,
                            self.config.churn_base_cooldown_s * (2 ** (cs.consecutive_churns - 1)),
                        )
                        cs.cooldown_until = now + churn_backoff_s
                        rec.churn_counted = True
                        rec.churn_streak_id = cs.streak_id
                        churn_triggered = True
                        churn_cooldown_until = cs.cooldown_until
                    else:
                        cs = self._churn.get(rec.recruiter_id)
                        if cs is not None:
                            if cs.consecutive_churns > 0:
                                cs.streak_id += 1
                            cs.consecutive_churns = 0
            else:
                lifetime_s = max(0.0, (rec.retired_at or now) - rec.created_at)
                if norm_artifacts and len(rec.artifacts) == 0:
                    rec.artifacts = norm_artifacts
                    if rec.churn_counted and rec.recruiter_id is not None:
                        rec.churn_counted = False
                        cs = self._churn.get(rec.recruiter_id)
                        if cs is not None:
                            cs.total_churns = max(0, cs.total_churns - 1)
                            if rec.churn_streak_id == cs.streak_id:
                                cs.consecutive_churns = max(0, cs.consecutive_churns - 1)
                                if cs.consecutive_churns == 0:
                                    cs.cooldown_until = 0.0

            # Always auto-wake any agents currently waiting on this agent
            waiter_reason = "target_crashed" if (crashed or rec.crashed) else "target_retired"
            target_waiters = [
                wid for wid, ws in self._active_waits.items() if ws.target_agent_id == aid
            ]
            for wid in target_waiters:
                ws = self._active_waits.pop(wid)
                ws.woken = True
                ws.woke_by = aid
                ws.wake_reason = waiter_reason
                ws.woken_at = now
                w_rec = self._peers.get(wid)
                if w_rec is not None and w_rec.status == "waiting":
                    w_rec.status = "active"
                    w_rec.last_wake_reason = waiter_reason
                    w_rec.last_woke_by = aid
                    w_rec.last_woken_at = now
                self._total_wakes += 1
                woken_waiters.append(wid)
                events_to_set.append(ws.event)

        # Set events and invoke external lease-release callback outside self._lock
        for ev in events_to_set:
            ev.set()

        external_leases_released = 0
        if invoke_callback and not already_retired and self._on_retire is not None:
            retire_reason = str(reason or ("crash" if crashed else "retire"))
            try:
                external_leases_released = int(self._on_retire(aid, retire_reason) or 0)
            except Exception:
                external_leases_released = 0

        return {
            "ok": True,
            "agent_id": aid,
            "status": "retired",
            "crashed": bool(crashed or rec.crashed),
            "already_retired": already_retired,
            "artifacts": list(rec.artifacts),
            "lifetime_s": round(lifetime_s, 4),
            "woken_waiters": woken_waiters,
            "claims_released": claims_released,
            "worktree_leases_released": worktree_leases_released,
            "leases_released": external_leases_released + len(worktree_leases_released),
            "churn_triggered": churn_triggered,
            "churn_backoff_s": round(churn_backoff_s, 4),
            "churn_cooldown_until": round(churn_cooldown_until, 4) if churn_cooldown_until is not None else None,
        }

    def mark_crashed(
        self,
        agent_id: str,
        *,
        reason: str = "crash",
        invoke_callback: bool = True,
    ) -> dict[str, Any]:
        """Mark an agent as crashed, auto-waking waiters and releasing claims/leases."""
        return self.retire(
            agent_id,
            artifacts=None,
            crashed=True,
            reason=reason,
            invoke_callback=invoke_callback,
        )

    def health_summary(self) -> dict[str, Any]:
        now = self._now()
        with self._lock:
            self._sweep_expired_waits_locked(now)
            self._prune_rate_window_locked(now)
            return {
                "enabled": True,
                "active_peers": sum(1 for r in self._peers.values() if r.status == "active"),
                "waiting_peers": sum(1 for r in self._peers.values() if r.status == "waiting"),
                "retired_peers": sum(1 for r in self._peers.values() if r.status == "retired"),
                "total_recruits": self._total_recruits,
                "backpressure_active": self._consecutive_breach_windows >= self.config.backpressure_breach_windows,
                "consecutive_breach_windows": self._consecutive_breach_windows,
            }

    def status(self, *, agent_id: str | None = None) -> dict[str, Any]:
        """Return a complete snapshot of lifecycle state, wait graph, and guardrails."""
        now = self._now()
        self._sample_health_if_due(now)
        ext_ids, ext_count = self._external_active_workers()
        aid_filter = str(agent_id or "").strip() or None

        with self._lock:
            self._sweep_expired_waits_locked(now)
            self._prune_rate_window_locked(now)
            active_workers = self._active_worker_count_locked(ext_ids, ext_count)
            peers_list = [
                rec.to_dict()
                for aid, rec in sorted(self._peers.items())
                if aid_filter is None or aid == aid_filter
            ]
            waits_list = [
                ws.to_dict(now=now)
                for aid, ws in sorted(self._active_waits.items())
                if aid_filter is None or aid == aid_filter or ws.target_agent_id == aid_filter
            ]
            wait_graph = {
                aid: ws.target_agent_id
                for aid, ws in sorted(self._active_waits.items())
                if ws.target_agent_id is not None
            }
            churn_cooldowns = {
                rid: {
                    "consecutive_churns": cs.consecutive_churns,
                    "total_churns": cs.total_churns,
                    "cooldown_active": now < cs.cooldown_until,
                    "remaining_s": round(max(0.0, cs.cooldown_until - now), 4),
                }
                for rid, cs in sorted(self._churn.items())
            }
            return {
                "ok": True,
                "enabled": True,
                "active_workers": active_workers,
                "active_peers": sum(1 for r in self._peers.values() if r.status == "active"),
                "waiting_peers": sum(1 for r in self._peers.values() if r.status == "waiting"),
                "retired_peers": sum(1 for r in self._peers.values() if r.status == "retired"),
                "total_recruits": self._total_recruits,
                "total_retires": self._total_retires,
                "total_wakes": self._total_wakes,
                "recent_window_recruits": len(self._recruit_timestamps),
                "backpressure": {
                    "active": self._consecutive_breach_windows >= self.config.backpressure_breach_windows,
                    "consecutive_breach_windows": self._consecutive_breach_windows,
                    "required_breach_windows": self.config.backpressure_breach_windows,
                    "last_local_http_p95_ms": round(self._last_http_p95_ms, 4),
                    "last_lock_wait_p95_ms": round(self._last_lock_wait_p95_ms, 4),
                    "windows_observed": self._telemetry_windows_observed,
                },
                "rejections": {
                    "wait_cycles": self._total_cycle_rejections,
                    "backpressure": self._total_backpressure_rejections,
                    "rate_limit": self._total_rate_limit_rejections,
                    "churn_cooldown": self._total_churn_rejections,
                },
                "config": self.config.to_dict(),
                "peers": peers_list,
                "active_waits": waits_list,
                "wait_graph": wait_graph,
                "churn_cooldowns": churn_cooldowns,
            }
