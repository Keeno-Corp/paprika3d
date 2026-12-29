"""Pillar 3 — Negative-Only Affordance Field: O(1) Symbol Leases & Decaying Dead-End Repulsion.

Provides zero-prose negative coordination signals completely decoupled from
``DecisionBoardSlot.lock`` using Pillar 4's sharded-lock + copy-on-write (CoW)
immutable snapshot read pattern:

1. **O(1) ``(file, symbol)`` Edit Leases (``SymbolLeaseTable``)**:
   - 64 path-sharded write locks + lock-free immutable CoW shard snapshots.
   - TTL-backed lease acquisition, renewal, release, and conflict queries.
   - Disjoint symbols in the same file do not conflict; file-wide leases
     (``symbol=""``) conflict with any symbol lease on the same file.

2. **Decaying Dead-End Repulsion (``DeadEndRepulsionTable``)**:
   - Keys failing approaches by ``(file, symbol, normalized _extract_test_digest)``.
   - Combines hard TTL expiration with dual time + logical-step exponential
     weight decay so stale failures fade cleanly.
   - Automatically invalidates dead-ends whenever the underlying RCU generation
     or file ABI hash advances (or tests pass), so resolved dead-ends never
     remain sticky.
   - Strictly scoped to exact ``(file, symbol)`` matches to maintain 0 FP on
     unrelated clean controls.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import posixpath
import re
import secrets
import threading
import time
from typing import Any, Callable, Iterable, Literal, Mapping

from swarm_coordinator.hooks import _extract_test_digest

_NUM_SHARDS = 64
_SHARD_MASK = _NUM_SHARDS - 1

DEFAULT_LEASE_TTL_S = 120.0
MIN_LEASE_TTL_S = 1.0
MAX_LEASE_TTL_S = 3600.0

DEFAULT_DEADEND_TTL_S = 300.0
DEFAULT_DEADEND_HALF_LIFE_S = 90.0
DEFAULT_DEADEND_HALF_LIFE_STEPS = 6.0
DEFAULT_DEADEND_MIN_WEIGHT = 0.35
DEFAULT_DEADEND_MAX_WEIGHT = 2.0

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
_TMP_PATH_RE = re.compile(r"(?:/private)?/tmp/[^\s:\"',)]+")
_LINE_NUM_RE = re.compile(r":\d+(?::\d+)?\b")
_FP_HEX_RE = re.compile(r"^[0-9a-fA-F]{8,64}$")


def normalize_path(raw: str) -> str:
    """Normalize a repo-relative path to canonical POSIX form."""
    cleaned = str(raw or "").strip().replace("\\", "/")
    if not cleaned:
        return ""
    if "://" in cleaned:
        return cleaned
    cleaned = cleaned.lstrip("/")
    if not cleaned:
        return ""
    normalized = posixpath.normpath(cleaned).lstrip("/")
    return "" if normalized in ("", ".") else normalized


def normalize_symbol(raw: str | None) -> str:
    """Normalize a symbol identifier (empty string denotes file-wide scope)."""
    return str(raw or "").strip()


def _shard_index(path: str) -> int:
    return hash(path) & _SHARD_MASK


def _clamp_ttl(ttl_s: float | None, *, default: float, minimum: float, maximum: float) -> float:
    if ttl_s is None:
        return default
    try:
        val = float(ttl_s)
    except (TypeError, ValueError):
        return default
    if val != val:  # NaN
        return default
    return max(minimum, min(maximum, val))


def _bounded(text: str, limit: int) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 3)].rstrip() + "..."


@dataclass(frozen=True)
class SymbolLease:
    """Immutable TTL-backed edit lease on ``(path, symbol)``."""

    path: str
    symbol: str
    agent_id: str
    acquired_at: float
    expires_at: float
    ttl_s: float
    lease_token: str
    revision: int = 1
    rcu_generation: int = 0
    abi_hash: str = ""

    def remaining_s(self, now: float) -> float:
        return max(0.0, self.expires_at - now)

    def to_dict(self, *, now: float | None = None, include_token: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "path": self.path,
            "symbol": self.symbol,
            "agent_id": self.agent_id,
            "acquired_at": round(self.acquired_at, 6),
            "expires_at": round(self.expires_at, 6),
            "ttl_s": round(self.ttl_s, 3),
            "revision": self.revision,
            "rcu_generation": self.rcu_generation,
            "abi_hash": self.abi_hash,
        }
        if include_token:
            out["lease_token"] = self.lease_token
        if now is not None:
            out["remaining_s"] = round(self.remaining_s(now), 3)
        return out


class SymbolLeaseTable:
    """O(1) TTL-backed ``(file, symbol)`` lease table with sharded writes and lock-free CoW reads."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        default_ttl_s: float = DEFAULT_LEASE_TTL_S,
    ) -> None:
        self._clock = clock
        self._default_ttl_s = _clamp_ttl(
            default_ttl_s, default=DEFAULT_LEASE_TTL_S, minimum=MIN_LEASE_TTL_S, maximum=MAX_LEASE_TTL_S
        )
        self._shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        self._shard_maps: list[dict[str, dict[str, SymbolLease]]] = [{} for _ in range(_NUM_SHARDS)]
        # Atomic reference swap per shard: readers never acquire any lock.
        self._shard_snapshots: list[dict[str, dict[str, SymbolLease]]] = [{} for _ in range(_NUM_SHARDS)]
        self._has_writes = False

    def _publish_shard_locked(self, shard_idx: int, now: float | None = None) -> None:
        eff_now = float(self._clock()) if now is None else now
        shard_map = self._shard_maps[shard_idx]
        snapshot: dict[str, dict[str, SymbolLease]] = {}
        empty_paths: list[str] = []
        for p, sym_map in shard_map.items():
            expired = [sym for sym, lease in sym_map.items() if lease.expires_at <= eff_now]
            for sym in expired:
                del sym_map[sym]
            if sym_map:
                snapshot[p] = dict(sym_map)
            else:
                empty_paths.append(p)
        for p in empty_paths:
            shard_map.pop(p, None)
        self._shard_snapshots[shard_idx] = snapshot

    def _prune_path_locked(self, shard_idx: int, path: str, now: float) -> dict[str, SymbolLease]:
        shard_map = self._shard_maps[shard_idx]
        sym_map = shard_map.get(path)
        if not sym_map:
            return {}
        expired = [sym for sym, lease in sym_map.items() if lease.expires_at <= now]
        for sym in expired:
            del sym_map[sym]
        if not sym_map:
            shard_map.pop(path, None)
            return {}
        return sym_map

    def acquire(
        self,
        agent_id: str,
        path: str,
        symbol: str = "",
        *,
        ttl_s: float | None = None,
        rcu_generation: int = 0,
        abi_hash: str = "",
    ) -> dict[str, Any]:
        """Acquire or idempotently renew a TTL lease on ``(path, symbol)``."""
        agent = str(agent_id or "").strip()
        norm_path = normalize_path(path)
        norm_sym = normalize_symbol(symbol)
        if not agent or not norm_path:
            raise ValueError("agent_id and path must be non-empty")
        eff_ttl = _clamp_ttl(
            ttl_s, default=self._default_ttl_s, minimum=MIN_LEASE_TTL_S, maximum=MAX_LEASE_TTL_S
        )
        now = float(self._clock())
        shard_idx = _shard_index(norm_path)
        with self._shards[shard_idx]:
            sym_map = self._prune_path_locked(shard_idx, norm_path, now)
            conflicts: list[SymbolLease] = []
            if norm_sym == "":
                # File-wide lease conflicts with any active peer lease on the file.
                for lease in sym_map.values():
                    if lease.agent_id != agent and lease.expires_at > now:
                        conflicts.append(lease)
            else:
                file_lease = sym_map.get("")
                if file_lease is not None and file_lease.agent_id != agent and file_lease.expires_at > now:
                    conflicts.append(file_lease)
                exact_lease = sym_map.get(norm_sym)
                if exact_lease is not None and exact_lease.agent_id != agent and exact_lease.expires_at > now:
                    conflicts.append(exact_lease)

            if conflicts:
                self._publish_shard_locked(shard_idx)
                return {
                    "ok": True,
                    "acquired": False,
                    "renewed": False,
                    "conflict": True,
                    "lease": None,
                    "conflicts": [c.to_dict(now=now) for c in conflicts],
                }

            existing = sym_map.get(norm_sym)
            renewed = existing is not None and existing.agent_id == agent
            token = existing.lease_token if renewed and existing is not None else secrets.token_hex(8)
            rev = (existing.revision + 1) if renewed and existing is not None else 1
            eff_gen = int(rcu_generation or (existing.rcu_generation if existing is not None else 0))
            eff_abi = str(abi_hash or (existing.abi_hash if existing is not None else ""))
            lease = SymbolLease(
                path=norm_path,
                symbol=norm_sym,
                agent_id=agent,
                acquired_at=existing.acquired_at if renewed and existing is not None else now,
                expires_at=now + eff_ttl,
                ttl_s=eff_ttl,
                lease_token=token,
                revision=rev,
                rcu_generation=eff_gen,
                abi_hash=eff_abi,
            )
            self._shard_maps[shard_idx].setdefault(norm_path, {})[norm_sym] = lease
            self._publish_shard_locked(shard_idx)
            self._has_writes = True
            return {
                "ok": True,
                "acquired": True,
                "renewed": renewed,
                "conflict": False,
                "lease": lease.to_dict(now=now, include_token=True),
                "conflicts": [],
            }

    def renew(
        self,
        agent_id: str,
        path: str,
        symbol: str = "",
        *,
        ttl_s: float | None = None,
        lease_token: str | None = None,
        rcu_generation: int | None = None,
        abi_hash: str | None = None,
    ) -> dict[str, Any]:
        """Extend the TTL of an existing lease owned by ``agent_id``."""
        agent = str(agent_id or "").strip()
        norm_path = normalize_path(path)
        norm_sym = normalize_symbol(symbol)
        if not agent or not norm_path:
            raise ValueError("agent_id and path must be non-empty")
        eff_ttl = _clamp_ttl(
            ttl_s, default=self._default_ttl_s, minimum=MIN_LEASE_TTL_S, maximum=MAX_LEASE_TTL_S
        )
        now = float(self._clock())
        shard_idx = _shard_index(norm_path)
        with self._shards[shard_idx]:
            sym_map = self._prune_path_locked(shard_idx, norm_path, now)
            existing = sym_map.get(norm_sym)
            if existing is None:
                self._publish_shard_locked(shard_idx)
                return {
                    "ok": True,
                    "renewed": False,
                    "reason": "not_found_or_expired",
                    "lease": None,
                }
            if existing.agent_id != agent:
                return {
                    "ok": True,
                    "renewed": False,
                    "reason": "owned_by_peer",
                    "lease": None,
                    "owner": existing.agent_id,
                }
            if lease_token and existing.lease_token != lease_token:
                return {
                    "ok": True,
                    "renewed": False,
                    "reason": "token_mismatch",
                    "lease": None,
                }
            updated = SymbolLease(
                path=existing.path,
                symbol=existing.symbol,
                agent_id=existing.agent_id,
                acquired_at=existing.acquired_at,
                expires_at=now + eff_ttl,
                ttl_s=eff_ttl,
                lease_token=existing.lease_token,
                revision=existing.revision + 1,
                rcu_generation=existing.rcu_generation if rcu_generation is None else int(rcu_generation),
                abi_hash=existing.abi_hash if abi_hash is None else str(abi_hash),
            )
            self._shard_maps[shard_idx][norm_path][norm_sym] = updated
            self._publish_shard_locked(shard_idx)
            return {
                "ok": True,
                "renewed": True,
                "lease": updated.to_dict(now=now, include_token=True),
            }

    def release(
        self,
        agent_id: str,
        path: str = "",
        symbol: str | None = None,
        *,
        lease_token: str | None = None,
    ) -> dict[str, Any]:
        """Release one lease, all leases for ``agent_id`` on ``path``, or all leases for ``agent_id``."""
        agent = str(agent_id or "").strip()
        if not agent:
            raise ValueError("agent_id must be non-empty")
        if not self._has_writes:
            return {"ok": True, "released": 0}
        now = float(self._clock())
        norm_path = normalize_path(path) if path else ""
        released = 0
        if norm_path:
            shard_idx = _shard_index(norm_path)
            with self._shards[shard_idx]:
                sym_map = self._prune_path_locked(shard_idx, norm_path, now)
                if symbol is not None:
                    norm_sym = normalize_symbol(symbol)
                    existing = sym_map.get(norm_sym)
                    if (
                        existing is not None
                        and existing.agent_id == agent
                        and (not lease_token or existing.lease_token == lease_token)
                    ):
                        del sym_map[norm_sym]
                        released += 1
                else:
                    to_del = [
                        sym
                        for sym, lease in sym_map.items()
                        if lease.agent_id == agent and (not lease_token or lease.lease_token == lease_token)
                    ]
                    for sym in to_del:
                        del sym_map[sym]
                        released += 1
                if not sym_map:
                    self._shard_maps[shard_idx].pop(norm_path, None)
                self._publish_shard_locked(shard_idx)
            return {"ok": True, "released": released}

        # Release all leases held by agent across all shards.
        for shard_idx in range(_NUM_SHARDS):
            if not self._shard_snapshots[shard_idx]:
                continue
            with self._shards[shard_idx]:
                changed = False
                for p in list(self._shard_maps[shard_idx].keys()):
                    sym_map = self._prune_path_locked(shard_idx, p, now)
                    to_del = [
                        sym
                        for sym, lease in sym_map.items()
                        if lease.agent_id == agent and (not lease_token or lease.lease_token == lease_token)
                    ]
                    if to_del:
                        for sym in to_del:
                            del sym_map[sym]
                            released += 1
                        if not sym_map:
                            self._shard_maps[shard_idx].pop(p, None)
                        changed = True
                if changed:
                    self._publish_shard_locked(shard_idx)
        return {"ok": True, "released": released}

    def query_raw(
        self,
        *,
        agent_id: str = "",
        paths: Iterable[str] = (),
        symbols: Iterable[str] = (),
        include_self: bool = False,
    ) -> tuple[list[SymbolLease], float]:
        """Lock-free O(1)-per-path conflict query against immutable CoW shard snapshots."""
        now = float(self._clock())
        if not self._has_writes:
            return [], now
        agent = str(agent_id or "").strip()
        norm_paths = [p for raw in paths if (p := normalize_path(raw))]
        norm_symbols = tuple(dict.fromkeys(s for raw in symbols if (s := normalize_symbol(raw))))
        matches: list[SymbolLease] = []
        seen: set[tuple[str, str]] = set()

        def _consider(lease: SymbolLease | None) -> None:
            if lease is None or lease.expires_at <= now:
                return
            if not include_self and agent and lease.agent_id == agent:
                return
            key = (lease.path, lease.symbol)
            if key not in seen:
                seen.add(key)
                matches.append(lease)

        if not norm_paths:
            for snap in self._shard_snapshots:
                if not snap:
                    continue
                for sym_map in snap.values():
                    if norm_symbols:
                        _consider(sym_map.get(""))
                        for sym in norm_symbols:
                            _consider(sym_map.get(sym))
                    else:
                        for lease in sym_map.values():
                            _consider(lease)
            matches.sort(key=lambda item: (item.path, item.symbol, item.agent_id))
            return matches, now

        for p in norm_paths:
            snap = self._shard_snapshots[_shard_index(p)]
            sym_map = snap.get(p)
            if not sym_map:
                continue
            if norm_symbols:
                _consider(sym_map.get(""))
                for sym in norm_symbols:
                    _consider(sym_map.get(sym))
            else:
                for lease in sym_map.values():
                    _consider(lease)

        matches.sort(key=lambda item: (item.path, item.symbol, item.agent_id))
        return matches, now

    def query(
        self,
        *,
        agent_id: str = "",
        paths: Iterable[str] = (),
        symbols: Iterable[str] = (),
        include_self: bool = False,
    ) -> dict[str, Any]:
        """Lock-free O(1) conflict query returning JSON-serializable payload."""
        matches, now = self.query_raw(
            agent_id=agent_id, paths=paths, symbols=symbols, include_self=include_self
        )
        return {
            "ok": True,
            "has_conflict": bool(matches),
            "count": len(matches),
            "leases": [m.to_dict(now=now) for m in matches],
        }

    def active_count(self) -> int:
        """Lock-free count of non-expired leases across all CoW snapshots."""
        if not self._has_writes:
            return 0
        now = float(self._clock())
        total = 0
        for snap in self._shard_snapshots:
            for sym_map in snap.values():
                for lease in sym_map.values():
                    if lease.expires_at > now:
                        total += 1
        return total

    @staticmethod
    def format_briefing(conflicts: Iterable[SymbolLease], *, now: float, max_items: int = 3) -> str:
        """Format active peer leases as a concise zero-prose negative signal."""
        items = list(conflicts)[:max_items]
        if not items:
            return ""
        parts = []
        for lease in items:
            target = f"{lease.path}:{lease.symbol}" if lease.symbol else lease.path
            rem = max(1, int(round(lease.remaining_s(now))))
            parts.append(f"{lease.agent_id} holds {target} (ttl={rem}s)")
        return f"[LEASE_CONFLICT] {'; '.join(parts)}"


def normalize_test_digest(test_digest: str) -> tuple[str, str]:
    """Normalize a ``_extract_test_digest`` string into ``(stable_fp, compact_summary)``.

    Returns ``("", "")`` for empty or passing (``PASS ...``) digests so clean test runs
    are never recorded as dead-ends.
    """
    raw = _ANSI_RE.sub("", str(test_digest or "")).strip()
    if not raw or raw.upper().startswith("PASS "):
        return "", ""
    if " | fp:" in raw:
        head, _, fp_tail = raw.partition(" | fp:")
        candidate = fp_tail.strip().split()[0] if fp_tail.strip() else ""
        if _FP_HEX_RE.match(candidate):
            return f"fp:{candidate[:24].lower()}", _bounded(head, 140)
    normalized = _HEX_ADDR_RE.sub("<addr>", raw)
    normalized = _TMP_PATH_RE.sub("<tmp>", normalized)
    normalized = _LINE_NUM_RE.sub(":<line>", normalized)
    normalized = " ".join(normalized.split())
    if not normalized:
        return "", ""
    fp = sha256(normalized.encode("utf-8", errors="replace")).hexdigest()[:24]
    return f"norm:{fp}", _bounded(normalized, 140)


def extract_normalized_test_digest(
    command: str,
    tail: str,
    status: Literal["worked", "failed", "partial"],
    *,
    cwd: Path | None = None,
) -> tuple[str, str, str]:
    """Compute ``(raw_digest, digest_fp, compact_summary)`` via ``hooks._extract_test_digest``."""
    raw_digest = _extract_test_digest(command, tail, status, cwd=cwd)
    digest_fp, summary = normalize_test_digest(raw_digest)
    return raw_digest, digest_fp, summary


@dataclass(frozen=True)
class DeadEndRecord:
    """Immutable decaying dead-end record keyed by ``(path, symbol, digest_fp)``."""

    path: str
    symbol: str
    digest_fp: str
    digest_summary: str
    agent_id: str
    reporters: tuple[str, ...]
    hit_count: int
    base_weight: float
    recorded_at: float
    recorded_step: int
    ttl_s: float
    half_life_s: float
    half_life_steps: float
    rcu_generation: int = 0
    abi_hash: str = ""
    approach_fp: str = ""

    def effective_weight(
        self,
        *,
        now: float,
        current_step: int,
        current_rcu_gen: int = 0,
        current_abi_hash: str = "",
    ) -> float:
        if current_rcu_gen > self.rcu_generation:
            return 0.0
        if current_abi_hash and self.abi_hash != current_abi_hash:
            return 0.0
        age_s = max(0.0, now - self.recorded_at)
        if age_s >= self.ttl_s:
            return 0.0
        step_delta = max(0, current_step - self.recorded_step)
        w_time = 0.5 ** (age_s / self.half_life_s) if self.half_life_s > 0 else 1.0
        w_step = 0.5 ** (step_delta / self.half_life_steps) if self.half_life_steps > 0 else 1.0
        return self.base_weight * w_time * w_step

    def to_dict(
        self,
        *,
        now: float | None = None,
        current_step: int | None = None,
        weight: float | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "path": self.path,
            "symbol": self.symbol,
            "digest_fp": self.digest_fp,
            "digest_summary": self.digest_summary,
            "agent_id": self.agent_id,
            "reporters": list(self.reporters),
            "hit_count": self.hit_count,
            "base_weight": round(self.base_weight, 4),
            "recorded_at": round(self.recorded_at, 6),
            "recorded_step": self.recorded_step,
            "ttl_s": round(self.ttl_s, 3),
            "half_life_s": round(self.half_life_s, 3),
            "half_life_steps": round(self.half_life_steps, 3),
            "rcu_generation": self.rcu_generation,
            "abi_hash": self.abi_hash,
        }
        if self.approach_fp:
            out["approach_fp"] = self.approach_fp
        if weight is not None:
            out["weight"] = round(weight, 4)
        if now is not None:
            out["remaining_s"] = round(max(0.0, self.ttl_s - max(0.0, now - self.recorded_at)), 3)
        if current_step is not None:
            out["step_age"] = max(0, current_step - self.recorded_step)
        return out


class DeadEndRepulsionTable:
    """Decaying dead-end repulsion table with sharded writes, lock-free CoW reads, and RCU/ABI auto-invalidation."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        default_ttl_s: float = DEFAULT_DEADEND_TTL_S,
        default_half_life_s: float = DEFAULT_DEADEND_HALF_LIFE_S,
        default_half_life_steps: float = DEFAULT_DEADEND_HALF_LIFE_STEPS,
        min_surface_weight: float = DEFAULT_DEADEND_MIN_WEIGHT,
        max_weight: float = DEFAULT_DEADEND_MAX_WEIGHT,
    ) -> None:
        self._clock = clock
        self._default_ttl_s = max(1.0, float(default_ttl_s))
        self._default_half_life_s = max(1.0, float(default_half_life_s))
        self._default_half_life_steps = max(0.5, float(default_half_life_steps))
        self._min_surface_weight = max(0.01, float(min_surface_weight))
        self._max_weight = max(1.0, float(max_weight))
        self._shards = tuple(threading.Lock() for _ in range(_NUM_SHARDS))
        # path -> {(symbol, digest_fp): DeadEndRecord}
        self._shard_maps: list[dict[str, dict[tuple[str, str], DeadEndRecord]]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        self._shard_snapshots: list[dict[str, dict[tuple[str, str], DeadEndRecord]]] = [
            {} for _ in range(_NUM_SHARDS)
        ]
        # path -> (rcu_generation, abi_hash)
        self._shard_meta: list[dict[str, tuple[int, str]]] = [{} for _ in range(_NUM_SHARDS)]
        self._shard_meta_snapshots: list[dict[str, tuple[int, str]]] = [{} for _ in range(_NUM_SHARDS)]
        self._step_lock = threading.Lock()
        self._step = 0
        self._global_rcu_generation = 0
        self._rcu_sync_stamp: tuple[str, int, int, int] | None = None
        self._has_writes = False

    @property
    def current_step(self) -> int:
        return self._step

    @property
    def current_rcu_generation(self) -> int:
        return self._global_rcu_generation

    def advance_step(self, delta: int = 1) -> int:
        """Advance the logical step counter used for step-based exponential decay."""
        step_inc = max(0, int(delta))
        if step_inc == 0:
            return self._step
        with self._step_lock:
            self._step += step_inc
            return self._step

    def _publish_shard_locked(
        self, shard_idx: int, now: float | None = None, step: int | None = None
    ) -> None:
        eff_now = float(self._clock()) if now is None else now
        eff_step = self._step if step is None else step
        shard_map = self._shard_maps[shard_idx]
        snapshot: dict[str, dict[tuple[str, str], DeadEndRecord]] = {}
        empty_paths: list[str] = []
        for p, entries in shard_map.items():
            cur_gen, cur_abi = self._effective_path_meta_locked(shard_idx, p)
            stale = [
                key
                for key, rec in entries.items()
                if rec.effective_weight(
                    now=eff_now,
                    current_step=eff_step,
                    current_rcu_gen=cur_gen,
                    current_abi_hash=cur_abi,
                )
                <= 0.0
            ]
            for key in stale:
                del entries[key]
            if entries:
                snapshot[p] = dict(entries)
            else:
                empty_paths.append(p)
        for p in empty_paths:
            shard_map.pop(p, None)
        self._shard_snapshots[shard_idx] = snapshot
        self._shard_meta_snapshots[shard_idx] = dict(self._shard_meta[shard_idx])

    def _effective_path_meta_locked(self, shard_idx: int, path: str) -> tuple[int, str]:
        p_gen, p_abi = self._shard_meta[shard_idx].get(path, (0, ""))
        return max(self._global_rcu_generation, p_gen), p_abi

    def _prune_path_locked(self, shard_idx: int, path: str, now: float, step: int) -> dict[tuple[str, str], DeadEndRecord]:
        entries = self._shard_maps[shard_idx].get(path)
        if not entries:
            return {}
        cur_gen, cur_abi = self._effective_path_meta_locked(shard_idx, path)
        stale = [
            key
            for key, rec in entries.items()
            if rec.effective_weight(
                now=now, current_step=step, current_rcu_gen=cur_gen, current_abi_hash=cur_abi
            )
            <= 0.0
        ]
        for key in stale:
            del entries[key]
        if not entries:
            self._shard_maps[shard_idx].pop(path, None)
            return {}
        return entries

    def record(
        self,
        *,
        agent_id: str,
        path: str,
        symbol: str = "",
        test_digest: str = "",
        command: str = "",
        output_tail: str = "",
        attempt_status: Literal["worked", "failed", "partial"] = "failed",
        cwd: Path | None = None,
        ttl_s: float | None = None,
        half_life_s: float | None = None,
        half_life_steps: float | None = None,
        rcu_generation: int | None = None,
        abi_hash: str | None = None,
        approach_fp: str = "",
    ) -> dict[str, Any]:
        """Record a failing approach fingerprint keyed by ``(path, symbol, normalized _extract_test_digest)``."""
        agent = str(agent_id or "unknown").strip() or "unknown"
        norm_path = normalize_path(path)
        norm_sym = normalize_symbol(symbol)
        if not norm_path:
            raise ValueError("path must be non-empty")

        raw_digest = str(test_digest or "").strip()
        if not raw_digest and (command or output_tail):
            raw_digest = _extract_test_digest(command, output_tail, attempt_status, cwd=cwd)
        digest_fp, digest_summary = normalize_test_digest(raw_digest)
        if not digest_fp:
            return {
                "ok": True,
                "recorded": False,
                "reason": "non_failure_or_empty_digest",
                "record": None,
            }

        eff_ttl = max(1.0, float(ttl_s)) if ttl_s is not None else self._default_ttl_s
        eff_hl_s = max(1.0, float(half_life_s)) if half_life_s is not None else self._default_half_life_s
        eff_hl_steps = (
            max(0.5, float(half_life_steps)) if half_life_steps is not None else self._default_half_life_steps
        )
        now = float(self._clock())
        step = self._step
        shard_idx = _shard_index(norm_path)
        with self._shards[shard_idx]:
            cur_gen, cur_abi = self._effective_path_meta_locked(shard_idx, norm_path)
            eff_gen = cur_gen if rcu_generation is None else max(int(rcu_generation), 0)
            if eff_gen > cur_gen:
                self._shard_meta[shard_idx][norm_path] = (eff_gen, cur_abi)
                cur_gen = eff_gen
            eff_abi = cur_abi if abi_hash is None else str(abi_hash)
            if not cur_abi and eff_abi:
                self._shard_meta[shard_idx][norm_path] = (cur_gen, eff_abi)
                cur_abi = eff_abi

            entries = self._prune_path_locked(shard_idx, norm_path, now, step)
            # If caller explicitly passed an older RCU generation or stale ABI, refuse to record stale failure.
            if eff_gen < cur_gen or (cur_abi and eff_abi != cur_abi):
                self._publish_shard_locked(shard_idx)
                return {
                    "ok": True,
                    "recorded": False,
                    "reason": "stale_generation_or_abi",
                    "record": None,
                }

            key = (norm_sym, digest_fp)
            existing = entries.get(key)
            if existing is not None:
                prior_w = existing.effective_weight(
                    now=now, current_step=step, current_rcu_gen=cur_gen, current_abi_hash=cur_abi
                )
                new_base = min(self._max_weight, max(1.0, prior_w + 0.5))
                reporters = (
                    existing.reporters
                    if agent in existing.reporters
                    else (*existing.reporters, agent)
                )
                hit_count = existing.hit_count + 1
            else:
                new_base = 1.0
                reporters = (agent,)
                hit_count = 1

            rec = DeadEndRecord(
                path=norm_path,
                symbol=norm_sym,
                digest_fp=digest_fp,
                digest_summary=digest_summary,
                agent_id=agent,
                reporters=reporters,
                hit_count=hit_count,
                base_weight=new_base,
                recorded_at=now,
                recorded_step=step,
                ttl_s=eff_ttl,
                half_life_s=eff_hl_s,
                half_life_steps=eff_hl_steps,
                rcu_generation=eff_gen,
                abi_hash=eff_abi,
                approach_fp=str(approach_fp or "").strip()[:32],
            )
            self._shard_maps[shard_idx].setdefault(norm_path, {})[key] = rec
            self._publish_shard_locked(shard_idx)
            self._has_writes = True
            return {
                "ok": True,
                "recorded": True,
                "record": rec.to_dict(now=now, current_step=step, weight=new_base),
            }

    def advance_rcu_generation(
        self,
        generation: int,
        *,
        paths: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Advance RCU generation and automatically invalidate dead-ends from older generations."""
        gen = max(0, int(generation))
        invalidated = 0
        if paths is None:
            if gen > self._global_rcu_generation:
                self._global_rcu_generation = gen
            if not self._has_writes:
                return {"ok": True, "rcu_generation": self._global_rcu_generation, "invalidated": 0}
            for shard_idx in range(_NUM_SHARDS):
                if not self._shard_snapshots[shard_idx]:
                    continue
                with self._shards[shard_idx]:
                    changed = False
                    for p in list(self._shard_maps[shard_idx].keys()):
                        entries = self._shard_maps[shard_idx][p]
                        stale = [k for k, rec in entries.items() if rec.rcu_generation < gen]
                        if stale:
                            for k in stale:
                                del entries[k]
                                invalidated += 1
                            if not entries:
                                self._shard_maps[shard_idx].pop(p, None)
                            changed = True
                    if changed:
                        self._publish_shard_locked(shard_idx)
            return {"ok": True, "rcu_generation": self._global_rcu_generation, "invalidated": invalidated}

        for raw in paths:
            norm_path = normalize_path(raw)
            if not norm_path:
                continue
            shard_idx = _shard_index(norm_path)
            with self._shards[shard_idx]:
                old_gen, old_abi = self._shard_meta[shard_idx].get(norm_path, (0, ""))
                new_gen = max(old_gen, gen)
                self._shard_meta[shard_idx][norm_path] = (new_gen, old_abi)
                entries = self._shard_maps[shard_idx].get(norm_path)
                if entries:
                    stale = [k for k, rec in entries.items() if rec.rcu_generation < new_gen]
                    for k in stale:
                        del entries[k]
                        invalidated += 1
                    if not entries:
                        self._shard_maps[shard_idx].pop(norm_path, None)
                self._publish_shard_locked(shard_idx)
        return {"ok": True, "rcu_generation": gen, "invalidated": invalidated}

    def advance_file_abi(self, path: str, abi_hash: str) -> dict[str, Any]:
        """Advance a file's ABI hash and automatically invalidate dead-ends recorded under prior ABIs."""
        norm_path = normalize_path(path)
        new_abi = str(abi_hash or "").strip()
        if not norm_path or not new_abi:
            return {"ok": True, "path": norm_path, "abi_hash": new_abi, "invalidated": 0}
        invalidated = 0
        shard_idx = _shard_index(norm_path)
        with self._shards[shard_idx]:
            old_gen, _old_abi = self._shard_meta[shard_idx].get(norm_path, (0, ""))
            self._shard_meta[shard_idx][norm_path] = (old_gen, new_abi)
            entries = self._shard_maps[shard_idx].get(norm_path)
            if entries:
                stale = [k for k, rec in entries.items() if rec.abi_hash != new_abi]
                for k in stale:
                    del entries[k]
                    invalidated += 1
                if not entries:
                    self._shard_maps[shard_idx].pop(norm_path, None)
            self._publish_shard_locked(shard_idx)
        return {"ok": True, "path": norm_path, "abi_hash": new_abi, "invalidated": invalidated}

    def invalidate(
        self,
        *,
        paths: Iterable[str] = (),
        symbols: Iterable[str] = (),
        rcu_generation: int | None = None,
        abi_hashes: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Explicitly invalidate dead-ends by path/symbol, RCU generation, or file ABI hashes."""
        invalidated = 0
        if rcu_generation is not None:
            res = self.advance_rcu_generation(int(rcu_generation), paths=list(paths) if paths else None)
            invalidated += int(res.get("invalidated") or 0)
        if isinstance(abi_hashes, Mapping):
            for p, h in abi_hashes.items():
                if isinstance(p, str) and isinstance(h, str) and h:
                    res = self.advance_file_abi(p, h)
                    invalidated += int(res.get("invalidated") or 0)
        norm_paths = [p for raw in paths if (p := normalize_path(raw))]
        norm_symbols = {s for raw in symbols if (s := normalize_symbol(raw))}
        if norm_paths and rcu_generation is None and not abi_hashes:
            for p in norm_paths:
                shard_idx = _shard_index(p)
                with self._shards[shard_idx]:
                    entries = self._shard_maps[shard_idx].get(p)
                    if not entries:
                        continue
                    if norm_symbols:
                        to_del = [k for k in entries if k[0] in norm_symbols or k[0] == ""]
                    else:
                        to_del = list(entries.keys())
                    for k in to_del:
                        del entries[k]
                        invalidated += 1
                    if not entries:
                        self._shard_maps[shard_idx].pop(p, None)
                    self._publish_shard_locked(shard_idx)
        return {"ok": True, "invalidated": invalidated}

    def invalidate_by_agent(self, agent_id: str) -> dict[str, Any]:
        """Invalidate dead-end records reported by ``agent_id`` (e.g. after a pathless test_pass)."""
        agent = str(agent_id or "").strip()
        if not agent or not self._has_writes:
            return {"ok": True, "invalidated": 0}
        invalidated = 0
        for shard_idx in range(_NUM_SHARDS):
            if not self._shard_snapshots[shard_idx]:
                continue
            with self._shards[shard_idx]:
                changed = False
                for p, entries in list(self._shard_maps[shard_idx].items()):
                    to_del = [k for k, rec in entries.items() if agent in rec.reporters]
                    if not to_del:
                        continue
                    for k in to_del:
                        del entries[k]
                        invalidated += 1
                    if not entries:
                        self._shard_maps[shard_idx].pop(p, None)
                    changed = True
                if changed:
                    self._publish_shard_locked(shard_idx)
        return {"ok": True, "invalidated": invalidated}

    def query_raw(
        self,
        *,
        paths: Iterable[str],
        symbols: Iterable[str] = (),
        min_weight: float | None = None,
        rcu_generation: int = 0,
        abi_hashes: Mapping[str, str] | None = None,
        agent_id: str = "",
        exclude_self: bool = False,
    ) -> tuple[list[tuple[DeadEndRecord, float]], float, int]:
        """Lock-free O(1)-per-path query for active high-weight dead-ends.

        Strictly requires exact ``path`` match (and exact ``symbol`` match when both
        record and query specify a symbol) to guarantee 0 FP on unrelated clean controls.
        """
        now = float(self._clock())
        step = self._step
        if not self._has_writes:
            return [], now, step
        norm_paths = [p for raw in paths if (p := normalize_path(raw))]
        if not norm_paths:
            return [], now, step
        norm_symbols = {s for raw in symbols if (s := normalize_symbol(raw))}
        threshold = self._min_surface_weight if min_weight is None else float(min_weight)
        query_gen = max(0, int(rcu_generation or 0))
        agent = str(agent_id or "").strip()
        matches: list[tuple[DeadEndRecord, float]] = []

        for p in norm_paths:
            shard_idx = _shard_index(p)
            entries = self._shard_snapshots[shard_idx].get(p)
            if not entries:
                continue
            p_gen, p_abi = self._shard_meta_snapshots[shard_idx].get(p, (0, ""))
            eff_gen = max(self._global_rcu_generation, p_gen, query_gen)
            q_abi = ""
            if isinstance(abi_hashes, Mapping):
                q_abi = str(abi_hashes.get(p) or "")
            eff_abi = q_abi or p_abi
            for rec in entries.values():
                if exclude_self and agent and (rec.agent_id == agent or agent in rec.reporters):
                    continue
                if norm_symbols and rec.symbol and rec.symbol not in norm_symbols:
                    continue
                weight = rec.effective_weight(
                    now=now,
                    current_step=step,
                    current_rcu_gen=eff_gen,
                    current_abi_hash=eff_abi,
                )
                if weight > 0.0 and weight >= threshold:
                    matches.append((rec, weight))

        matches.sort(key=lambda pair: (-pair[1], -pair[0].hit_count, -pair[0].recorded_at))
        return matches, now, step

    def query(
        self,
        *,
        paths: Iterable[str],
        symbols: Iterable[str] = (),
        min_weight: float | None = None,
        rcu_generation: int = 0,
        abi_hashes: Mapping[str, str] | None = None,
        agent_id: str = "",
        exclude_self: bool = False,
    ) -> dict[str, Any]:
        """Lock-free O(1) query returning JSON-serializable active dead-ends."""
        matches, now, step = self.query_raw(
            paths=paths,
            symbols=symbols,
            min_weight=min_weight,
            rcu_generation=rcu_generation,
            abi_hashes=abi_hashes,
            agent_id=agent_id,
            exclude_self=exclude_self,
        )
        return {
            "ok": True,
            "has_deadend": bool(matches),
            "count": len(matches),
            "current_step": step,
            "rcu_generation": self._global_rcu_generation,
            "deadends": [
                rec.to_dict(now=now, current_step=step, weight=weight)
                for rec, weight in matches
            ],
        }

    def active_count(self) -> int:
        """Lock-free count of active dead-ends above ``min_surface_weight``."""
        if not self._has_writes:
            return 0
        now = float(self._clock())
        step = self._step
        total = 0
        for shard_idx, snap in enumerate(self._shard_snapshots):
            meta_snap = self._shard_meta_snapshots[shard_idx]
            for p, entries in snap.items():
                p_gen, p_abi = meta_snap.get(p, (0, ""))
                eff_gen = max(self._global_rcu_generation, p_gen)
                for rec in entries.values():
                    if (
                        rec.effective_weight(
                            now=now,
                            current_step=step,
                            current_rcu_gen=eff_gen,
                            current_abi_hash=p_abi,
                        )
                        >= self._min_surface_weight
                    ):
                        total += 1
        return total

    @staticmethod
    def format_briefing(
        deadends: Iterable[tuple[DeadEndRecord, float]],
        *,
        max_items: int = 2,
    ) -> str:
        """Format active high-weight dead-ends as a concise negative repulsion line."""
        items = list(deadends)[:max_items]
        if not items:
            return ""
        parts = []
        for rec, weight in items:
            target = f"{rec.path}:{rec.symbol}" if rec.symbol else rec.path
            parts.append(
                f"{target} ({rec.hit_count}x, w={weight:.2f}, {rec.digest_fp}): {rec.digest_summary}"
            )
        return f"[DEADEND_REPULSION] {'; '.join(parts)}"


def sync_deadends_with_rcu_store(deadend_table: DeadEndRepulsionTable, rcu_store: Any) -> int:
    """Lock-free sync between an ``RCUOverlayStore`` and ``DeadEndRepulsionTable``.

    Uses an ``os.stat`` fast path on ``latest.json`` so steady-state reads perform
    zero file opens or JSON parsing when the RCU generation has not changed.
    When the RCU overlay advances to a newer generation, automatically advances the
    dead-end table's generation and per-file SHA-256 ABI hashes so resolved failures
    are invalidated immediately.
    """
    if rcu_store is None or not hasattr(rcu_store, "pin_generation"):
        return 0
    latest_path = getattr(rcu_store, "latest_path", None)
    stamp: tuple[str, int, int, int] | None = None
    if latest_path is not None:
        try:
            st = os.stat(latest_path)
            stamp = (str(latest_path), st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return 0
        if deadend_table._rcu_sync_stamp == stamp:
            return 0
    pinned = rcu_store.pin_generation()
    if stamp is not None:
        deadend_table._rcu_sync_stamp = stamp
    if pinned is None or pinned.generation <= deadend_table.current_rcu_generation:
        return 0
    deadend_table.advance_rcu_generation(pinned.generation)
    for rel_path, entry in pinned.files.items():
        if entry.sha256:
            deadend_table.advance_file_abi(rel_path, entry.sha256)
    return pinned.generation
