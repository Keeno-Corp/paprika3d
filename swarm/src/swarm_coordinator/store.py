"""MIGRO-style SQLite WAL exact-record store for multi-process v0 BYOA swarms.

Guarantees:
- Concurrent multi-process safety across `mcp-stdio`, HTTP `serve`, and CLI `hook`
  processes sharing one `.git/swarm-coordinator/board.db` file (WAL + `BEGIN IMMEDIATE`).
- Exact immutable event log + provenance-preserving competing claims (`Surfacing
  Disagreement`, arXiv:2611.22461: never silently collapse conflicting claims).
- Automatic TTL lease expiry so crashed/silent agents never leave permanent stale locks
  (`CLASHarness`, arXiv:2610.19128).
- O(1) per-agent causal queries: `path_readers`, `sym_dependents`, `test_taints`, and
  bounded recent-focus ECN counters.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator
from weakref import WeakValueDictionary

_writer_gates: WeakValueDictionary[Path, threading.RLock] = WeakValueDictionary()
_writer_gates_lock = threading.Lock()


def _reset_writer_gates() -> None:
    global _writer_gates, _writer_gates_lock
    _writer_gates = WeakValueDictionary()
    _writer_gates_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_writer_gates)


def _writer_gate(path: Path) -> threading.RLock:
    key = path.resolve()
    with _writer_gates_lock:
        gate = _writer_gates.get(key)
        if gate is None:
            gate = _writer_gates[key] = threading.RLock()
        return gate

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    role TEXT NOT NULL DEFAULT 'worker',
    joined_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    base_epoch INTEGER NOT NULL DEFAULT 0,
    worktree TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    head_sha TEXT NOT NULL DEFAULT '',
    last_test_status TEXT,
    last_test_at REAL
);

CREATE TABLE IF NOT EXISTS active_edits (
    agent_id TEXT NOT NULL,
    path TEXT NOT NULL,
    seq INTEGER NOT NULL,
    symbol TEXT NOT NULL DEFAULT '',
    start_line INTEGER NOT NULL DEFAULT 0,
    end_line INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    file_hash TEXT NOT NULL DEFAULT '',
    api_hash TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (agent_id, path, symbol)
);
CREATE INDEX IF NOT EXISTS idx_active_edits_path ON active_edits(path);

CREATE TABLE IF NOT EXISTS file_state (
    path TEXT PRIMARY KEY,
    version_epoch INTEGER NOT NULL DEFAULT 0,
    api_hash TEXT NOT NULL DEFAULT '',
    body_hash TEXT NOT NULL DEFAULT '',
    last_author TEXT NOT NULL DEFAULT '',
    symbols_json TEXT NOT NULL DEFAULT '[]',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS read_surface (
    agent_id TEXT NOT NULL,
    path TEXT NOT NULL,
    api_hash TEXT NOT NULL DEFAULT '',
    body_hash TEXT NOT NULL DEFAULT '',
    references_json TEXT NOT NULL DEFAULT '[]',
    seen_at REAL NOT NULL,
    PRIMARY KEY (agent_id, path)
);
CREATE INDEX IF NOT EXISTS idx_read_surface_path ON read_surface(path);

CREATE TABLE IF NOT EXISTS sym_defs (
    symbol TEXT NOT NULL,
    path TEXT NOT NULL,
    sig_hash TEXT NOT NULL,
    contract_hash TEXT NOT NULL DEFAULT '',
    contract_summary TEXT NOT NULL DEFAULT '',
    baseline_sig_hash TEXT NOT NULL DEFAULT '',
    baseline_contract_hash TEXT NOT NULL DEFAULT '',
    signature TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    epoch INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, path)
);
CREATE INDEX IF NOT EXISTS idx_sym_defs_symbol ON sym_defs(symbol);

CREATE TABLE IF NOT EXISTS sym_refs (
    agent_id TEXT NOT NULL,
    path TEXT NOT NULL,
    symbol TEXT NOT NULL,
    seen_sig_hash TEXT NOT NULL DEFAULT '',
    seen_contract_hash TEXT NOT NULL DEFAULT '',
    seen_def_path TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (agent_id, path, symbol)
);
CREATE INDEX IF NOT EXISTS idx_sym_refs_symbol ON sym_refs(symbol);

CREATE TABLE IF NOT EXISTS seen_peer_hashes (
    agent_id TEXT NOT NULL,
    path TEXT NOT NULL,
    peer_hash TEXT NOT NULL,
    seen_at REAL NOT NULL,
    PRIMARY KEY (agent_id, path, peer_hash)
);

CREATE TABLE IF NOT EXISTS claims (
    claim_id INTEGER PRIMARY KEY AUTOINCREMENT,
    seq INTEGER NOT NULL,
    timestamp REAL NOT NULL,
    epoch INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    claim_text TEXT NOT NULL,
    paths_json TEXT NOT NULL DEFAULT '[]',
    evidence TEXT NOT NULL DEFAULT '',
    authority TEXT NOT NULL DEFAULT 'peer',
    predicate_key TEXT NOT NULL DEFAULT '',
    derived_from_json TEXT NOT NULL DEFAULT '[]',
    retracted_by TEXT NOT NULL DEFAULT '',
    retract_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_claims_topic ON claims(topic);

CREATE TABLE IF NOT EXISTS claim_reads (
    agent_id TEXT NOT NULL,
    claim_id INTEGER NOT NULL REFERENCES claims(claim_id),
    read_seq INTEGER NOT NULL REFERENCES events(seq),
    PRIMARY KEY (agent_id, claim_id)
);
CREATE INDEX IF NOT EXISTS idx_claim_reads_recent ON claim_reads(agent_id, read_seq DESC);

CREATE TABLE IF NOT EXISTS test_taints (
    test_name TEXT NOT NULL,
    path TEXT NOT NULL,
    symbol TEXT NOT NULL DEFAULT '',
    agent_id TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (test_name, path, symbol)
);
CREATE INDEX IF NOT EXISTS idx_test_taints_path ON test_taints(path);

CREATE TABLE IF NOT EXISTS focus_ring (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    target TEXT NOT NULL,
    kind TEXT NOT NULL,
    touched_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_focus_ring_target ON focus_ring(target);
CREATE INDEX IF NOT EXISTS idx_focus_ring_agent ON focus_ring(agent_id, id);

CREATE TABLE IF NOT EXISTS branch_commits (
    branch TEXT NOT NULL,
    path TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    head_sha TEXT NOT NULL DEFAULT '',
    committed_at REAL NOT NULL,
    commit_seq INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (branch, path)
);
CREATE INDEX IF NOT EXISTS idx_branch_commits_path ON branch_commits(path);

CREATE TABLE IF NOT EXISTS delivered_alerts (
    agent_id TEXT NOT NULL,
    alert_key TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    updated_at REAL NOT NULL,
    PRIMARY KEY (agent_id, alert_key)
);

CREATE TABLE IF NOT EXISTS recent_merges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    epoch INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    paths_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS merge_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    paths_json TEXT NOT NULL DEFAULT '[]',
    lane TEXT NOT NULL DEFAULT 'root',
    status TEXT NOT NULL DEFAULT 'queued',
    result_sha TEXT NOT NULL DEFAULT '',
    strategy TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    enqueued_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_merge_queue_branch_sha ON merge_queue(branch, commit_sha);
CREATE INDEX IF NOT EXISTS idx_merge_queue_status ON merge_queue(status, id);

CREATE TABLE IF NOT EXISTS tombstones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    queue_id INTEGER NOT NULL,
    result_sha TEXT NOT NULL,
    revert_sha TEXT NOT NULL DEFAULT '',
    patch_id TEXT NOT NULL DEFAULT '',
    invariant_cmd TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tombstones_patch ON tombstones(patch_id);

CREATE TABLE IF NOT EXISTS operator_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    pattern TEXT NOT NULL,
    symbol TEXT NOT NULL DEFAULT '',
    pinned_sig_hash TEXT NOT NULL DEFAULT '',
    pinned_contract_hash TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    deny_count INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_operator_rules_kind ON operator_rules(kind);

CREATE TABLE IF NOT EXISTS agent_guardrails (
    agent_id TEXT PRIMARY KEY,
    spent_usd REAL NOT NULL DEFAULT 0.0,
    turns INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_failure_sig TEXT NOT NULL DEFAULT '',
    paused INTEGER NOT NULL DEFAULT 0,
    pause_reason TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    epoch INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    paths_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'ok',
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS structural_repair_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wave_base TEXT NOT NULL,
    caller TEXT NOT NULL,
    provider TEXT NOT NULL,
    symbol TEXT NOT NULL,
    detail TEXT NOT NULL,
    caller_agent_id TEXT NOT NULL DEFAULT '',
    trigger_seq INTEGER NOT NULL DEFAULT 0,
    result_sha TEXT NOT NULL DEFAULT '',
    epoch INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    created_at REAL NOT NULL DEFAULT 0.0,
    delivered_at REAL NOT NULL DEFAULT 0.0,
    delivered_to TEXT NOT NULL DEFAULT '',
    resolved_at REAL NOT NULL DEFAULT 0.0,
    resolved_sha TEXT NOT NULL DEFAULT '',
    UNIQUE(wave_base, caller, provider, symbol)
);
"""


class SQLiteBoardStore:
    """Durable, multi-process-safe SQLite WAL backend (also supports `:memory:`)."""

    def __init__(self, db_path: Path | str | None = None, *, ttl_seconds: float = 300.0) -> None:
        self.is_memory = db_path is None or str(db_path) == ":memory:"
        self.db_path = None if self.is_memory else Path(db_path)
        self.ttl_seconds = float(ttl_seconds)
        self._lock = threading.RLock()
        self._tx_local = threading.local()
        self._writer_gate = None if self.db_path is None else _writer_gate(self.db_path)
        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                str(self.db_path),
                timeout=15.0,
                isolation_level=None,
                check_same_thread=False,
            )
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._retry_locked(lambda: self._conn.execute("PRAGMA journal_mode=WAL"))
            self._retry_locked(lambda: self._conn.execute("PRAGMA synchronous=NORMAL"))
        else:
            self._conn = sqlite3.connect(
                ":memory:",
                isolation_level=None,
                check_same_thread=False,
            )
        self._conn.row_factory = sqlite3.Row
        self._retry_locked(lambda: self._conn.executescript(SCHEMA_SQL))
        with self.tx():
            bc_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(branch_commits)").fetchall()}
            if "commit_seq" not in bc_cols:
                self._conn.execute("ALTER TABLE branch_commits ADD COLUMN commit_seq INTEGER NOT NULL DEFAULT 0")
            claim_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(claims)").fetchall()}
            if "authority" not in claim_cols:
                self._conn.execute("ALTER TABLE claims ADD COLUMN authority TEXT NOT NULL DEFAULT 'peer'")
            if "predicate_key" not in claim_cols:
                self._conn.execute("ALTER TABLE claims ADD COLUMN predicate_key TEXT NOT NULL DEFAULT ''")
            if "derived_from_json" not in claim_cols:
                self._conn.execute("ALTER TABLE claims ADD COLUMN derived_from_json TEXT NOT NULL DEFAULT '[]'")
            mq_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(merge_queue)").fetchall()}
            if "lane" not in mq_cols:
                self._conn.execute("ALTER TABLE merge_queue ADD COLUMN lane TEXT NOT NULL DEFAULT 'root'")
            for k, v in (
                ("epoch", "0"),
                ("accepted_publishes", "0"),
                ("blocked_publishes", "0"),
                ("branch_commit_seq", "0"),
                ("integration_branch", ""),
                ("integration_head", ""),
                ("max_agent_usd", "0"),
                ("max_swarm_usd", "0"),
                ("max_turns_per_agent", "0"),
                ("max_consecutive_failures", "3"),
                ("swarm_paused", "0"),
                ("swarm_pause_reason", ""),
                ("train_hold_sync", "0"),
                ("train_hold_reason", ""),
                ("train_triggers_json", "{}"),
                ("train_reject_streak", "0"),
                ("lane_prefixes_json", "[]"),
                ("lane_heads_json", "{}"),
                ("structural_recheck_hwm_seq", "0"),
                ("structural_recheck_base_sha", ""),
            ):
                self._conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (k, v))

    @staticmethod
    def _retry_locked(fn: Any, attempts: int = 12) -> Any:
        for i in range(attempts):
            try:
                return fn()
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if i == attempts - 1:
                    raise
                time.sleep(0.015 * (i + 1))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def tx(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Open a transaction; use deferred mode only for read-only snapshots."""
        nested = getattr(self._tx_local, "active", False)
        # Let only one local connection contend for SQLite's writer lock at a time.
        gate = self._writer_gate if immediate and not nested else None
        with gate if gate is not None else nullcontext(), self._lock:
            in_tx = self._conn.in_transaction
            if not in_tx:
                begin = "BEGIN IMMEDIATE" if immediate else "BEGIN"
                self._retry_locked(lambda: self._conn.execute(begin))
            self._tx_local.active = True
            try:
                yield self._conn
                if not in_tx and self._conn.in_transaction:
                    self._conn.execute("COMMIT")
            except Exception:
                if not in_tx and self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            finally:
                self._tx_local.active = nested

    def get_int(self, conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return int(row["value"]) if row else 0

    def set_int(self, conn: sqlite3.Connection, key: str, value: int) -> None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(int(value))),
        )

    def get_str(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else ""

    def set_str(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def prune_expired(self, conn: sqlite3.Connection, now: float) -> list[str]:
        """Auto-expire stale active edits and focus entries from dead/silent agents (CLASHarness)."""
        if self.ttl_seconds <= 0:
            return []
        cutoff = now - self.ttl_seconds
        stale_rows = conn.execute("SELECT agent_id FROM agents WHERE last_seen < ?", (cutoff,)).fetchall()
        stale_ids = [r["agent_id"] for r in stale_rows]
        if stale_ids:
            placeholders = ",".join("?" for _ in stale_ids)
            conn.execute(f"DELETE FROM active_edits WHERE agent_id IN ({placeholders})", stale_ids)
            conn.execute(f"DELETE FROM focus_ring WHERE agent_id IN ({placeholders})", stale_ids)
        conn.execute("DELETE FROM active_edits WHERE updated_at < ?", (cutoff,))
        conn.execute("DELETE FROM focus_ring WHERE touched_at < ?", (cutoff,))
        return stale_ids

    def append_event(
        self,
        conn: sqlite3.Connection,
        *,
        timestamp: float,
        epoch: int,
        agent_id: str,
        kind: str,
        paths: tuple[str, ...] = (),
        summary: str = "",
        outcome: str = "ok",
        metadata: dict[str, Any] | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO events(timestamp, epoch, agent_id, kind, paths_json, summary, outcome, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                timestamp,
                epoch,
                agent_id,
                kind,
                json.dumps(list(paths)),
                summary[:240],
                outcome,
                json.dumps(metadata or {}, sort_keys=True),
            ),
        )
        return int(cur.lastrowid)

    def push_focus(
        self,
        conn: sqlite3.Connection,
        agent_id: str,
        targets: list[str],
        *,
        kind: str,
        now: float,
        max_per_agent: int = 8,
    ) -> None:
        for t in targets:
            if not t:
                continue
            conn.execute(
                "DELETE FROM focus_ring WHERE agent_id = ? AND target = ?",
                (agent_id, t),
            )
            conn.execute(
                "INSERT INTO focus_ring(agent_id, target, kind, touched_at) VALUES (?, ?, ?, ?)",
                (agent_id, t, kind, now),
            )
        conn.execute(
            """
            DELETE FROM focus_ring
            WHERE agent_id = ? AND id NOT IN (
                SELECT id FROM focus_ring WHERE agent_id = ? ORDER BY id DESC LIMIT ?
            )
            """,
            (agent_id, agent_id, int(max_per_agent)),
        )
