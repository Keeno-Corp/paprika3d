"""Single-GPU Cloud O(1) Neural Board Oracle Server.

Hosts multiple isolated fixed-size O(1) shared-state boards (`MultipoleFP32IRBoard`,
24.91 MB/depth independent of agent count N=4..100) behind bearer-authenticated HTTP
endpoints (`/health`, `/write`, `/briefing`).

In v0/CPU deployments without PyTorch or trained weights, runs a clean deterministic
hashed-vector fallback on the exact same HTTP contract so self-hosters and CI can test
the full end-to-end cloud board pipeline locally. On a T4/L4 GPU with our trained 270M
memory-oracle checkpoint, each board performs ~35 ms O(1) reads and emits targeted
20-80 token briefings for BYOA frontier agents (Claude Code, Codex, Devin).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import secrets
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_ORIG_END_HEADERS = BaseHTTPRequestHandler.end_headers
import json
import os
from pathlib import Path
import queue
import selectors
import socket
import sqlite3
import threading
import time
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlsplit

from swarm_coordinator.decision_board import DecisionBoardSlot
from swarm_coordinator.decision_critic import DecisionHTTPError, capture_gemini_requests
from swarm_coordinator.modes.paprika_mode import (
    DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS,
    PaprikaSceneBoard,
)
from swarm_coordinator.modes.research_mode import (
    DEFAULT_BRIEFING_MAX_TOKENS,
    DEFAULT_WITNESS_CARD_MAX_TOKENS,
    ResearchBoard,
)
from swarm_coordinator.rcu_overlay import DisklessRCUOverlayStore

_RCU_GET_ROUTES = frozenset({
    "/rcu/delta",
})
_RCU_POST_ROUTES = frozenset({
    "/rcu/delta/push",
    "/rcu/delta/retract",
    "/rcu/delta/pull",
})
_TOKEN_ADMIN_POST_ROUTES = frozenset({
    "/tokens/mint",
    "/tokens/revoke",
})
_RCU_MAX_BODY_BYTES = 12 * 1024 * 1024
_SCOPED_TOKEN_PREFIX = "swb1"
_SCOPED_TOKEN_ROLES = frozenset({"hook", "admin"})


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(raw: str) -> bytes:
    if not raw or not isinstance(raw, str):
        raise ValueError("empty base64url segment")
    pad = "=" * ((4 - (len(raw) % 4)) % 4)
    return base64.urlsafe_b64decode((raw + pad).encode("ascii"))


@dataclass(frozen=True)
class ScopedTokenClaims:
    """Verified per-board bearer token claims."""

    board_id: str
    role: str
    jti: str = ""
    exp: int | None = None
    agent_id: str = ""
    token_type: str = "hmac"


def mint_scoped_board_token(
    secret: str | bytes,
    board_id: str,
    *,
    role: str = "hook",
    ttl_s: int | None = 3600,
    agent_id: str | None = None,
    now: float | None = None,
    jti: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Mint a stateless HMAC-SHA256 per-board bearer token (``swb1.<payload>.<sig>``).

    Compatible with Cloudflare Workers / Durable Objects WebCrypto HMAC-SHA256
    verification over the ASCII bytes of ``swb1.<base64url(canonical_json)>``.
    """
    key = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    if not key:
        raise ValueError("signing secret must be non-empty")
    bid = str(board_id or "").strip()
    if not bid:
        raise ValueError("board_id must be a non-empty string")
    norm_role = str(role or "").strip().lower()
    if norm_role not in _SCOPED_TOKEN_ROLES:
        raise ValueError(f"role must be one of {sorted(_SCOPED_TOKEN_ROLES)}")
    iat = int(time.time() if now is None else now)
    payload: dict[str, Any] = {
        "v": 1,
        "bid": bid,
        "role": norm_role,
        "iat": iat,
        "jti": str(jti or secrets.token_hex(8)),
    }
    if ttl_s is not None:
        ttl_int = int(ttl_s)
        if ttl_int <= 0:
            raise ValueError("ttl_s must be positive when provided")
        payload["exp"] = iat + ttl_int
    if agent_id is not None and str(agent_id).strip():
        payload["sub"] = str(agent_id).strip()
    payload_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    signing_input = f"{_SCOPED_TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    sig_b64 = _b64url_encode(hmac.new(key, signing_input, hashlib.sha256).digest())
    return f"{_SCOPED_TOKEN_PREFIX}.{payload_b64}.{sig_b64}", payload


def verify_scoped_board_token(
    secret: str | bytes,
    token: str,
    *,
    now: float | None = None,
    expected_tenant_id: str = "keeno",
) -> ScopedTokenClaims | None:
    """Verify a ``swb1`` HMAC-SHA256 per-board bearer token."""
    key = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    if not key or not isinstance(token, str):
        return None
    parts = token.strip().split(".")
    if len(parts) != 3 or parts[0] != _SCOPED_TOKEN_PREFIX:
        return None
    payload_b64, sig_b64 = parts[1], parts[2]
    if not payload_b64 or not sig_b64:
        return None
    signing_input = f"{_SCOPED_TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    expected_sig = _b64url_encode(hmac.new(key, signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(sig_b64, expected_sig):
        return None
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(payload, dict) or payload.get("v") != 1:
        return None
    tid_raw = payload.get("tid")
    if tid_raw is not None:
        if not isinstance(tid_raw, str) or tid_raw.strip() != expected_tenant_id:
            return None
    bid = str(payload.get("bid") or "").strip()
    role = str(payload.get("role") or "").strip().lower()
    if not bid or role not in _SCOPED_TOKEN_ROLES:
        return None
    exp_raw = payload.get("exp")
    exp: int | None = None
    if exp_raw is not None:
        if isinstance(exp_raw, bool) or not isinstance(exp_raw, (int, float)):
            return None
        exp = int(exp_raw)
        now_ts = time.time() if now is None else float(now)
        if now_ts > exp:
            return None
    return ScopedTokenClaims(
        board_id=bid,
        role=role,
        jti=str(payload.get("jti") or ""),
        exp=exp,
        agent_id=str(payload.get("sub") or ""),
        token_type="hmac",
    )


class BoardTokenRegistry:
    """Thread-safe registry for per-board static and HMAC-signed scoped bearer tokens."""

    def __init__(
        self,
        *,
        signing_secret: str | bytes | None = None,
        board_tokens: Mapping[str, Any] | None = None,
        revocations_file: str | os.PathLike[str] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        if signing_secret is None:
            self._signing_key: bytes | None = None
        else:
            raw_key = signing_secret.encode("utf-8") if isinstance(signing_secret, str) else bytes(signing_secret)
            if not raw_key or not raw_key.strip():
                raise ValueError("Refusing empty or whitespace-only board_token_secret.")
            self._signing_key = raw_key
        # list of (token_value, board_id, role) checked with constant-time compare
        self._static_tokens: list[tuple[str, str, str]] = []
        self._revoked_token_hashes: set[str] = set()
        self._revoked_jtis: set[str] = set()
        self._revocations_file: Path | None = Path(revocations_file) if revocations_file is not None else None
        if self._revocations_file is not None and self._revocations_file.is_file():
            raw_state = json.loads(self._revocations_file.read_text(encoding="utf-8"))
            if not isinstance(raw_state, Mapping):
                raise ValueError(f"Invalid revocation state in {self._revocations_file}: expected JSON object")
            self.import_revocations(raw_state)
        if board_tokens:
            for raw_bid, entry in board_tokens.items():
                bid = str(raw_bid or "").strip()
                if not bid:
                    raise ValueError("board_tokens keys must be non-empty board_id strings.")
                if isinstance(entry, str):
                    self.register_static(bid, entry, role="hook")
                elif isinstance(entry, Mapping):
                    if not entry:
                        raise ValueError(f"board_tokens[{bid!r}] must specify at least one role token.")
                    for role_name, tok in entry.items():
                        norm_role = str(role_name or "").strip().lower()
                        if norm_role not in _SCOPED_TOKEN_ROLES:
                            raise ValueError(f"Invalid role {role_name!r} in board_tokens[{bid!r}]")
                        if not isinstance(tok, str):
                            raise ValueError(f"Token for board_tokens[{bid!r}][{norm_role!r}] must be a string.")
                        self.register_static(bid, tok, role=norm_role)
                else:
                    raise ValueError(f"board_tokens[{bid!r}] must be a token string or role mapping.")

    @property
    def has_scoped_auth(self) -> bool:
        with self._lock:
            return self._signing_key is not None or bool(self._static_tokens)

    def register_static(self, board_id: str, token: str, *, role: str = "hook") -> None:
        bid = str(board_id or "").strip()
        tok = str(token or "").strip()
        norm_role = str(role or "").strip().lower()
        if not bid:
            raise ValueError("board_id must be non-empty")
        if not tok:
            raise ValueError(f"Refusing empty or whitespace-only scoped token for board {bid!r}.")
        if norm_role not in _SCOPED_TOKEN_ROLES:
            raise ValueError(f"role must be one of {sorted(_SCOPED_TOKEN_ROLES)}")
        with self._lock:
            for existing_tok, existing_bid, existing_role in self._static_tokens:
                if hmac.compare_digest(existing_tok, tok):
                    raise ValueError(
                        f"Duplicate scoped token across board={existing_bid!r}({existing_role}) "
                        f"and board={bid!r}({norm_role})."
                    )
            self._static_tokens.append((tok, bid, norm_role))

    def has_token_collision(self, global_token: str) -> bool:
        with self._lock:
            return any(hmac.compare_digest(tok, global_token) for tok, _, _ in self._static_tokens)

    def mint(
        self,
        board_id: str,
        *,
        role: str = "hook",
        ttl_s: int | None = 3600,
        agent_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._signing_key is None:
                self._signing_key = secrets.token_bytes(32)
            key = self._signing_key
        tok, payload = mint_scoped_board_token(
            key,
            board_id,
            role=role,
            ttl_s=ttl_s,
            agent_id=agent_id,
            now=now,
        )
        return {
            "ok": True,
            "token": tok,
            "board_id": payload["bid"],
            "role": payload["role"],
            "jti": payload["jti"],
            "iat": payload["iat"],
            "exp": payload.get("exp"),
            "agent_id": payload.get("sub", ""),
        }

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def export_revocations(self) -> dict[str, Any]:
        """Serialize revocation state (token SHA-256 hashes + JTIs) for Durable Object or disk persistence."""
        with self._lock:
            return {
                "version": 1,
                "revoked_token_hashes": sorted(self._revoked_token_hashes),
                "revoked_jtis": sorted(self._revoked_jtis),
            }

    def import_revocations(self, state: Mapping[str, Any]) -> None:
        """Load persisted revocations (from ``export_revocations()`` or Durable Object storage)."""
        hashes = state.get("revoked_token_hashes")
        jtis = state.get("revoked_jtis")
        with self._lock:
            if isinstance(hashes, list):
                self._revoked_token_hashes.update(str(h) for h in hashes if isinstance(h, str) and h)
            if isinstance(jtis, list):
                self._revoked_jtis.update(str(j) for j in jtis if isinstance(j, str) and j)

    def _persist_revocations_locked(self) -> None:
        if self._revocations_file is None:
            return
        payload = json.dumps(
            {
                "version": 1,
                "revoked_token_hashes": sorted(self._revoked_token_hashes),
                "revoked_jtis": sorted(self._revoked_jtis),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        self._revocations_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._revocations_file.with_name(f".{self._revocations_file.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self._revocations_file)

    def revoke(self, token_or_jti: str) -> bool:
        target = str(token_or_jti or "").strip()
        if not target:
            return False
        with self._lock:
            if target.startswith(f"{_SCOPED_TOKEN_PREFIX}.") and self._signing_key is not None:
                claims = verify_scoped_board_token(self._signing_key, target, now=0.0)
                if claims is not None and claims.jti:
                    self._revoked_token_hashes.add(self._token_hash(claims.jti))
            self._revoked_token_hashes.add(self._token_hash(target))
            self._persist_revocations_locked()
        return True

    def verify(self, presented: str, *, now: float | None = None) -> ScopedTokenClaims | None:
        tok = str(presented or "").strip()
        if not tok:
            return None
        tok_hash = self._token_hash(tok)
        with self._lock:
            if tok_hash in self._revoked_token_hashes:
                return None
            static_snapshot = list(self._static_tokens)
            key = self._signing_key
            revoked_hashes = set(self._revoked_token_hashes)
            revoked_jtis = set(self._revoked_jtis)
        for expected_tok, bid, role in static_snapshot:
            if hmac.compare_digest(tok, expected_tok):
                return ScopedTokenClaims(board_id=bid, role=role, token_type="static")
        if key is not None and tok.startswith(f"{_SCOPED_TOKEN_PREFIX}."):
            claims = verify_scoped_board_token(key, tok, now=now)
            if (
                claims is not None
                and claims.jti not in revoked_jtis
                and (not claims.jti or self._token_hash(claims.jti) not in revoked_hashes)
            ):
                return claims
        return None


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DECISION_ROUTES = {
    "/briefing": "briefing",
    "/decision": "briefing",
    "/feed": "feed",
    "/compile-context": "compile_context",
    "/rollback": "rollback",
    "/write": "write",
    "/lease/acquire": "acquire_lease",
    "/lease/renew": "renew_lease",
    "/lease/release": "release_lease",
    "/lease/query": "query_leases",
    "/deadend/record": "record_deadend",
    "/deadend/query": "query_deadends",
    "/deadend/invalidate": "invalidate_deadends",
}
_DECISION_READ_ROUTES = frozenset({
    "/briefing",
    "/decision",
    "/feed",
    "/compile-context",
    "/lease/acquire",
    "/lease/renew",
    "/lease/release",
    "/lease/query",
    "/deadend/record",
    "/deadend/query",
})
_NEURAL_READ_ROUTES = frozenset({"/briefing"})
_RESEARCH_GET_ROUTES = frozenset({
    "/research/claims",
    "/research/claim/citations",
    "/research/inbox",
    "/research/leases",
    "/research/ruled_out",
    "/research/questions",
    "/research/briefing",
    "/research/source/facts",
    "/research/hypotheses",
    "/research/witness",
    "/research/decisions",
    "/research/tasks",
    "/research/planner_seat",
})
_RESEARCH_POST_ROUTES = frozenset({
    "/research/claim",
    "/research/claim/cite",
    "/research/claim/refute",
    "/research/inbox",
    "/research/lease/acquire",
    "/research/lease/release",
    "/research/ruled_out",
    "/research/question",
    "/research/question/claim",
    "/research/question/answer",
    "/research/briefing",
    "/research/source/publish",
    "/research/hypotheses/register",
    "/research/hypothesis/claim",
    "/research/hypothesis/resolve",
    "/research/witness",
    "/research/decision",
    "/research/task",
    "/research/task/claim",
    "/research/task/heartbeat",
    "/research/task/drop",
    "/research/task/resolve",
    "/research/tasks/reap",
    "/research/planner_seat/checkin",
    "/research/planner_seat/complete",
})
_PAPRIKA_GET_ROUTES = frozenset({
    "/paprika/assets",
    "/paprika/entities",
    "/paprika/events",
    "/paprika/contracts",
    "/paprika/witness",
    "/paprika/conflicts",
    "/paprika/leases",
    "/paprika/deadends",
    "/paprika/briefing",
})
_PAPRIKA_POST_ROUTES = frozenset({
    "/paprika/asset",
    "/paprika/entity",
    "/paprika/event",
    "/paprika/contract",
    "/paprika/sync",
    "/paprika/witness",
    "/paprika/lease/acquire",
    "/paprika/lease/renew",
    "/paprika/lease/release",
    "/paprika/deadend",
    "/paprika/briefing",
})
_PAPRIKA_ADMIN_POST_ROUTES = frozenset({
    "/paprika/deadend/invalidate",
})
_CALL_KEYS = {
    "/decision": "decision_calls",
    "/briefing": "briefing_calls",
    "/feed": "feed_calls",
    "/compile-context": "compile_context_calls",
}
_COUNT_KEYS = (*_CALL_KEYS.values(), "decision_fired", "decision_abstained", "decision_errors",
               "decision_queued", "delivered_notification_tokens_est")


def _metadata(payload: dict[str, Any]) -> dict[str, Any]:
    metadata = payload.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    return [item for item in value if isinstance(item, str) and item] if isinstance(value, (list, tuple)) else []


class _NeuralBoardSlot:
    """Holds one swarm's O(1) board (torch `MultipoleFP32IRBoard` if available, else lightweight)."""

    def __init__(self, board_id: str, *, use_torch: bool = True) -> None:
        self.board_id = board_id
        self.lock = threading.RLock()
        self.event_count = 0
        self.recent_summaries: list[tuple[str, set[str], str]] = []
        self._torch_board: Any = None
        self._torch: Any = None
        if use_torch:
            try:
                import torch
                import multipole_fp32_board as mfb

                self._torch = torch
                self._torch_board = mfb.MultipoleFP32IRBoard(depths=1, device="cpu")
            except Exception:
                self._torch_board = None

    def _hash_vec(self, text: str, dim: int) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = []
        for i in range(dim):
            b = digest[i % len(digest)]
            vals.append(((b / 255.0) * 2.0) - 1.0)
        return vals

    def write(self, event: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.event_count += 1
            metadata = _metadata(event)
            agent = str(event.get("agent_id", "unknown"))
            kind = str(event.get("kind") or metadata.get("kind") or "event")
            paths = ",".join(_strings(event.get("paths", metadata.get("paths"))))
            symbols = _strings(event.get("focus_symbols", event.get("symbols", metadata.get("symbols") or
                               metadata.get("focus_symbols") or metadata.get("symbol"))))
            summary = str(event.get("summary", metadata.get("summary", "")))
            line = f"{agent} {kind} {paths} {summary}".strip()
            self.recent_summaries.append((agent, set(symbols), line[:140]))
            self.recent_summaries = self.recent_summaries[-16:]

            if self._torch_board is not None:
                torch = self._torch
                address = f"k:{paths}:{kind}" + (f":{','.join(sorted(set(symbols)))}" if symbols else "")
                addr = torch.tensor([self._hash_vec(address, 256)], dtype=torch.float32).unsqueeze(1)
                gate = torch.tensor([[0.5]], dtype=torch.float32)
                val = torch.tensor([self._hash_vec(f"v:{line}", 128)], dtype=torch.float32).unsqueeze(1)
                self._torch_board.accumulate(addr, gate, val)
                board_bytes = self._torch_board.board_bytes()
            else:
                board_bytes = 0
            return {
                "ok": True,
                "board_id": self.board_id,
                "events": self.event_count,
                "o1_board_bytes": board_bytes,
                "backend": "multipole-primal-fp32-ir-v1" if self._torch_board is not None else "lightweight",
            }

    def briefing(
        self, *, agent_id: str, query: str = "", focus_paths: list[str] | None = None,
        focus_symbols: list[str] | None = None, kind: str = "", query_mode: str = "",
    ) -> dict[str, Any]:
        with self.lock:
            focus = set(focus_paths or ())
            symbols = set(focus_symbols or ())
            norm_val = 0.0
            if self._torch_board is not None and self.event_count > 0:
                torch = self._torch
                solved = self._torch_board.solve(ir_steps=1)
                address = f"k:{','.join(sorted(focus))}:{query}"
                if symbols or kind or query_mode:
                    address += f":{','.join(sorted(symbols))}:{kind}:{query_mode}"
                q = torch.tensor([self._hash_vec(address, 256)], dtype=torch.float32)
                readout = solved.read(q, depth=0)
                norm_val = float(readout.norm().item())
            relevant = [
                line for agent, event_symbols, line in reversed(self.recent_summaries)
                if agent != agent_id and (not focus or any(p in line for p in focus))
                and (not symbols or bool(symbols & event_symbols) or
                     (not event_symbols and any(symbol in line for symbol in symbols)))
            ][:2]
            return {
                "board_id": self.board_id,
                "events": self.event_count,
                "readout_l2": round(norm_val, 4),
                "briefing": "; ".join(relevant)[:240],
                "fired": int(bool(relevant)),
                "backend": "multipole-primal-fp32-ir-v1" if self._torch_board is not None else "lightweight",
            }


def _telemetry_percentile(samples: list[float], pct: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    if len(ordered) == 1:
        return round(float(ordered[0]), 4)
    idx = (pct / 100.0) * (len(ordered) - 1)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return round(float(ordered[lo] + (ordered[hi] - ordered[lo]) * frac), 4)


class _TimedLock:
    """Lightweight lock wrapper recording wait times so isolated child servers expose real lock_wait_stats."""

    __slots__ = ("_lock", "wait_ms", "_acquisitions")

    def __init__(self, inner: Any, *, max_samples: int = 4096) -> None:
        self._lock = inner
        self.wait_ms: deque[float] = deque(maxlen=max_samples)
        self._acquisitions = 0

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        t0 = time.perf_counter()
        acquired = self._lock.acquire(*args, **kwargs)
        if acquired:
            self._acquisitions += 1
            self.wait_ms.append((time.perf_counter() - t0) * 1000.0)
        return acquired

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> "_TimedLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._lock.release()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._lock, name)

    def snapshot_stats(self) -> dict[str, Any]:
        acq = self._acquisitions
        samples = list(self.wait_ms)
        return {
            "acquisitions": acq,
            "p50_ms": _telemetry_percentile(samples, 50.0),
            "p95_ms": _telemetry_percentile(samples, 95.0),
            "max_ms": round(float(max(samples)), 4) if samples else 0.0,
        }


def _extract_lock_wait_stats(slot: Any) -> dict[str, Any]:
    lock = getattr(slot, "lock", None)
    if lock is None:
        return {"acquisitions": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    snap_fn = getattr(lock, "snapshot_stats", None)
    if callable(snap_fn):
        try:
            snap = snap_fn()
            if isinstance(snap, dict):
                return dict(snap)
        except Exception:
            pass
    wait_ms = getattr(lock, "wait_ms", None)
    if isinstance(wait_ms, (list, deque)):
        rec_lock = getattr(lock, "_rec_lock", None)
        if rec_lock is not None:
            with rec_lock:
                samples = list(wait_ms)
        else:
            samples = list(wait_ms)
        return {
            "acquisitions": len(samples),
            "p50_ms": _telemetry_percentile(samples, 50.0),
            "p95_ms": _telemetry_percentile(samples, 95.0),
            "max_ms": round(float(max(samples)), 4) if samples else 0.0,
        }
    return {"acquisitions": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}


class _DecisionTelemetry:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counts = dict.fromkeys(_COUNT_KEYS, 0)
        self.categories: Counter[str] = Counter()
        self._phase_samples: dict[str, deque[float]] = {
            "sync_ms": deque(maxlen=4096),
            "briefing_ms": deque(maxlen=4096),
            "affordance_ms": deque(maxlen=4096),
            "send_ms": deque(maxlen=4096),
            "total_ms": deque(maxlen=4096),
        }

    def start(self, route: str) -> int:
        with self.lock:
            self.counts[_CALL_KEYS[route]] += 1
            return self.counts[_CALL_KEYS[route]]

    def record_phases(
        self,
        *,
        sync_ms: float | None = None,
        briefing_ms: float | None = None,
        affordance_ms: float | None = None,
        send_ms: float | None = None,
        total_ms: float | None = None,
    ) -> None:
        values = (
            ("sync_ms", sync_ms),
            ("briefing_ms", briefing_ms),
            ("affordance_ms", affordance_ms),
            ("send_ms", send_ms),
            ("total_ms", total_ms),
        )
        with self.lock:
            for key, val in values:
                if val is not None:
                    self._phase_samples[key].append(float(val))

    def finish(self, route: str, result: dict[str, Any] | None, *, queued: bool) -> None:
        with self.lock:
            if route == "/decision":
                outcome = ("decision_errors" if result is None else
                           "decision_fired" if result["fired"] else "decision_abstained")
                self.counts[outcome] += 1
                self.counts["decision_queued"] += int(queued)
            if result is None:
                return
            if route == "/feed":
                text = result["text"]
                self.categories.update(item["action"] for item in result["items"])
            elif route == "/compile-context":
                text = result["suffix"]
                if text:
                    self.categories["compile_context"] += 1
            else:
                text = result["text"]
                if text:
                    category = "inbox_hint" if result["source_seq"] is None else result["action"]
                    self.categories[category] += 1
            if text:
                self.counts["delivered_notification_tokens_est"] += max(1, len(text) // 4)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {**self.counts, "alert_categories": dict(self.categories)}

    def phase_stats(self) -> dict[str, dict[str, Any]]:
        with self.lock:
            phase_copies = {k: list(v) for k, v in self._phase_samples.items()}
        phase_stats: dict[str, dict[str, Any]] = {}
        for key, samples in phase_copies.items():
            phase_stats[key] = {
                "count": len(samples),
                "p50_ms": _telemetry_percentile(samples, 50.0),
                "p95_ms": _telemetry_percentile(samples, 95.0),
                "max_ms": round(float(max(samples)), 4) if samples else 0.0,
            }
        return phase_stats


class _SocketReader:
    """Lightweight buffered socket reader avoiding socket.makefile() overhead on loopback keep-alive."""

    __slots__ = ("_sock", "_buf", "_pos")

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._buf = bytearray()
        self._pos = 0

    def _fill(self) -> bool:
        if self._pos > 0:
            if self._pos >= len(self._buf):
                self._buf.clear()
            else:
                del self._buf[: self._pos]
            self._pos = 0
        chunk = self._sock.recv(65536)
        if not chunk:
            return False
        self._buf.extend(chunk)
        return True

    def readline(self, limit: int = 65537) -> bytes:
        while True:
            idx = self._buf.find(b"\n", self._pos)
            if idx != -1:
                end = min(idx + 1, self._pos + limit)
                out = bytes(self._buf[self._pos : end])
                self._pos = end
                return out
            if len(self._buf) - self._pos >= limit:
                end = self._pos + limit
                out = bytes(self._buf[self._pos : end])
                self._pos = end
                return out
            if not self._fill():
                out = bytes(self._buf[self._pos :])
                self._pos = len(self._buf)
                return out

    def read(self, n: int) -> bytes:
        if n <= 0:
            return b""
        while len(self._buf) - self._pos < n:
            if not self._fill():
                break
        end = min(self._pos + n, len(self._buf))
        out = bytes(self._buf[self._pos : end])
        self._pos = end
        return out

    def has_buffered_data(self) -> bool:
        return self._pos < len(self._buf)

    def close(self) -> None:
        self._buf.clear()


class _NullWriter:
    __slots__ = ("_sock", "_corked", "_buf")

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._corked = False
        self._buf = bytearray()

    def cork(self) -> None:
        self._corked = True
        self._buf.clear()

    def uncork(self) -> None:
        self._corked = False
        if self._buf:
            data = bytes(self._buf)
            self._buf.clear()
            self._sock.sendall(data)

    def write(self, data: bytes) -> int:
        if self._corked:
            self._buf.extend(data)
            return len(data)
        self._sock.sendall(data)
        return len(data)

    def flush(self) -> None:
        if self._corked:
            return
        return

    def close(self) -> None:
        self._corked = False
        self._buf.clear()


class _FastHeaders:
    """Minimal case-insensitive HTTP header map avoiding email.parser overhead on loopback hot paths."""

    __slots__ = ("_map",)

    def __init__(self, rfile: Any) -> None:
        headers: dict[str, str] = {}
        for _ in range(128):
            line = rfile.readline(65537)
            if not line or line in (b"\r\n", b"\n"):
                break
            colon = line.find(b":")
            if colon > 0:
                k = line[:colon].decode("latin-1").strip().lower()
                v = line[colon + 1 :].decode("latin-1").strip()
                headers[k] = v
        self._map = headers

    def get(self, key: str, default: Any = None) -> Any:
        return self._map.get(key.lower(), default)

    def __getitem__(self, key: str) -> str:
        return self._map[key.lower()]

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key.lower() in self._map


class _CloudBoardHTTPServer(ThreadingHTTPServer):
    request_queue_size = 512
    daemon_threads = True
    min_workers = 16
    worker_pool_size = 64
    worker_scale_delay_s = 0.002
    worker_idle_timeout_s = 10.0
    max_inflight_requests = 512
    request_timeout_s = 15.0
    idle_timeout_s = 120.0
    unauth_idle_timeout_s = 5.0

    def __init__(
        self,
        *args,
        worker_pool_size: int | None = None,
        min_workers: int | None = None,
        worker_scale_delay_s: float | None = None,
        worker_idle_timeout_s: float | None = None,
        **kwargs,
    ):
        if worker_pool_size is not None:
            self.worker_pool_size = max(1, int(worker_pool_size))
        if min_workers is not None:
            self.min_workers = max(1, int(min_workers))
        if worker_scale_delay_s is not None:
            self.worker_scale_delay_s = max(0.0, float(worker_scale_delay_s))
        if worker_idle_timeout_s is not None:
            self.worker_idle_timeout_s = max(0.01, float(worker_idle_timeout_s))
        self._req_queue: queue.SimpleQueue[tuple[Any, Any, Any] | None] = queue.SimpleQueue()
        self._rereg_queue: queue.SimpleQueue[tuple[Any, Any, Any]] = queue.SimpleQueue()
        self._worker_lock = threading.Lock()
        self._worker_count = 0
        self._busy_workers = 0
        self._all_busy_since: float | None = None
        self._closed = False
        self._shutdown_flag = False
        self._serving_done = threading.Event()
        self._serving_done.set()
        self._active_sockets_lock = threading.Lock()
        self._active_sockets: set[Any] = set()
        self._inflight_sem = threading.BoundedSemaphore(self.max_inflight_requests)
        self._wake_r, self._wake_w = socket.socketpair()
        self._wake_r.setblocking(False)
        self._wake_w.setblocking(False)
        super().__init__(*args, **kwargs)
        self._ensure_workers(min(self.min_workers, self.worker_pool_size))

    def _wake_selector(self) -> None:
        try:
            self._wake_w.send(b"\x01")
        except OSError:
            pass

    def server_activate(self) -> None:
        super().server_activate()
        self.socket.setblocking(False)

    def _ensure_workers(self, count: int = 1) -> None:
        with self._worker_lock:
            if self._closed:
                return
            room = self.worker_pool_size - self._worker_count
            to_start = min(count, room)
            self._worker_count += to_start
        for _ in range(to_start):
            t = threading.Thread(
                target=self._worker_loop,
                name="cloud-board-http",
                daemon=True,
            )
            t.start()

    def _create_handler(self, request: Any, client_address: Any) -> Any:
        handler = self.RequestHandlerClass.__new__(self.RequestHandlerClass)
        handler.request = request
        handler.client_address = client_address
        handler.server = self
        handler.setup()
        return handler

    def _close_conn(self, request: Any, handler: Any | None) -> None:
        if handler is not None:
            try:
                handler.finish()
            except Exception:
                pass
        with self._active_sockets_lock:
            self._active_sockets.discard(request)
        try:
            self.shutdown_request(request)
        except OSError:
            pass
        self._inflight_sem.release()

    def _maybe_scale_workers(self, now: float) -> None:
        if self._worker_count >= self.worker_pool_size:
            return
        qsize = self._req_queue.qsize()
        all_busy_since = self._all_busy_since
        if all_busy_since is None or qsize <= 0:
            return
        if (now - all_busy_since) >= self.worker_scale_delay_s:
            with self._worker_lock:
                self._all_busy_since = None
                room = self.worker_pool_size - self._worker_count
            if room > 0:
                self._ensure_workers(min(4, room))

    def _worker_loop(self) -> None:
        while True:
            try:
                item = self._req_queue.get(timeout=self.worker_idle_timeout_s)
            except queue.Empty:
                with self._worker_lock:
                    if self._closed or self._shutdown_flag:
                        return
                    if self._worker_count > self.min_workers and self._req_queue.qsize() == 0:
                        self._worker_count -= 1
                        if (
                            self._busy_workers >= self._worker_count
                            and self._all_busy_since is None
                            and self._worker_count < self.worker_pool_size
                        ):
                            self._all_busy_since = time.monotonic()
                        return
                continue
            if item is None:
                return
            request, client_address, handler = item
            with self._worker_lock:
                self._busy_workers += 1
                became_all_busy = (
                    self._busy_workers >= self._worker_count
                    and self._all_busy_since is None
                    and self._worker_count < self.worker_pool_size
                )
                if became_all_busy:
                    self._all_busy_since = time.monotonic()
            if became_all_busy and self._req_queue.qsize() > 0:
                self._wake_selector()
            try:
                try:
                    if handler is None:
                        handler = self._create_handler(request, client_address)
                    while True:
                        handler.close_connection = True
                        handler.handle_one_request()
                        if (
                            handler.close_connection
                            or self._closed
                            or self._shutdown_flag
                            or not hasattr(handler.rfile, "has_buffered_data")
                            or not handler.rfile.has_buffered_data()
                        ):
                            break
                except Exception:
                    if not self._closed and not self._shutdown_flag:
                        self.handle_error(request, client_address)
                    self._close_conn(request, handler)
                    continue
                if not handler.close_connection and not self._closed and not self._shutdown_flag:
                    self._rereg_queue.put((request, client_address, handler))
                    self._wake_selector()
                else:
                    self._close_conn(request, handler)
            finally:
                with self._worker_lock:
                    self._busy_workers -= 1
                    if self._busy_workers < self._worker_count and self._req_queue.qsize() == 0:
                        self._all_busy_since = None

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self._shutdown_flag = False
        self._serving_done.clear()
        sel = selectors.DefaultSelector()
        idle_conns: dict[Any, tuple[Any, Any, float]] = {}
        last_sweep = time.monotonic()
        sweep_interval = min(1.0, max(0.05, self.unauth_idle_timeout_s * 0.25))
        try:
            sel.register(self.socket, selectors.EVENT_READ, data="accept")
            sel.register(self._wake_r, selectors.EVENT_READ, data="wake")
            while not self._shutdown_flag and not self._closed:
                now = time.monotonic()
                # Drain re-registrations from workers before selecting.
                while True:
                    try:
                        req, addr, hdlr = self._rereg_queue.get_nowait()
                    except queue.Empty:
                        break
                    if self._closed or self._shutdown_flag:
                        self._close_conn(req, hdlr)
                        continue
                    try:
                        sel.register(req, selectors.EVENT_READ, data=(addr, hdlr))
                        idle_conns[req] = (addr, hdlr, now)
                    except (OSError, ValueError):
                        self._close_conn(req, hdlr)
                # Sweep idle sockets periodically so abandoned connections cannot exhaust capacity.
                if idle_conns and (now - last_sweep) >= sweep_interval:
                    last_sweep = now
                    expired = [
                        (req, hdlr)
                        for req, (_addr, hdlr, ts) in idle_conns.items()
                        if (now - ts) >= (
                            self.idle_timeout_s
                            if (hdlr is not None and getattr(hdlr, "_authenticated", False))
                            else self.unauth_idle_timeout_s
                        )
                    ]
                    for req, hdlr in expired:
                        idle_conns.pop(req, None)
                        try:
                            sel.unregister(req)
                        except (KeyError, ValueError):
                            pass
                        self._close_conn(req, hdlr)
                self._maybe_scale_workers(now)
                sel_timeout = (
                    min(poll_interval, self.worker_scale_delay_s)
                    if (
                        self._worker_count < self.worker_pool_size
                        and (self._all_busy_since is not None or self._req_queue.qsize() > 0)
                    )
                    else poll_interval
                )
                try:
                    ready = sel.select(timeout=sel_timeout)
                except OSError:
                    break
                accept_now = time.monotonic()
                dispatched = False
                for key, _ in ready:
                    if key.data == "wake":
                        while True:
                            try:
                                if not self._wake_r.recv(4096):
                                    break
                            except BlockingIOError:
                                break
                            except OSError:
                                break
                    elif key.data == "accept":
                        for _ in range(128):
                            try:
                                req, addr = self.get_request()
                            except BlockingIOError:
                                break
                            except OSError:
                                break
                            req.setblocking(True)
                            if not self.verify_request(req, addr):
                                self.shutdown_request(req)
                                continue
                            if self._closed or not self._inflight_sem.acquire(blocking=False):
                                self.shutdown_request(req)
                                continue
                            try:
                                req.settimeout(self.request_timeout_s)
                                if self.address_family != getattr(socket, "AF_UNIX", -1):
                                    req.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                                with self._active_sockets_lock:
                                    self._active_sockets.add(req)
                                sel.register(req, selectors.EVENT_READ, data=(addr, None))
                                idle_conns[req] = (addr, None, accept_now)
                            except (OSError, ValueError):
                                self._close_conn(req, None)
                    else:
                        req = key.fileobj
                        addr, hdlr = key.data
                        idle_conns.pop(req, None)
                        try:
                            sel.unregister(req)
                        except (KeyError, ValueError):
                            pass
                        self._req_queue.put((req, addr, hdlr))
                        dispatched = True
                if dispatched:
                    self._maybe_scale_workers(accept_now)
        finally:
            # Close any idle keep-alive sockets left in selector or rereg queue.
            for req, (_addr, hdlr, _ts) in list(idle_conns.items()):
                try:
                    sel.unregister(req)
                except (KeyError, ValueError):
                    pass
                self._close_conn(req, hdlr)
            while True:
                try:
                    req, _addr, hdlr = self._rereg_queue.get_nowait()
                except queue.Empty:
                    break
                self._close_conn(req, hdlr)
            sel.close()
            self._serving_done.set()

    def shutdown(self) -> None:
        self._shutdown_flag = True
        pool = getattr(self, "_board_pool", None)
        if pool is not None and callable(getattr(pool, "close_background_sync", None)):
            pool.close_background_sync()
        self._wake_selector()
        self._serving_done.wait(timeout=5.0)

    def server_close(self) -> None:
        with self._worker_lock:
            self._closed = True
            self._shutdown_flag = True
            n_workers = self._worker_count
        pool = getattr(self, "_board_pool", None)
        if pool is not None and callable(getattr(pool, "close_background_sync", None)):
            pool.close_background_sync()
        self._wake_selector()
        try:
            super().server_close()
        finally:
            with self._active_sockets_lock:
                sockets = list(self._active_sockets)
            for sock in sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
            for _ in range(n_workers):
                self._req_queue.put(None)
            for s in (self._wake_r, self._wake_w):
                try:
                    s.close()
                except OSError:
                    pass
            if pool is not None and callable(getattr(pool, "close_background_sync", None)):
                pool.close_background_sync()


class _TracingCloudBoardHTTPServer(_CloudBoardHTTPServer):
    trace_drain_timeout = 15.0

    def __init__(self, *args, **kwargs):
        self._trace_condition = threading.Condition()
        self._active_traces = 0
        self._trace_waiters = 0
        self._closing = False
        self._trace_queue: queue.SimpleQueue[
            tuple[Callable[[dict[str, Any]], Any], dict[str, Any]] | threading.Event | None
        ] = queue.SimpleQueue()
        self._trace_writer_stopped = False
        self._trace_writer_thread = threading.Thread(
            target=self._drain_trace_queue,
            name="cloud-board-trace-writer",
            daemon=True,
        )
        self._trace_writer_thread.start()
        super().__init__(*args, **kwargs)

    def _drain_trace_queue(self) -> None:
        while True:
            item = self._trace_queue.get()
            if item is None:
                return
            if isinstance(item, threading.Event):
                item.set()
                continue
            trace_fn, row = item
            try:
                trace_fn(row)
            except Exception:
                pass

    def enqueue_trace(self, trace_fn: Callable[[dict[str, Any]], Any], row: dict[str, Any]) -> None:
        self._trace_queue.put((trace_fn, row))

    def flush_traces(self, timeout: float = 5.0) -> None:
        """Wait until all currently in-flight and queued async trace rows have been written."""
        with self._trace_condition:
            self._trace_waiters += 1
            try:
                self._trace_condition.wait_for(lambda: self._active_traces == 0, timeout)
            finally:
                self._trace_waiters -= 1
        if not self._trace_writer_stopped and self._trace_writer_thread.is_alive():
            fence = threading.Event()
            self._trace_queue.put(fence)
            fence.wait(timeout=timeout)

    @contextmanager
    def trace_request(self):
        with self._trace_condition:
            admitted = not self._closing
            if admitted:
                self._active_traces += 1
        try:
            yield admitted
        finally:
            if admitted:
                with self._trace_condition:
                    self._active_traces -= 1
                    if self._active_traces == 0 and (self._closing or self._trace_waiters > 0):
                        self._trace_condition.notify_all()

    def server_close(self) -> None:
        with self._trace_condition:
            self._closing = True
            super().server_close()
            if not self._trace_condition.wait_for(lambda: self._active_traces == 0, self.trace_drain_timeout):
                raise TimeoutError("Timed out draining Decision hook traces")
        if not self._trace_writer_stopped:
            self._trace_writer_stopped = True
            self._trace_queue.put(None)
            self._trace_writer_thread.join(timeout=self.trace_drain_timeout)
            if self._trace_writer_thread.is_alive():
                raise TimeoutError("Timed out flushing async Decision hook trace writer")


class CloudBoardPool:
    """Manages multiple isolated O(1) swarm boards on one host/GPU."""

    def __init__(self, *, use_torch: bool = True, decision_factory=None) -> None:
        self._lock = threading.Lock()
        self._boards: dict[str, Any] = {}
        self._boards_snapshot: dict[str, Any] = {}
        self._decision_telemetry: dict[str, _DecisionTelemetry] = {}
        self._decision_telemetry_snapshot: dict[str, _DecisionTelemetry] = {}
        self._telemetry_snapshot: dict[str, dict[str, Any]] = {}
        self._research_lock = threading.Lock()
        self._research_boards: dict[str, ResearchBoard] = {}
        self._research_boards_snapshot: dict[str, ResearchBoard] = {}
        self._paprika_lock = threading.Lock()
        self._paprika_boards: dict[str, PaprikaSceneBoard] = {}
        self._paprika_boards_snapshot: dict[str, PaprikaSceneBoard] = {}
        self._rcu_lock = threading.Lock()
        self._rcu_boards: dict[str, DisklessRCUOverlayStore] = {}
        self._rcu_boards_snapshot: dict[str, DisklessRCUOverlayStore] = {}
        self._use_torch = bool(use_torch)
        self.decision_factory = decision_factory

    def has_board(self, board_id: str) -> bool:
        return board_id in self._boards_snapshot

    def has_research_board(self, board_id: str) -> bool:
        return board_id in self._research_boards_snapshot

    def get_research_board(self, board_id: str) -> ResearchBoard:
        board = self._research_boards_snapshot.get(board_id)
        if board is not None:
            return board
        with self._research_lock:
            board = self._research_boards.get(board_id)
            if board is None:
                board = ResearchBoard(board_id)
                self._research_boards[board_id] = board
                self._research_boards_snapshot = dict(self._research_boards)
            return board

    def has_paprika_board(self, board_id: str) -> bool:
        return board_id in self._paprika_boards_snapshot

    def get_paprika_board(self, board_id: str) -> PaprikaSceneBoard:
        board = self._paprika_boards_snapshot.get(board_id)
        if board is not None:
            return board
        with self._paprika_lock:
            board = self._paprika_boards.get(board_id)
            if board is None:
                board = PaprikaSceneBoard(board_id)
                self._paprika_boards[board_id] = board
                self._paprika_boards_snapshot = dict(self._paprika_boards)
            return board

    def has_rcu_board(self, board_id: str) -> bool:
        return board_id in self._rcu_boards_snapshot

    def get_rcu_board(self, board_id: str) -> DisklessRCUOverlayStore:
        board = self._rcu_boards_snapshot.get(board_id)
        if board is not None:
            return board
        with self._rcu_lock:
            board = self._rcu_boards.get(board_id)
            if board is None:
                board = DisklessRCUOverlayStore(board_id=board_id)
                self._rcu_boards[board_id] = board
                self._rcu_boards_snapshot = dict(self._rcu_boards)
            return board

    def get(self, board_id: str) -> Any:
        slot = self._boards_snapshot.get(board_id)
        if slot is not None:
            return slot
        with self._lock:
            slot = self._boards.get(board_id)
            if slot is None:
                slot = (self.decision_factory(board_id) if self.decision_factory is not None
                        else _NeuralBoardSlot(board_id, use_torch=self._use_torch))
                raw_lock = getattr(slot, "lock", None)
                if (
                    raw_lock is not None
                    and not callable(getattr(raw_lock, "snapshot_stats", None))
                    and not hasattr(raw_lock, "wait_ms")
                ):
                    try:
                        slot.lock = _TimedLock(raw_lock)
                    except (AttributeError, TypeError):
                        pass
                if (
                    isinstance(slot, DecisionBoardSlot)
                    and slot.db_path is not None
                    and getattr(slot, "_bg_sync_enabled", True)
                    and callable(getattr(slot, "start_background_sync", None))
                ):
                    slot.start_background_sync()
                self._boards[board_id] = slot
                self._boards_snapshot = dict(self._boards)
            return slot

    def close_background_sync(self) -> None:
        """Stop all background MVCC snapshot sync threads and cancel in-flight scorer retries."""
        with self._lock:
            slots = list(self._boards.values())
        for slot in slots:
            scorer = getattr(getattr(slot, "board", None), "scorer", None)
            seen: set[int] = set()
            cur = scorer
            while cur is not None and id(cur) not in seen:
                seen.add(id(cur))
                cancel_ev = getattr(cur, "cancel_event", None)
                if cancel_ev is not None and callable(getattr(cancel_ev, "set", None)):
                    try:
                        cancel_ev.set()
                    except Exception:
                        pass
                cancel_fn = getattr(cur, "cancel", None)
                if callable(cancel_fn):
                    try:
                        cancel_fn()
                    except Exception:
                        pass
                cur = getattr(cur, "_inner", None) or getattr(cur, "scorer", None)
            stopper = getattr(slot, "stop_background_sync", None)
            if callable(stopper):
                try:
                    stopper()
                except Exception:
                    pass

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {"active_boards": len(self._boards), "boards": sorted(self._boards)}

    def _decision_counters(self, board_id: str) -> _DecisionTelemetry:
        counters = self._decision_telemetry_snapshot.get(board_id)
        if counters is not None:
            return counters
        with self._lock:
            counters = self._decision_telemetry.get(board_id)
            if counters is None:
                counters = self._decision_telemetry[board_id] = _DecisionTelemetry()
                self._decision_telemetry_snapshot = dict(self._decision_telemetry)
            return counters

    def board_telemetry(self, board_id: str) -> dict[str, Any]:
        """Snapshot HTTP delivery counters and scorer metrics (stable schema)."""
        counters = self._decision_telemetry_snapshot.get(board_id)
        slot = self._boards_snapshot.get(board_id)
        stats = counters.snapshot() if counters else {**dict.fromkeys(_COUNT_KEYS, 0), "alert_categories": {}}
        scorer = getattr(getattr(slot, "board", None), "scorer", None)
        metrics = getattr(scorer, "metrics", None)
        scorer_stats = dict(metrics()) if callable(metrics) else {}
        if hasattr(scorer, "gemini_429s"):
            scorer_stats["http_429s"] = scorer.gemini_429s
        if getattr(scorer, "last_provider", None) is not None:
            scorer_stats["last_provider"] = scorer.last_provider
        if scorer_stats:
            scorer_stats["scope"] = "scorer_instance"
        scorer_timeout_count = int(getattr(slot, "scorer_timeout_count", 0) or 0)
        scorer_soft_deferral_count = int(getattr(slot, "scorer_soft_deferral_count", 0) or 0)
        throttle = getattr(slot, "_scorer_throttle", None)
        scorer_cb_trips = int(getattr(throttle, "circuit_breaker_trips", 0) or 0)
        scorer_cb_skips = int(getattr(throttle, "circuit_breaker_skips", 0) or 0)
        lease_table = getattr(slot, "lease_table", None)
        deadend_table = getattr(slot, "deadend_table", None)
        result: dict[str, Any] = {
            **stats,
            "scorer_stats": scorer_stats,
            "scorer_timeout_count": scorer_timeout_count,
            "scorer_soft_deferral_count": scorer_soft_deferral_count,
            "scorer_circuit_breaker_trips": scorer_cb_trips,
            "scorer_circuit_breaker_skips": scorer_cb_skips,
        }
        if lease_table is not None and getattr(lease_table, "_has_writes", False):
            result["active_leases"] = lease_table.active_count()
        if deadend_table is not None and getattr(deadend_table, "_has_writes", False):
            result["active_deadends"] = deadend_table.active_count()
        research_board = self._research_boards_snapshot.get(board_id)
        if research_board is not None:
            result["research"] = research_board.telemetry()
        paprika_board = self._paprika_boards_snapshot.get(board_id)
        if paprika_board is not None:
            result["paprika"] = paprika_board.telemetry()
        rcu_board = self._rcu_boards_snapshot.get(board_id)
        if rcu_board is not None:
            result["rcu"] = {"generation": rcu_board.latest_generation}
        return result

    def board_runtime_detail(self, board_id: str) -> dict[str, Any]:
        """Extended runtime telemetry for isolated proxy inspection (lock-wait, phases, banks, scorer)."""
        counters = self._decision_telemetry_snapshot.get(board_id)
        slot = self._boards_snapshot.get(board_id)
        scorer = getattr(getattr(slot, "board", None), "scorer", None)
        metrics_fn = getattr(scorer, "metrics", None)
        scorer_metrics = None
        if callable(metrics_fn):
            try:
                scorer_metrics = dict(metrics_fn())
            except Exception:
                scorer_metrics = None
        scorer_timeout_count = int(getattr(slot, "scorer_timeout_count", 0) or 0)
        scorer_soft_deferral_count = int(getattr(slot, "scorer_soft_deferral_count", 0) or 0)
        throttle = getattr(slot, "_scorer_throttle", None)
        scorer_cb_trips = int(getattr(throttle, "circuit_breaker_trips", 0) or 0)
        scorer_cb_skips = int(getattr(throttle, "circuit_breaker_skips", 0) or 0)
        scorer_calls = int(
            (scorer_metrics or {}).get("gemini_calls", (scorer_metrics or {}).get("successful_batches", 0)) or 0
        )
        bank_counts = None
        slot_snap = getattr(slot, "_telemetry_snapshot", None)
        if isinstance(slot_snap, dict) and "bank_counts" in slot_snap:
            raw_bc = slot_snap["bank_counts"]
            bank_counts = dict(raw_bc) if isinstance(raw_bc, dict) else raw_bc
        else:
            read_snap = getattr(slot, "_read_snapshot", None)
            snap_board = getattr(read_snap, "board", None) if read_snap is not None else getattr(slot, "board", None)
            banks = getattr(snap_board, "_banks", None)
            if isinstance(banks, dict):
                bank_counts = {b: len(s) for b, s in banks.items()}
        detail = {
            "lock_wait_stats": _extract_lock_wait_stats(slot),
            "phase_stats": counters.phase_stats() if counters else {},
            "scorer_counters": {
                "calls": scorer_calls,
                "timeouts": scorer_timeout_count,
                "soft_deferrals": scorer_soft_deferral_count,
                "circuit_breaker_trips": scorer_cb_trips,
                "circuit_breaker_skips": scorer_cb_skips,
            },
            "bank_counts": bank_counts,
            "scorer_metrics": scorer_metrics,
        }
        self._telemetry_snapshot = {**self._telemetry_snapshot, board_id: detail}
        return detail

    def telemetry(self) -> dict[str, Any]:
        with self._lock:
            board_ids = sorted(
                self._boards.keys()
                | self._decision_telemetry.keys()
                | self._research_boards_snapshot.keys()
                | self._paprika_boards_snapshot.keys()
                | self._rcu_boards_snapshot.keys()
            )
        return {board_id: self.board_telemetry(board_id) for board_id in board_ids}


class _UnixCloudBoardHTTPServer(_CloudBoardHTTPServer):
    address_family = getattr(socket, "AF_UNIX", socket.AF_INET)
    allow_reuse_address = False

    def server_bind(self) -> None:
        self.socket.bind(self.server_address)
        self.server_name = "localhost"
        self.server_port = 0


class _UnixTracingCloudBoardHTTPServer(_TracingCloudBoardHTTPServer):
    address_family = getattr(socket, "AF_UNIX", socket.AF_INET)
    allow_reuse_address = False

    def server_bind(self) -> None:
        self.socket.bind(self.server_address)
        self.server_name = "localhost"
        self.server_port = 0


def create_cloud_board_server(
    pool: CloudBoardPool | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8766,
    unix_socket: str | None = None,
    token: str | None = None,
    hook_token: str | None = None,
    board_token_secret: str | bytes | None = None,
    board_tokens: Mapping[str, Any] | None = None,
    token_registry: BoardTokenRegistry | None = None,
    token_revocations_file: str | os.PathLike[str] | None = None,
    decision_trace: Callable[[dict[str, Any]], Callable[[], None] | None] | None = None,
    scorer_request_sink: Callable[[dict[str, Any], str, str, bytes], None] | None = None,
    sidecar_service: Any | None = None,
    worker_pool_size: int | None = None,
    min_workers: int | None = None,
    worker_scale_delay_s: float | None = None,
    worker_idle_timeout_s: float | None = None,
    expected_workers: int | None = None,
) -> ThreadingHTTPServer:
    """Create the server; trace sinks may return a callback to persist a failed send."""
    expected = (token.strip() or None) if token else None
    if hook_token is not None and not hook_token.strip():
        raise ValueError("Refusing empty or whitespace-only cloud board hook_token.")
    expected_hook = (hook_token.strip() or None) if hook_token else None
    if expected_hook is not None and expected is None:
        raise ValueError("Refusing cloud board hook_token without an admin bearer token.")
    if expected_hook is not None and expected is not None and hmac.compare_digest(expected_hook, expected):
        raise ValueError("Refusing cloud board hook_token identical to admin bearer token.")

    if token_registry is not None:
        registry = token_registry
        has_explicit_scoped_auth = registry.has_scoped_auth
    else:
        has_explicit_scoped_auth = board_token_secret is not None or bool(board_tokens)
        derived_secret: str | bytes | None = board_token_secret
        if derived_secret is None and expected is not None:
            derived_secret = hmac.new(
                expected.encode("utf-8"),
                b"swarm-board-token-v1",
                hashlib.sha256,
            ).digest()
        registry = BoardTokenRegistry(
            signing_secret=derived_secret,
            board_tokens=board_tokens,
            revocations_file=token_revocations_file,
        )
    if expected is not None and registry.has_token_collision(expected):
        raise ValueError("Refusing board_tokens entry identical to admin bearer token.")
    if expected_hook is not None and registry.has_token_collision(expected_hook):
        raise ValueError("Refusing board_tokens entry identical to hook bearer token.")

    auth_required = expected is not None or has_explicit_scoped_auth
    if not unix_socket and host not in LOOPBACK_HOSTS and not auth_required:
        raise ValueError("Refusing non-loopback cloud board bind without a bearer token.")

    board_pool = pool or CloudBoardPool()
    trace_lock = threading.Lock()

    record_sidecar_lat = (
        getattr(sidecar_service, "record_http_latency_ms", None)
        if sidecar_service is not None
        else None
    )

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = not bool(unix_socket)

        def setup(self) -> None:
            self.connection = self.request
            self.rfile = _SocketReader(self.connection)  # type: ignore[assignment]
            self.wfile = _NullWriter(self.connection)  # type: ignore[assignment]

        def finish(self) -> None:
            try:
                self.rfile.close()
            except Exception:
                pass

        def parse_request(self) -> bool:
            self.command = None
            self.request_version = self.default_request_version
            self.close_connection = True
            requestline = str(self.raw_requestline, "iso-8859-1").rstrip("\r\n")
            self.requestline = requestline
            words = requestline.split()
            if len(words) == 3:
                command, path, version = words
                if not version.startswith("HTTP/"):
                    return super().parse_request()
                self.request_version = version
                if version >= "HTTP/1.1":
                    self.close_connection = False
            elif len(words) == 2:
                command, path = words
                self.request_version = "HTTP/0.9"
            else:
                return super().parse_request()
            self.command, self.path = command, path
            self.headers = _FastHeaders(self.rfile)
            conntype = self.headers.get("Connection", "")
            if conntype.lower() == "close":
                self.close_connection = True
            elif conntype.lower() == "keep-alive" and self.protocol_version >= "HTTP/1.1":
                self.close_connection = False
            expect = self.headers.get("Expect", "")
            if expect.lower() == "100-continue" and self.protocol_version >= "HTTP/1.1" and self.request_version >= "HTTP/1.1":
                self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            return True

        def address_string(self) -> str:
            if unix_socket:
                return "unix"
            addr = self.client_address
            return str(addr[0]) if isinstance(addr, tuple) and addr else str(addr or "")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _auth(self, *, read_only_allowed: bool = False, allow_scoped: bool = True) -> str | None:
            self._auth_scoped_board_id: str | None = None
            if not auth_required:
                self._authenticated = True
                return "admin"
            hdr = self.headers.get("Authorization", "")
            if not hdr.startswith("Bearer "):
                self._send_json(401, {"error": "missing bearer token"}, close=True)
                return None
            presented = hdr[7:].strip()
            if not presented:
                self._send_json(401, {"error": "missing bearer token"}, close=True)
                return None
            if expected is not None and hmac.compare_digest(presented, expected):
                self._authenticated = True
                return "admin"
            if read_only_allowed and expected_hook is not None and hmac.compare_digest(presented, expected_hook):
                self._authenticated = True
                return "hook"
            claims = registry.verify(presented)
            if claims is not None:
                if not allow_scoped:
                    self._send_json(403, {"error": "global admin token required"}, close=True)
                    return None
                if claims.role == "hook" and not read_only_allowed:
                    self._send_json(403, {"error": "scoped hook token cannot access admin route"}, close=True)
                    return None
                self._authenticated = True
                self._auth_scoped_board_id = claims.board_id
                return claims.role
            self._send_json(403, {"error": "invalid bearer token"}, close=True)
            return None

        def _resolve_board_id(self, raw_board_id: Any, *, default: str = "default") -> str | None:
            header_bid = str(self.headers.get("X-Swarm-Board-Id") or "").strip()
            explicit_bid = str(raw_board_id or "").strip()
            if header_bid and explicit_bid and header_bid != explicit_bid:
                self._send_json(400, {"error": "X-Swarm-Board-Id header does not match board_id"})
                return None
            requested_bid = explicit_bid or header_bid
            scoped_bid = getattr(self, "_auth_scoped_board_id", None)
            if scoped_bid is not None:
                if requested_bid and requested_bid != scoped_bid:
                    self._send_json(403, {"error": "token is not authorized for board_id"}, close=True)
                    return None
                return scoped_bid
            return requested_bid or default

        def _send_json(
            self,
            code: int,
            payload: Any,
            *,
            trace_id: int | None = None,
            close: bool = False,
        ) -> bool:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            if close:
                self.close_connection = True
            try:
                if (
                    BaseHTTPRequestHandler.end_headers is _ORIG_END_HEADERS
                    and type(self).end_headers is _ORIG_END_HEADERS
                ):
                    if code == 200 and not close and trace_id is None:
                        head = (
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: application/json\r\n"
                            b"Content-Length: "
                            + str(len(body)).encode("ascii")
                            + b"\r\n\r\n"
                        )
                    else:
                        reason = self.responses.get(code, ("",))[0]
                        extra = ""
                        if close:
                            extra += "Connection: close\r\n"
                        if trace_id is not None:
                            extra += f"X-Swarm-Decision-Request-Id: {trace_id}\r\n"
                        head = (
                            f"HTTP/1.1 {code} {reason}\r\n"
                            f"Content-Type: application/json\r\n"
                            f"Content-Length: {len(body)}\r\n"
                            f"{extra}\r\n"
                        ).encode("ascii")
                    self.wfile.write(head + body)
                else:
                    self.send_response_only(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    if close:
                        self.send_header("Connection", "close")
                    if trace_id is not None:
                        self.send_header("X-Swarm-Decision-Request-Id", str(trace_id))
                    self.end_headers()
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True
                if hasattr(self.wfile, "close"):
                    self.wfile.close()
                return False
            return True

        def _query_param(self, params: dict[str, list[str]], key: str, default: str = "") -> str:
            vals = params.get(key)
            return vals[0] if vals else default

        def _query_int(self, params: dict[str, list[str]], key: str, default: int | None = None) -> int | None:
            raw = self._query_param(params, key, "").strip()
            if not raw:
                return default
            return int(raw)

        def _query_bool(self, params: dict[str, list[str]], key: str) -> bool:
            return self._query_param(params, key, "").strip().lower() in ("1", "true", "yes")

        def _dispatch_research_get(self, path: str, params: dict[str, list[str]], *, auth_role: str) -> None:
            board_id = self._resolve_board_id(self._query_param(params, "board_id", ""))
            if board_id is None:
                return
            if (
                auth_role == "hook"
                and getattr(self, "_auth_scoped_board_id", None) is None
                and board_id != "default"
                and not board_pool.has_board(board_id)
                and not board_pool.has_research_board(board_id)
            ):
                self._send_json(404, {"error": "unknown board_id"})
                return
            try:
                rb = board_pool.get_research_board(board_id)
                if path == "/research/claims":
                    res = rb.get_claims(
                        topic=self._query_param(params, "topic"),
                        subject=self._query_param(params, "subject"),
                        status=self._query_param(params, "status"),
                        agent_id=self._query_param(params, "agent_id"),
                        reader_agent_id=self._query_param(params, "reader_agent_id"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                        only_contradicted=self._query_bool(params, "only_contradicted"),
                    )
                elif path == "/research/claim/citations":
                    res = rb.get_claim_citations(self._query_param(params, "claim_id"))
                elif path == "/research/inbox":
                    res = rb.get_inbox(
                        agent_id=self._query_param(params, "agent_id"),
                        drain=self._query_bool(params, "drain"),
                        kind=self._query_param(params, "kind"),
                    )
                elif path == "/research/leases":
                    res = rb.get_leases(
                        agent_id=self._query_param(params, "agent_id"),
                        exclude_agent=self._query_param(params, "exclude_agent"),
                        kind=self._query_param(params, "kind"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/research/ruled_out":
                    min_w_raw = self._query_param(params, "min_weight").strip()
                    min_w = float(min_w_raw) if min_w_raw else None
                    res = rb.get_ruled_out(
                        topic=self._query_param(params, "topic"),
                        query=self._query_param(params, "query"),
                        min_weight=min_w,
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/research/questions":
                    res = rb.get_questions(
                        status=self._query_param(params, "status"),
                        topic=self._query_param(params, "topic"),
                        exclude_posted_by=self._query_param(params, "exclude_posted_by"),
                        claimed_by=self._query_param(params, "claimed_by"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/research/briefing":
                    res = rb.get_briefing(
                        agent_id=self._query_param(params, "agent_id"),
                        since_epoch=self._query_int(params, "since_epoch", None),
                        max_tokens=self._query_int(params, "max_tokens", DEFAULT_BRIEFING_MAX_TOKENS)
                        or DEFAULT_BRIEFING_MAX_TOKENS,
                        topic=self._query_param(params, "topic"),
                        peek=self._query_bool(params, "peek"),
                    )
                elif path == "/research/source/facts":
                    res = rb.get_source_facts(
                        source_key=self._query_param(params, "source_key"),
                        file_path=self._query_param(params, "file_path"),
                        source_uri=self._query_param(params, "source_uri"),
                        query_key=self._query_param(params, "query_key"),
                    )
                elif path == "/research/hypotheses":
                    res = rb.get_hypotheses(
                        status=self._query_param(params, "status"),
                        topic=self._query_param(params, "topic"),
                        claimed_by=self._query_param(params, "claimed_by"),
                    )
                elif path == "/research/witness":
                    res = rb.get_witness_cards(
                        agent_id=self._query_param(params, "agent_id"),
                        topic_key=self._query_param(params, "topic_key") or self._query_param(params, "topic"),
                        context=self._query_param(params, "context"),
                        max_tokens=self._query_int(params, "max_tokens", DEFAULT_WITNESS_CARD_MAX_TOKENS)
                        or DEFAULT_WITNESS_CARD_MAX_TOKENS,
                        max_cards=self._query_int(params, "max_cards", 4) or 4,
                        peek=self._query_bool(params, "peek"),
                    )
                elif path == "/research/decisions":
                    res = rb.get_decisions(
                        topic_key=self._query_param(params, "topic_key") or self._query_param(params, "topic"),
                        context=self._query_param(params, "context"),
                        status=self._query_param(params, "status"),
                    )
                elif path == "/research/tasks":
                    reap_raw = self._query_param(params, "reap", "true").strip().lower()
                    res = rb.get_tasks(
                        topic=self._query_param(params, "topic"),
                        status=self._query_param(params, "status"),
                        claimed_by=self._query_param(params, "claimed_by"),
                        only_unblocked=self._query_bool(params, "only_unblocked"),
                        reap=reap_raw not in ("0", "false", "no"),
                    )
                elif path == "/research/planner_seat":
                    res = rb.get_planner_seat()
                else:
                    self._send_json(404, {"error": "not found"})
                    return
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc) or "invalid research request"})
                return
            self._send_json(200, res)

        def _dispatch_research_post(self, path: str, body: dict[str, Any], *, auth_role: str) -> None:
            board_id = self._resolve_board_id(body.get("board_id"))
            if board_id is None:
                return
            if (
                auth_role == "hook"
                and getattr(self, "_auth_scoped_board_id", None) is None
                and board_id != "default"
                and not board_pool.has_board(board_id)
                and not board_pool.has_research_board(board_id)
            ):
                self._send_json(404, {"error": "unknown board_id"})
                return
            if auth_role == "hook" and path == "/research/lease/release":
                if not str(body.get("lease_token") or "").strip():
                    self._send_json(403, {"error": "lease_token is required for hook lease mutations"})
                    return
                if body.get("force"):
                    body = {**body, "force": False}
            try:
                rb = board_pool.get_research_board(board_id)
                if path == "/research/claim":
                    res = rb.post_claim(body)
                elif path == "/research/claim/cite":
                    res = rb.cite_claim(body)
                elif path == "/research/claim/refute":
                    res = rb.refute_claim(body)
                elif path == "/research/inbox":
                    res = rb.get_inbox(
                        agent_id=str(body.get("agent_id") or ""),
                        drain=bool(body.get("drain", True)),
                        kind=str(body.get("kind") or ""),
                    )
                elif path == "/research/lease/acquire":
                    res = rb.acquire_lease(body)
                elif path == "/research/lease/release":
                    res = rb.release_lease(body)
                elif path == "/research/ruled_out":
                    res = rb.record_ruled_out(body)
                elif path == "/research/question":
                    res = rb.post_question(body)
                elif path == "/research/question/claim":
                    res = rb.claim_question(body)
                elif path == "/research/question/answer":
                    res = rb.answer_question(body)
                elif path == "/research/briefing":
                    since_raw = body.get("since_epoch")
                    since_val = int(since_raw) if since_raw is not None else None
                    max_tok = int(body.get("max_tokens", DEFAULT_BRIEFING_MAX_TOKENS))
                    res = rb.get_briefing(
                        agent_id=str(body.get("agent_id") or ""),
                        since_epoch=since_val,
                        max_tokens=max_tok,
                        topic=str(body.get("topic") or ""),
                        peek=bool(body.get("peek", False)),
                    )
                elif path == "/research/source/publish":
                    if auth_role == "hook":
                        body = {**body, "force": False, "require_lease": True}
                    res = rb.publish_source_facts(body)
                elif path == "/research/hypotheses/register":
                    res = rb.register_hypotheses(body)
                elif path == "/research/hypothesis/claim":
                    res = rb.claim_hypothesis(body)
                elif path == "/research/hypothesis/resolve":
                    res = rb.resolve_hypothesis(body)
                elif path == "/research/witness":
                    res = rb.get_witness_cards(
                        agent_id=str(body.get("agent_id") or ""),
                        topic_key=str(body.get("topic_key") or body.get("topic") or ""),
                        context=str(body.get("context") or ""),
                        max_tokens=int(body.get("max_tokens", DEFAULT_WITNESS_CARD_MAX_TOKENS)),
                        max_cards=int(body.get("max_cards", 4)),
                        peek=bool(body.get("peek", False)),
                    )
                elif path == "/research/decision":
                    res = rb.submit_decision(body)
                elif path == "/research/task":
                    res = rb.post_task(body)
                elif path == "/research/task/claim":
                    res = rb.claim_task(body)
                elif path == "/research/task/heartbeat":
                    res = rb.heartbeat_task(body)
                elif path == "/research/task/drop":
                    if auth_role == "hook" and body.get("force"):
                        body = {**body, "force": False}
                    res = rb.drop_task(body)
                elif path == "/research/task/resolve":
                    if auth_role == "hook" and body.get("force"):
                        body = {**body, "force": False}
                    res = rb.resolve_task(body)
                elif path == "/research/tasks/reap":
                    res = rb.reap_expired_tasks()
                elif path == "/research/planner_seat/checkin":
                    res = rb.checkin_planner_seat(body)
                elif path == "/research/planner_seat/complete":
                    if auth_role == "hook" and body.get("force"):
                        body = {**body, "force": False}
                    res = rb.complete_planner_seat(body)
                else:
                    self._send_json(404, {"error": "not found"})
                    return
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc) or "invalid research request"})
                return
            self._send_json(200, res)

        def _dispatch_paprika_get(self, path: str, params: dict[str, list[str]], *, auth_role: str) -> None:
            board_id = self._resolve_board_id(self._query_param(params, "board_id", ""))
            if board_id is None:
                return
            if (
                auth_role == "hook"
                and getattr(self, "_auth_scoped_board_id", None) is None
                and board_id != "default"
                and not board_pool.has_board(board_id)
                and not board_pool.has_paprika_board(board_id)
            ):
                self._send_json(404, {"error": "unknown board_id"})
                return
            try:
                pb = board_pool.get_paprika_board(board_id)
                if path == "/paprika/assets":
                    res = pb.get_assets(
                        kind=self._query_param(params, "kind"),
                        owner_agent=self._query_param(params, "owner_agent"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/paprika/entities":
                    res = pb.get_entities(
                        region=self._query_param(params, "region"),
                        layer=self._query_param(params, "layer"),
                        asset_id=self._query_param(params, "asset_id"),
                        owner_agent=self._query_param(params, "owner_agent"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/paprika/events":
                    res = pb.get_events(
                        channel=self._query_param(params, "channel"),
                        dangling_only=self._query_bool(params, "dangling_only"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/paprika/contracts":
                    res = pb.get_contracts(
                        contract_key=self._query_param(params, "contract_key"),
                        symbol=self._query_param(params, "symbol"),
                        file_path=self._query_param(params, "file_path"),
                        kind=self._query_param(params, "kind"),
                        since_rcu_gen=self._query_int(params, "since_rcu_gen", 0) or 0,
                    )
                elif path == "/paprika/witness":
                    syms_raw = self._query_param(params, "symbols")
                    files_raw = self._query_param(params, "files")
                    keys_raw = self._query_param(params, "contract_keys")
                    res = pb.get_witness_cards(
                        agent_id=self._query_param(params, "agent_id"),
                        context=self._query_param(params, "context"),
                        symbols=[s.strip() for s in syms_raw.split(",") if s.strip()] if syms_raw else (),
                        files=[f.strip() for f in files_raw.split(",") if f.strip()] if files_raw else (),
                        contract_keys=[k.strip() for k in keys_raw.split(",") if k.strip()] if keys_raw else (),
                        max_tokens=self._query_int(params, "max_tokens", 250) or 250,
                        peek=self._query_bool(params, "peek"),
                        include_own=self._query_bool(params, "include_own"),
                    )
                elif path == "/paprika/conflicts":
                    res = pb.get_conflicts(
                        kind=self._query_param(params, "kind"),
                        status=self._query_param(params, "status", "open"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/paprika/leases":
                    res = pb.get_leases(
                        agent_id=self._query_param(params, "agent_id"),
                        exclude_agent=self._query_param(params, "exclude_agent"),
                        region_or_file=self._query_param(params, "region_or_file"),
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/paprika/deadends":
                    min_w_raw = self._query_param(params, "min_weight").strip()
                    min_w = float(min_w_raw) if min_w_raw else None
                    res = pb.get_deadends(
                        region_or_file=self._query_param(params, "region_or_file"),
                        entity_or_symbol=self._query_param(params, "entity_or_symbol"),
                        kind=self._query_param(params, "kind"),
                        min_weight=min_w,
                        since_epoch=self._query_int(params, "since_epoch", 0) or 0,
                    )
                elif path == "/paprika/briefing":
                    res = pb.get_briefing(
                        agent_id=self._query_param(params, "agent_id"),
                        since_epoch=self._query_int(params, "since_epoch", None),
                        max_tokens=self._query_int(params, "max_tokens", DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS)
                        or DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS,
                        region=self._query_param(params, "region"),
                        peek=self._query_bool(params, "peek"),
                    )
                else:
                    self._send_json(404, {"error": "not found"})
                    return
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc) or "invalid paprika request"})
                return
            self._send_json(200, res)

        def _dispatch_paprika_post(self, path: str, body: dict[str, Any], *, auth_role: str) -> None:
            board_id = self._resolve_board_id(body.get("board_id"))
            if board_id is None:
                return
            if (
                auth_role == "hook"
                and getattr(self, "_auth_scoped_board_id", None) is None
                and board_id != "default"
                and not board_pool.has_board(board_id)
                and not board_pool.has_paprika_board(board_id)
            ):
                self._send_json(404, {"error": "unknown board_id"})
                return
            if auth_role == "hook" and path in ("/paprika/lease/renew", "/paprika/lease/release"):
                if not str(body.get("lease_token") or "").strip():
                    self._send_json(403, {"error": "lease_token is required for hook lease mutations"})
                    return
                if body.get("force"):
                    body = {**body, "force": False}
            try:
                pb = board_pool.get_paprika_board(board_id)
                if path == "/paprika/asset":
                    res = pb.register_asset(body)
                elif path == "/paprika/entity":
                    res = pb.register_entity(body)
                elif path == "/paprika/event":
                    res = pb.register_event(body)
                elif path == "/paprika/contract":
                    res = pb.publish_contract(body)
                elif path == "/paprika/sync":
                    owned_file = str(body.get("file_path") or body.get("owned_file") or "").strip()
                    raw_src = str(body.get("content") or body.get("raw_src") or "")
                    agent_id = str(body.get("agent_id") or body.get("owner_agent") or "unknown").strip()
                    if not owned_file:
                        raise ValueError("file_path or owned_file is required for /paprika/sync")
                    res = pb.sync_cross_package_file(
                        owned_file,
                        raw_src,
                        agent_id=agent_id,
                        context=str(body.get("context") or ""),
                    )
                elif path == "/paprika/witness":
                    res = pb.get_witness_cards(
                        agent_id=str(body.get("agent_id") or ""),
                        context=str(body.get("context") or ""),
                        symbols=body.get("symbols") or (),
                        files=body.get("files") or (),
                        contract_keys=body.get("contract_keys") or (),
                        max_tokens=int(body.get("max_tokens", 250)),
                        peek=bool(body.get("peek", False)),
                        include_own=bool(body.get("include_own", False)),
                    )
                elif path == "/paprika/lease/acquire":
                    res = pb.acquire_lease(body)
                elif path == "/paprika/lease/renew":
                    res = pb.renew_lease(body)
                elif path == "/paprika/lease/release":
                    res = pb.release_lease(body)
                elif path == "/paprika/deadend":
                    res = pb.record_deadend(body)
                elif path == "/paprika/deadend/invalidate":
                    res = pb.invalidate_deadends(body)
                elif path == "/paprika/briefing":
                    since_raw = body.get("since_epoch")
                    since_val = int(since_raw) if since_raw is not None else None
                    max_tok = int(body.get("max_tokens", DEFAULT_PAPRIKA_BRIEFING_MAX_TOKENS))
                    res = pb.get_briefing(
                        agent_id=str(body.get("agent_id") or ""),
                        since_epoch=since_val,
                        max_tokens=max_tok,
                        region=str(body.get("region") or ""),
                        peek=bool(body.get("peek", False)),
                    )
                else:
                    self._send_json(404, {"error": "not found"})
                    return
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc) or "invalid paprika request"})
                return
            self._send_json(200, res)

        def do_GET(self) -> None:  # noqa: N802
            t_req0 = time.perf_counter() if callable(record_sidecar_lat) else 0.0
            parsed = urlsplit(self.path)
            path = parsed.path
            if path == "/health":
                if sidecar_service is not None and callable(getattr(sidecar_service, "health", None)):
                    payload = {**board_pool.stats(), **sidecar_service.health()}
                    payload["ok"] = True
                    self._send_json(200, payload)
                else:
                    self._send_json(200, {"ok": True, **board_pool.stats()})
                return
            try:
                self._do_get_inner(parsed, path)
            finally:
                if callable(record_sidecar_lat) and path != "/sidecar/health":
                    record_sidecar_lat((time.perf_counter() - t_req0) * 1000.0)

        def _dispatch_rcu_get(self, path: str, params: dict[str, list[str]], *, auth_role: str) -> None:
            board_id = self._resolve_board_id(self._query_param(params, "board_id", ""))
            if board_id is None:
                return
            if (
                auth_role == "hook"
                and getattr(self, "_auth_scoped_board_id", None) is None
                and board_id != "default"
                and not board_pool.has_board(board_id)
                and not board_pool.has_rcu_board(board_id)
            ):
                self._send_json(404, {"error": "unknown board_id"})
                return
            try:
                since_gen = self._query_int(params, "since_generation", 0) or 0
                since_epoch = self._query_param(params, "since_epoch", "").strip() or None
                paths_raw = self._query_param(params, "paths", "")
                paths_filter = [p.strip() for p in paths_raw.split(",") if p.strip()] if paths_raw else None
                include_content_raw = self._query_param(params, "include_content", "").strip().lower()
                include_content = include_content_raw not in ("0", "false", "no")
                rcu_board = board_pool.get_rcu_board(board_id)
                res = rcu_board.pull_delta(
                    since_generation=since_gen,
                    since_epoch=since_epoch,
                    paths=paths_filter,
                    include_content=include_content,
                )
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc) or "invalid rcu delta request"})
                return
            self._send_json(200, res)

        def _dispatch_rcu_post(self, path: str, body: dict[str, Any], *, auth_role: str) -> None:
            board_id = self._resolve_board_id(body.get("board_id"))
            if board_id is None:
                return
            if (
                auth_role == "hook"
                and getattr(self, "_auth_scoped_board_id", None) is None
                and board_id != "default"
                and not board_pool.has_board(board_id)
                and not board_pool.has_rcu_board(board_id)
            ):
                self._send_json(404, {"error": "unknown board_id"})
                return
            try:
                rcu_board = board_pool.get_rcu_board(board_id)
                if path == "/rcu/delta/push":
                    res = rcu_board.push_delta(
                        agent_id=str(body.get("agent_id") or ""),
                        files=body.get("files") if isinstance(body.get("files"), list) else [],
                        trigger=str(body.get("trigger") or "test_green"),  # type: ignore[arg-type]
                        base_sha=str(body.get("base_sha") or ""),
                    )
                elif path == "/rcu/delta/retract":
                    res = rcu_board.retract_delta(
                        agent_id=str(body.get("agent_id") or ""),
                        paths=body.get("paths") if isinstance(body.get("paths"), list) else None,
                        trigger=str(body.get("trigger") or "test_green"),  # type: ignore[arg-type]
                    )
                elif path == "/rcu/delta/pull":
                    res = rcu_board.pull_delta(
                        since_generation=int(body.get("since_generation") or 0),
                        since_epoch=str(body.get("since_epoch") or "").strip() or None,
                        paths=body.get("paths") if isinstance(body.get("paths"), list) else None,
                        include_content=bool(body.get("include_content", True)),
                    )
                else:
                    self._send_json(404, {"error": "not found"})
                    return
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc) or "invalid rcu delta request"})
                return
            self._send_json(200, res)

        def _dispatch_token_admin_post(self, path: str, body: dict[str, Any]) -> None:
            try:
                if path == "/tokens/mint":
                    ttl_raw = body.get("ttl_s", 3600)
                    ttl_s = None if ttl_raw is None else int(ttl_raw)
                    res = registry.mint(
                        str(body.get("board_id") or ""),
                        role=str(body.get("role") or "hook"),
                        ttl_s=ttl_s,
                        agent_id=str(body.get("agent_id") or "") or None,
                    )
                elif path == "/tokens/revoke":
                    target = str(body.get("token") or body.get("jti") or "").strip()
                    if not target:
                        raise ValueError("token or jti is required")
                    res = {"ok": True, "revoked": registry.revoke(target)}
                else:
                    self._send_json(404, {"error": "not found"})
                    return
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc) or "invalid token request"})
                return
            self._send_json(200, res)

        def _do_get_inner(self, parsed: Any, path: str) -> None:
            if path.startswith("/lifecycle/"):
                if sidecar_service is None or not getattr(sidecar_service, "enable_smat_lifecycle", False):
                    self._send_json(404, {"ok": False, "error": "SMAT peer lifecycle is disabled"})
                    return
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                qs = parse_qs(parsed.query)
                if getattr(self, "_auth_scoped_board_id", None) is not None:
                    scoped_bid = self._resolve_board_id(self._query_param(qs, "board_id", ""))
                    if scoped_bid is None:
                        return
                    sidecar_board = str(getattr(sidecar_service, "default_board_id", "default") or "default")
                    if scoped_bid != sidecar_board:
                        self._send_json(403, {"error": "token is not authorized for this sidecar board"}, close=True)
                        return
                    qs["board_id"] = [scoped_bid]
                code, payload = sidecar_service.handle_lifecycle_get(path, qs, auth_role=auth_role)
                self._send_json(code, payload)
                return
            if sidecar_service is not None and path.startswith("/sidecar/"):
                if path == "/sidecar/health":
                    code, payload = sidecar_service.handle_http_get(path, parse_qs(parsed.query), auth_role="admin")
                    self._send_json(code, payload)
                    return
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                qs = parse_qs(parsed.query)
                if getattr(self, "_auth_scoped_board_id", None) is not None:
                    scoped_bid = self._resolve_board_id(self._query_param(qs, "board_id", ""))
                    if scoped_bid is None:
                        return
                    if getattr(sidecar_service, "rcu_store", None) is not None:
                        sidecar_board = str(getattr(sidecar_service, "default_board_id", "default") or "default")
                        if scoped_bid != sidecar_board:
                            self._send_json(403, {"error": "token is not authorized for this sidecar board"}, close=True)
                            return
                    qs["board_id"] = [scoped_bid]
                code, payload = sidecar_service.handle_http_get(path, qs, auth_role=auth_role)
                self._send_json(code, payload)
                return
            if path == "/telemetry":
                if self._auth():
                    qs = parse_qs(parsed.query)
                    scoped_bid = getattr(self, "_auth_scoped_board_id", None)
                    if scoped_bid is not None:
                        requested_bid = self._resolve_board_id(self._query_param(qs, "board_id", ""))
                        if requested_bid is None:
                            return
                        boards_tel = {requested_bid: board_pool.board_telemetry(requested_bid)}
                    else:
                        boards_tel = board_pool.telemetry()
                    if not qs.get("detail"):
                        self._send_json(200, {"boards": boards_tel})
                        return
                    boards_detail = {bid: board_pool.board_runtime_detail(bid) for bid in boards_tel}
                    primary = (
                        boards_detail.get("default")
                        if "default" in boards_detail
                        else (next(iter(boards_detail.values()), {}) if boards_detail else {})
                    )
                    self._send_json(
                        200,
                        {
                            "boards": boards_tel,
                            "boards_detail": boards_detail,
                            "lock_wait_stats": primary.get("lock_wait_stats")
                            or {"acquisitions": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0},
                            "phase_stats": primary.get("phase_stats") or {},
                            "scorer_counters": primary.get("scorer_counters") or {},
                        },
                    )
                return
            if path in _RCU_GET_ROUTES:
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                self._dispatch_rcu_get(path, parse_qs(parsed.query), auth_role=auth_role)
                return
            if path in _RESEARCH_GET_ROUTES:
                if sidecar_service is not None and "research" not in sidecar_service.allowed_modes:
                    self._send_json(403, {"error": "mode 'research' is disabled on this sidecar"})
                    return
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                self._dispatch_research_get(path, parse_qs(parsed.query), auth_role=auth_role)
                return
            if path in _PAPRIKA_GET_ROUTES:
                if sidecar_service is not None and "paprika" not in sidecar_service.allowed_modes:
                    self._send_json(403, {"error": "mode 'paprika' is disabled on this sidecar"})
                    return
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                self._dispatch_paprika_get(path, parse_qs(parsed.query), auth_role=auth_role)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            t_req0 = time.perf_counter() if callable(record_sidecar_lat) else 0.0
            self._skip_sidecar_latency = False
            try:
                self._do_post_inner()
            finally:
                if callable(record_sidecar_lat) and not getattr(self, "_skip_sidecar_latency", False):
                    record_sidecar_lat((time.perf_counter() - t_req0) * 1000.0)

        def _do_post_inner(self) -> None:
            if self.headers.get("Origin"):
                self._send_json(403, {"error": "browser cross-origin requests refused"}, close=True)
                return
            raw_path = self.path
            if raw_path.startswith("/"):
                path = raw_path.split("?", 1)[0] if "?" in raw_path else raw_path
            else:
                path = urlsplit(raw_path).path
            if path in _TOKEN_ADMIN_POST_ROUTES:
                if not self._auth(read_only_allowed=False, allow_scoped=False):
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1_048_576:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    self._send_json(400, {"error": "invalid JSON body"}, close=True)
                    return
                self._dispatch_token_admin_post(path, body)
                return
            if path in _RCU_POST_ROUTES:
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= _RCU_MAX_BODY_BYTES:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    self._send_json(400, {"error": "invalid JSON body"}, close=True)
                    return
                self._dispatch_rcu_post(path, body, auth_role=auth_role)
                return
            if path.startswith("/lifecycle/"):
                if sidecar_service is None or not getattr(sidecar_service, "enable_smat_lifecycle", False):
                    self._send_json(404, {"ok": False, "error": "SMAT peer lifecycle is disabled"}, close=True)
                    return
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1_048_576:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    self._send_json(400, {"error": "invalid JSON body"}, close=True)
                    return
                if getattr(self, "_auth_scoped_board_id", None) is not None:
                    scoped_bid = self._resolve_board_id(body.get("board_id"))
                    if scoped_bid is None:
                        return
                    sidecar_board = str(getattr(sidecar_service, "default_board_id", "default") or "default")
                    if scoped_bid != sidecar_board:
                        self._send_json(403, {"error": "token is not authorized for this sidecar board"}, close=True)
                        return
                    body = {**body, "board_id": scoped_bid}
                if path == "/lifecycle/wait" and bool(body.get("block", False)):
                    self._skip_sidecar_latency = True
                code, payload = sidecar_service.handle_lifecycle_post(path, body, auth_role=auth_role)
                self._send_json(code, payload)
                return
            if sidecar_service is not None and (path.startswith("/sidecar/") or path in ("/mcp", "/rpc")):
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1_048_576:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    self._send_json(400, {"error": "invalid JSON body"})
                    return
                if path in ("/mcp", "/rpc"):
                    rpc_params = body.get("params") if isinstance(body.get("params"), dict) else {}
                    rpc_args = rpc_params.get("arguments") if isinstance(rpc_params.get("arguments"), dict) else {}
                    if getattr(self, "_auth_scoped_board_id", None) is not None:
                        scoped_bid = self._resolve_board_id(rpc_args.get("board_id"))
                        if scoped_bid is None:
                            return
                        tool_name = str(rpc_params.get("name") or "")
                        if tool_name.startswith("lifecycle_") or getattr(sidecar_service, "rcu_store", None) is not None:
                            sidecar_board = str(getattr(sidecar_service, "default_board_id", "default") or "default")
                            if scoped_bid != sidecar_board:
                                self._send_json(403, {"error": "token is not authorized for this sidecar board"}, close=True)
                                return
                        new_args = dict(rpc_args)
                        new_args["board_id"] = scoped_bid
                        new_params = dict(rpc_params)
                        new_params["arguments"] = new_args
                        body = {**body, "params": new_params}
                        rpc_params = new_params
                        rpc_args = new_args
                    if (
                        body.get("method") == "tools/call"
                        and rpc_params.get("name") == "lifecycle_wait"
                        and bool(rpc_args.get("block", False))
                    ):
                        self._skip_sidecar_latency = True
                    header_session_token = str(self.headers.get("X-Swarm-Session-Token") or "").strip()
                    self._send_json(
                        200,
                        sidecar_service.handle_mcp_request(
                            body,
                            auth_role=auth_role,
                            header_session_token=header_session_token,
                        ),
                    )
                    return
                if getattr(self, "_auth_scoped_board_id", None) is not None:
                    scoped_bid = self._resolve_board_id(body.get("board_id"))
                    if scoped_bid is None:
                        return
                    if getattr(sidecar_service, "rcu_store", None) is not None:
                        sidecar_board = str(getattr(sidecar_service, "default_board_id", "default") or "default")
                        if scoped_bid != sidecar_board:
                            self._send_json(403, {"error": "token is not authorized for this sidecar board"}, close=True)
                            return
                    body = {**body, "board_id": scoped_bid}
                code, payload = sidecar_service.handle_http_post(path, body, auth_role=auth_role)
                self._send_json(code, payload)
                return
            if path in _RESEARCH_POST_ROUTES:
                if sidecar_service is not None and "research" not in sidecar_service.allowed_modes:
                    self._send_json(403, {"error": "mode 'research' is disabled on this sidecar"}, close=True)
                    return
                auth_role = self._auth(read_only_allowed=True)
                if not auth_role:
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1_048_576:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    self._send_json(400, {"error": "invalid JSON body"}, close=True)
                    return
                self._dispatch_research_post(path, body, auth_role=auth_role)
                return
            if path in _PAPRIKA_POST_ROUTES or path in _PAPRIKA_ADMIN_POST_ROUTES:
                if sidecar_service is not None and "paprika" not in sidecar_service.allowed_modes:
                    self._send_json(403, {"error": "mode 'paprika' is disabled on this sidecar"}, close=True)
                    return
                auth_role = self._auth(read_only_allowed=path in _PAPRIKA_POST_ROUTES)
                if not auth_role:
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1_048_576:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    self._send_json(400, {"error": "invalid JSON body"}, close=True)
                    return
                self._dispatch_paprika_post(path, body, auth_role=auth_role)
                return
            if sidecar_service is not None and "build" not in sidecar_service.allowed_modes:
                self._send_json(403, {"error": "mode 'build' is disabled on this sidecar"}, close=True)
                return
            decision = board_pool.decision_factory is not None
            read_only_allowed = self.path in (_DECISION_READ_ROUTES if decision else _NEURAL_READ_ROUTES)
            auth_role = self._auth(read_only_allowed=read_only_allowed)
            if not auth_role:
                return
            if self.path not in (_DECISION_ROUTES if decision else ("/write", "/briefing")):
                self._send_json(404, {"error": "not found"}, close=True)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1_048_576:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, UnicodeError):
                self._send_json(400, {"error": "invalid JSON body"}, close=True)
                return
            trace = decision_trace if decision and self.path == "/decision" else None
            if trace is not None:
                with self.server.trace_request() as admitted:
                    if admitted:
                        self._dispatch_post(body, decision=True, trace=trace, auth_role=auth_role)
                    else:
                        self._send_json(503, {"error": "decision server closing"})
            else:
                self._dispatch_post(body, decision=decision, trace=None, auth_role=auth_role)

        def _dispatch_post(self, body, *, decision, trace, auth_role: str = "admin") -> None:
            board_id = self._resolve_board_id(body.get("board_id"))
            if board_id is None:
                return
            if (
                auth_role == "hook"
                and getattr(self, "_auth_scoped_board_id", None) is None
                and board_id != "default"
                and not board_pool.has_board(board_id)
            ):
                self._send_json(404, {"error": "unknown board_id"})
                return
            if auth_role == "hook" and self.path in ("/lease/renew", "/lease/release"):
                if not str(body.get("lease_token") or "").strip():
                    self._send_json(403, {"error": "lease_token is required for hook lease mutations"})
                    return
            if decision:
                t_req0 = time.perf_counter()
                ts_recv = time.time() if trace is not None else 0.0
                phase_timings: dict[str, float] = {}
                counters = board_pool._decision_counters(board_id) if self.path in _CALL_KEYS else None
                request_id = counters.start(self.path) if counters is not None else None
                slot = None
                result = None
                queued = False
                score = shortlist = None
                eligibility = {"status": "unavailable"}
                semantic_scorer_invoked = False
                commit_callbacks: list[Callable[[], None]] = []

                def on_queue() -> None:
                    nonlocal queued
                    queued = True

                def on_score(fire_score: float, candidate_seqs: tuple[int, ...]) -> None:
                    nonlocal score, shortlist
                    score, shortlist = fire_score, candidate_seqs

                def on_eligibility(reasons: dict[str, Any]) -> None:
                    nonlocal eligibility
                    eligibility = reasons

                def on_scorer_call() -> None:
                    nonlocal semantic_scorer_invoked
                    semantic_scorer_invoked = True

                fields = {**_metadata(body), **body}
                try:
                    slot = board_pool.get(board_id)
                    if self.path == "/rollback":
                        branch = fields.get("branch")
                        if not isinstance(branch, str) or not branch:
                            raise ValueError("branch must be a non-empty string")
                        result = slot.rollback(branch)
                    elif self.path == "/decision":
                        trace_kwargs: dict[str, Any] = {"on_score": on_score} if trace is not None else {}
                        if isinstance(slot, DecisionBoardSlot):
                            trace_kwargs["on_commit"] = commit_callbacks.append
                            trace_kwargs["phase_timings"] = phase_timings
                            if trace is not None:
                                trace_kwargs["on_eligibility"] = on_eligibility
                                trace_kwargs["on_scorer_call"] = on_scorer_call
                        capture = nullcontext()
                        if scorer_request_sink is not None:
                            caller = {k: fields.get(k) for k in ("agent_id", "turn", "kind", "tool_name")}
                            caller["request_id"] = request_id
                            capture = capture_gemini_requests(
                                lambda api, model, body: scorer_request_sink(caller, api, model, body),
                            )
                        with capture:
                            result = slot.briefing(fields, on_queue=on_queue, **trace_kwargs)
                    else:
                        result = getattr(slot, _DECISION_ROUTES[self.path])(fields)
                except DecisionHTTPError:
                    status, result_body = 503, {"error": "decision provider unavailable"}
                except (ValueError, TypeError):
                    status, result_body = 400, {"error": "invalid decision request"}
                except (RuntimeError, OSError, sqlite3.OperationalError):
                    status, result_body = 503, {"error": "decision board unavailable"}
                else:
                    status, result_body = 200, result
                finally:
                    if counters is not None:
                        counters.finish(self.path, result, queued=queued)
                commit_lock = (
                    slot._agent_lock(str(fields.get("agent_id") or ""))
                    if commit_callbacks and isinstance(slot, DecisionBoardSlot)
                    else nullcontext()
                )
                if trace is None:
                    t_send0 = time.perf_counter()
                    with commit_lock:
                        try:
                            sent_ok = self._send_json(status, result_body)
                        except (BrokenPipeError, ConnectionResetError):
                            self.close_connection = True
                            return
                        if not sent_ok:
                            self.close_connection = True
                            return
                        for commit in commit_callbacks:
                            commit()
                    t_done = time.perf_counter()
                    if counters is not None and self.path == "/decision":
                        counters.record_phases(
                            sync_ms=phase_timings.get("sync_ms"),
                            briefing_ms=phase_timings.get("briefing_ms"),
                            affordance_ms=phase_timings.get("affordance_ms"),
                            send_ms=(t_done - t_send0) * 1000.0,
                            total_ms=(t_done - t_req0) * 1000.0,
                        )
                    return
                send_exc: Exception | None = None
                sent_ok = False
                t_send0 = time.perf_counter()
                with commit_lock:
                    try:
                        sent_ok = self._send_json(status, result_body, trace_id=request_id)
                    except Exception as exc:
                        send_exc = exc
                    else:
                        if sent_ok:
                            for commit in commit_callbacks:
                                commit()
                t_done = time.perf_counter()
                send_ms = (t_done - t_send0) * 1000.0
                if counters is not None and self.path == "/decision":
                    counters.record_phases(
                        sync_ms=phase_timings.get("sync_ms"),
                        briefing_ms=phase_timings.get("briefing_ms"),
                        affordance_ms=phase_timings.get("affordance_ms"),
                        send_ms=send_ms,
                        total_ms=(t_done - t_req0) * 1000.0,
                    )
                signature = fields.get("signature_edit")
                action = result["action"] if result is not None else None
                v0_blocked = bool(fields.get("v0_blocked"))
                eligible = (
                    status == 200
                    and result is not None
                    and not v0_blocked
                    and fields.get("kind") != "post_tool"
                )
                row = {
                    "request_id": request_id,
                    "board_id": board_id,
                    "agent_id": fields.get("agent_id"),
                    "kind": fields.get("kind"),
                    "tool_name": fields.get("tool_name"),
                    "paths": _strings(fields.get("focus_paths", fields.get("paths"))),
                    "symbols": _strings(fields.get("focus_symbols", fields.get("symbols"))),
                    "head_sha": fields.get("head_sha"),
                    "v0_blocked": v0_blocked,
                    "eligible": eligible,
                    "semantic_scorer_invoked": semantic_scorer_invoked if isinstance(slot, DecisionBoardSlot) else None,
                    "signature_diff": ({k: signature[k] for k in ("before", "after", "defaults_changed")
                                        if k in signature} if isinstance(signature, dict) else None),
                    "semantic_score": score,
                    "shortlist": shortlist,
                    "shortlist_eligibility": eligibility,
                    "action": "ABSTAIN" if action == "ALLOW_SILENT" else action,
                    "card_text": result["text"] if result is not None else "",
                    "import_edge": result.get("import_edge") if result is not None else None,
                    "source_seq": result["source_seq"] if result is not None else None,
                    "http_status": status,
                    "response_sent": True,
                    "error": result_body["error"] if result is None else None,
                    "ts_recv": ts_recv,
                    "sync_ms": phase_timings.get("sync_ms"),
                    "briefing_ms": phase_timings.get("briefing_ms"),
                    "affordance_ms": phase_timings.get("affordance_ms"),
                    "send_ms": send_ms,
                }
                if send_exc is not None or not sent_ok:
                    row.update(response_sent=False, card_text="")
                enqueue = getattr(self.server, "enqueue_trace", None)
                if callable(enqueue):
                    enqueue(trace, row)
                else:
                    with trace_lock:
                        trace(row)
                if send_exc is not None or not sent_ok:
                    if send_exc is not None and not isinstance(send_exc, (BrokenPipeError, ConnectionResetError)):
                        raise send_exc
                    self.close_connection = True
                    return
                return
            slot = board_pool.get(board_id)
            if self.path == "/write":
                res = slot.write(body)
                if isinstance(slot, DecisionBoardSlot):
                    slot.wake_background_sync()
                self._send_json(200, res)
                return
            if self.path == "/briefing":
                metadata = _metadata(body)
                self._send_json(
                    200,
                    slot.briefing(
                        agent_id=str(body.get("agent_id", "")),
                        query=str(body.get("query", "")),
                        focus_paths=_strings(body.get("focus_paths", metadata.get("focus_paths", metadata.get("paths")))),
                        focus_symbols=_strings(body.get("focus_symbols", metadata.get("focus_symbols", metadata.get("symbols")))),
                        kind=str(body.get("kind", metadata.get("kind")) or ""),
                        query_mode=str(body.get("query_mode", metadata.get("query_mode")) or ""),
                    ),
                )
                return

    if unix_socket:
        if not hasattr(socket, "AF_UNIX"):
            raise RuntimeError("Unix domain sockets are not supported on this platform.")
        server_type = _UnixTracingCloudBoardHTTPServer if decision_trace is not None else _UnixCloudBoardHTTPServer
        bind_addr: Any = str(unix_socket)
    else:
        server_type = _TracingCloudBoardHTTPServer if decision_trace is not None else _CloudBoardHTTPServer
        bind_addr = (host, int(port))
    if worker_pool_size is not None:
        resolved_pool_size = max(1, int(worker_pool_size))
    else:
        resolved_pool_size = max(
            _CloudBoardHTTPServer.worker_pool_size,
            2 * int(expected_workers or 0),
        )
    server = server_type(
        bind_addr,
        Handler,
        worker_pool_size=resolved_pool_size,
        min_workers=min_workers,
        worker_scale_delay_s=worker_scale_delay_s,
        worker_idle_timeout_s=worker_idle_timeout_s,
    )
    server._board_pool = board_pool
    server._token_registry = registry
    return server
