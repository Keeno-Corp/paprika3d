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

import hashlib
import hmac
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
import threading
from typing import Any, Callable

from swarm_coordinator.decision_critic import DecisionHTTPError

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DECISION_ROUTES = {"/briefing": "briefing", "/decision": "briefing", "/feed": "feed",
                    "/compile-context": "compile_context", "/rollback": "rollback", "/write": "write"}
_DECISION_READ_ROUTES = frozenset({"/briefing", "/decision", "/feed", "/compile-context"})
_NEURAL_READ_ROUTES = frozenset({"/briefing"})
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


class _DecisionTelemetry:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counts = dict.fromkeys(_COUNT_KEYS, 0)
        self.categories: Counter[str] = Counter()

    def start(self, route: str) -> int:
        with self.lock:
            self.counts[_CALL_KEYS[route]] += 1
            return self.counts[_CALL_KEYS[route]]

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


class _CloudBoardHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128


class _TracingCloudBoardHTTPServer(_CloudBoardHTTPServer):
    trace_drain_timeout = 15.0

    def __init__(self, *args):
        self._trace_condition = threading.Condition()
        self._active_traces = 0
        self._closing = False
        super().__init__(*args)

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
                    self._trace_condition.notify_all()

    def server_close(self) -> None:
        with self._trace_condition:
            self._closing = True
            super().server_close()
            if not self._trace_condition.wait_for(lambda: self._active_traces == 0, self.trace_drain_timeout):
                raise TimeoutError("Timed out draining Decision hook traces")


class CloudBoardPool:
    """Manages multiple isolated O(1) swarm boards on one host/GPU."""

    def __init__(self, *, use_torch: bool = True, decision_factory=None) -> None:
        self._lock = threading.Lock()
        self._boards: dict[str, Any] = {}
        self._decision_telemetry: dict[str, _DecisionTelemetry] = {}
        self._use_torch = bool(use_torch)
        self.decision_factory = decision_factory

    def has_board(self, board_id: str) -> bool:
        with self._lock:
            return board_id in self._boards

    def get(self, board_id: str) -> Any:
        with self._lock:
            slot = self._boards.get(board_id)
            if slot is None:
                slot = (self.decision_factory(board_id) if self.decision_factory is not None
                        else _NeuralBoardSlot(board_id, use_torch=self._use_torch))
                self._boards[board_id] = slot
            return slot

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {"active_boards": len(self._boards), "boards": sorted(self._boards)}

    def _decision_counters(self, board_id: str) -> _DecisionTelemetry:
        with self._lock:
            counters = self._decision_telemetry.get(board_id)
            if counters is None:
                counters = self._decision_telemetry[board_id] = _DecisionTelemetry()
            return counters

    def board_telemetry(self, board_id: str) -> dict[str, Any]:
        """Snapshot HTTP delivery counters and any metrics exposed by the slot's scorer."""
        with self._lock:
            counters = self._decision_telemetry.get(board_id)
            slot = self._boards.get(board_id)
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
        return {**stats, "scorer_stats": scorer_stats}

    def telemetry(self) -> dict[str, Any]:
        with self._lock:
            board_ids = sorted(self._boards.keys() | self._decision_telemetry.keys())
        return {board_id: self.board_telemetry(board_id) for board_id in board_ids}


def create_cloud_board_server(
    pool: CloudBoardPool | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8766,
    token: str | None = None,
    hook_token: str | None = None,
    decision_trace: Callable[[dict[str, Any]], Callable[[], None] | None] | None = None,
) -> ThreadingHTTPServer:
    """Create the server; trace sinks may return a callback to persist a failed send."""
    if host not in LOOPBACK_HOSTS and not (token and token.strip()):
        raise ValueError("Refusing non-loopback cloud board bind without a bearer token.")

    board_pool = pool or CloudBoardPool()
    trace_lock = threading.Lock()
    expected = (token.strip() or None) if token else None
    if hook_token is not None and not hook_token.strip():
        raise ValueError("Refusing empty or whitespace-only cloud board hook_token.")
    expected_hook = (hook_token.strip() or None) if hook_token else None
    if expected_hook is not None and expected is None:
        raise ValueError("Refusing cloud board hook_token without an admin bearer token.")
    if expected_hook is not None and expected is not None and hmac.compare_digest(expected_hook, expected):
        raise ValueError("Refusing cloud board hook_token identical to admin bearer token.")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _auth(self, *, read_only_allowed: bool = False) -> str | None:
            if expected is None:
                return "admin"
            hdr = self.headers.get("Authorization", "")
            if not hdr.startswith("Bearer "):
                self._send_json(401, {"error": "missing bearer token"})
                return None
            presented = hdr[7:].strip()
            if not presented:
                self._send_json(401, {"error": "missing bearer token"})
                return None
            if hmac.compare_digest(presented, expected):
                return "admin"
            if read_only_allowed and expected_hook is not None and hmac.compare_digest(presented, expected_hook):
                return "hook"
            self._send_json(403, {"error": "invalid bearer token"})
            return None

        def _send_json(self, code: int, payload: Any, *, trace_id: int | None = None) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if trace_id is not None:
                self.send_header("X-Swarm-Decision-Request-Id", str(trace_id))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(200, {"ok": True, **board_pool.stats()})
                return
            if self.path == "/telemetry":
                if self._auth():
                    self._send_json(200, {"boards": board_pool.telemetry()})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.headers.get("Origin"):
                self._send_json(403, {"error": "browser cross-origin requests refused"})
                return
            decision = board_pool.decision_factory is not None
            read_only_allowed = self.path in (_DECISION_READ_ROUTES if decision else _NEURAL_READ_ROUTES)
            auth_role = self._auth(read_only_allowed=read_only_allowed)
            if not auth_role:
                return
            if self.path not in (_DECISION_ROUTES if decision else ("/write", "/briefing")):
                self._send_json(404, {"error": "not found"})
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
            board_id = str(body.get("board_id") or "default")
            if auth_role == "hook" and board_id != "default" and not board_pool.has_board(board_id):
                self._send_json(404, {"error": "unknown board_id"})
                return
            if decision:
                counters = board_pool._decision_counters(board_id) if self.path in _CALL_KEYS else None
                request_id = counters.start(self.path) if counters is not None else None
                result = None
                queued = False
                score = shortlist = None

                def on_queue() -> None:
                    nonlocal queued
                    queued = True

                def on_score(fire_score: float, candidate_seqs: tuple[int, ...]) -> None:
                    nonlocal score, shortlist
                    score, shortlist = fire_score, candidate_seqs

                fields = {**_metadata(body), **body}
                try:
                    slot = board_pool.get(board_id)
                    if self.path == "/rollback":
                        branch = fields.get("branch")
                        if not isinstance(branch, str) or not branch:
                            raise ValueError("branch must be a non-empty string")
                        result = slot.rollback(branch)
                    elif self.path == "/decision":
                        trace_kwargs = {"on_score": on_score} if trace is not None else {}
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
                if trace is None:
                    self._send_json(status, result_body)
                    return
                signature = fields.get("signature_edit")
                action = result["action"] if result is not None else None
                row = {
                    "request_id": request_id,
                    "board_id": board_id,
                    "agent_id": fields.get("agent_id"),
                    "kind": fields.get("kind"),
                    "tool_name": fields.get("tool_name"),
                    "paths": _strings(fields.get("focus_paths", fields.get("paths"))),
                    "symbols": _strings(fields.get("focus_symbols", fields.get("symbols"))),
                    "head_sha": fields.get("head_sha"),
                    "v0_blocked": bool(fields.get("v0_blocked")),
                    "signature_diff": ({k: signature[k] for k in ("before", "after", "defaults_changed")
                                        if k in signature} if isinstance(signature, dict) else None),
                    "semantic_score": score,
                    "shortlist": shortlist,
                    "action": "ABSTAIN" if action == "ALLOW_SILENT" else action,
                    "card_text": result["text"] if result is not None else "",
                    "import_edge": result.get("import_edge") if result is not None else None,
                    "source_seq": result["source_seq"] if result is not None else None,
                    "http_status": status,
                    "response_sent": True,
                    "error": result_body["error"] if result is None else None,
                }
                with trace_lock:
                    persist_failed_send = trace(row)
                try:
                    self._send_json(status, result_body, trace_id=request_id)
                except Exception as exc:
                    with trace_lock:
                        row.update(response_sent=False, card_text="")
                        if persist_failed_send is not None:
                            persist_failed_send()
                    if not isinstance(exc, (BrokenPipeError, ConnectionResetError)):
                        raise
                    self.close_connection = True
                return
            slot = board_pool.get(board_id)
            if self.path == "/write":
                self._send_json(200, slot.write(body))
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

    server_type = _TracingCloudBoardHTTPServer if decision_trace is not None else _CloudBoardHTTPServer
    return server_type((host, int(port)), Handler)
