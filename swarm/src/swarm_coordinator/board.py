"""Pluggable O(1) shared-state board backends for BYOA coding swarms.

v0 (`DeterministicBoard` backed by `SQLiteBoardStore`):
- Zero-GPU, stdlib-only, multi-process-safe (WAL SQLite) across `mcp-stdio`, HTTP, and hooks.
- Split `(api_hash, body_hash)` SSI read-to-definition skew detection across disjoint files.
- Pure read-only preflight + symbol/line-span cache lines + sequence-ordered seen-hash gate.
- Provenance-preserving competing claims (`Surfacing Disagreement`, arXiv:2611.22461) +
  exact immutable event log (`MIGRO`, arXiv:2611.15315) + rollback/retract (`2612.07908`).
- Automatic TTL expiry + explicit/hook release (`CLASHarness`, arXiv:2610.19128).
- O(1) Silence-on-Clean causal error frontier + Packet ECN read/test stampede hints.

v1 bridge (`ShadowNeuralBoard`): wraps `DeterministicBoard`, logs clean multi-agent JSONL
traces for T4 training, and optionally streams events to a hosted 1-GPU `O(1)` neural
memory-oracle server (`cloud_board_server.py`) for 20-80 token briefings.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import fnmatch
import json
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib import request as urlrequest

from swarm_coordinator.store import SQLiteBoardStore
from swarm_coordinator.symbols import (
    FileSurface,
    diff_changed_symbols,
    extract_file_surface,
    parse_test_failures,
    short_hash,
    spans_overlap,
)


def content_hash(text: str | None) -> str:
    return short_hash(text)


_CLAIM_SYMBOL_RE = re.compile(
    r"`([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?:\([^\n`]*\))?`"
    r"|\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\("
    r"|\b([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*)\b"
)


def _path_matches_pattern(path: str, pattern: str) -> bool:
    """Match a normalized repo-relative POSIX path against an operator glob or prefix."""
    norm_p = path.strip().lstrip("./")
    pat = pattern.strip().lstrip("./")
    if not norm_p or not pat:
        return False
    if norm_p == pat:
        return True
    if pat.endswith("/") and norm_p.startswith(pat):
        return True
    if fnmatch.fnmatch(norm_p, pat):
        return True
    # Support `dir/**` matching both `dir/a.py` and `dir/sub/a.py`
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        if norm_p == prefix or norm_p.startswith(prefix + "/"):
            return True
    return False


@dataclass
class AgentSnapshot:
    agent_id: str
    role: str = "worker"
    joined_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    base_epoch: int = 0
    worktree: str = ""
    branch: str = ""
    head_sha: str = ""
    active_paths: dict[str, str] = field(default_factory=dict)  # path -> symbol/note
    last_test_status: str | None = None
    last_test_at: float | None = None


@dataclass(frozen=True)
class BoardEvent:
    seq: int
    timestamp: float
    epoch: int
    agent_id: str
    kind: str  # join | read | edit | test | publish_ok | publish_blocked | claim | retract | release | git_sync
    paths: tuple[str, ...] = ()
    summary: str = ""
    outcome: str = "ok"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConflictAssessment:
    risk: str  # LOW | MEDIUM | HIGH
    stale_base: bool
    current_epoch: int
    base_epoch: int
    overlapping_agents: dict[str, list[str]]  # path -> [agent_id, ...]
    changed_since_base: list[str]
    advice: str
    rw_skew: list[dict[str, Any]] = field(default_factory=list)
    test_taints: list[dict[str, Any]] = field(default_factory=list)
    disagreements: list[dict[str, Any]] = field(default_factory=list)
    ecn: dict[str, Any] = field(default_factory=dict)
    disjoint_same_file_peers: dict[str, list[str]] = field(default_factory=dict)
    committed_branch_peers: list[dict[str, str]] = field(default_factory=list)


class DeterministicBoard:
    """Multi-process-safe, zero-GPU v0 coordination board with O(1) causal alerts."""

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        ttl_seconds: float = 300.0,
        max_recent_merges: int = 8,
    ) -> None:
        self.store = SQLiteBoardStore(db_path=db_path, ttl_seconds=ttl_seconds)
        self._max_recent_merges = int(max_recent_merges)

    def close(self) -> None:
        self.store.close()

    @property
    def epoch(self) -> int:
        with self.store.tx() as conn:
            return self.store.get_int(conn, "epoch")

    @property
    def accepted_publishes(self) -> int:
        with self.store.tx() as conn:
            return self.store.get_int(conn, "accepted_publishes")

    @property
    def blocked_publishes(self) -> int:
        with self.store.tx() as conn:
            return self.store.get_int(conn, "blocked_publishes")

    def _ensure_agent(
        self,
        conn: Any,
        agent_id: str,
        now: float,
        *,
        role: str | None = None,
        base_epoch: int | None = None,
        worktree: str | None = None,
        branch: str | None = None,
        head_sha: str | None = None,
    ) -> int:
        cur_epoch = self.store.get_int(conn, "epoch")
        row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
        if row is None:
            ep = cur_epoch if base_epoch is None else int(base_epoch)
            conn.execute(
                """
                INSERT INTO agents(agent_id, role, joined_at, last_seen, base_epoch, worktree, branch, head_sha)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    agent_id,
                    role or "worker",
                    now,
                    now,
                    ep,
                    worktree or "",
                    branch or "",
                    head_sha or "",
                ),
            )
            return ep
        ep = int(row["base_epoch"]) if base_epoch is None else int(base_epoch)
        conn.execute(
            """
            UPDATE agents
            SET last_seen = ?,
                role = COALESCE(?, role),
                base_epoch = ?,
                worktree = CASE WHEN ? IS NOT NULL AND ? != '' THEN ? ELSE worktree END,
                branch = CASE WHEN ? IS NOT NULL AND ? != '' THEN ? ELSE branch END,
                head_sha = CASE WHEN ? IS NOT NULL AND ? != '' THEN ? ELSE head_sha END
            WHERE agent_id = ?
            """,
            (
                now,
                role,
                ep,
                worktree, worktree, worktree,
                branch, branch, branch,
                head_sha, head_sha, head_sha,
                agent_id,
            ),
        )
        return ep

    def _load_agent_snapshot(self, conn: Any, agent_id: str) -> AgentSnapshot:
        row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
        edits = conn.execute(
            "SELECT path, symbol, summary FROM active_edits WHERE agent_id = ?",
            (agent_id,),
        ).fetchall()
        active_paths: dict[str, str] = {}
        for er in edits:
            label = er["symbol"] or er["summary"][:48]
            if er["path"] in active_paths and label and label not in active_paths[er["path"]]:
                active_paths[er["path"]] = f"{active_paths[er['path']]},{label}"
            else:
                active_paths[er["path"]] = label
        return AgentSnapshot(
            agent_id=row["agent_id"],
            role=row["role"],
            joined_at=row["joined_at"],
            last_seen=row["last_seen"],
            base_epoch=row["base_epoch"],
            worktree=row["worktree"],
            branch=row["branch"],
            head_sha=row["head_sha"],
            active_paths=active_paths,
            last_test_status=row["last_test_status"],
            last_test_at=row["last_test_at"],
        )

    def join(
        self,
        agent_id: str,
        *,
        role: str = "worker",
        base_epoch: int | None = None,
        worktree: str = "",
        branch: str = "",
        head_sha: str = "",
    ) -> tuple[AgentSnapshot, BoardEvent]:
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            self._ensure_agent(
                conn,
                agent_id,
                now,
                role=role,
                base_epoch=base_epoch,
                worktree=worktree,
                branch=branch,
                head_sha=head_sha,
            )
            cur_epoch = self.store.get_int(conn, "epoch")
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="join",
                summary=role,
                metadata={"worktree": worktree, "branch": branch},
            )
            snap = self._load_agent_snapshot(conn, agent_id)
            ev = BoardEvent(seq=seq, timestamp=now, epoch=cur_epoch, agent_id=agent_id, kind="join", summary=role)
            return snap, ev

    def update_agent_git(
        self,
        agent_id: str,
        *,
        worktree: str = "",
        branch: str = "",
        head_sha: str = "",
    ) -> tuple[AgentSnapshot, BoardEvent | None]:
        """Update agent git metadata in place without emitting duplicate `join` events."""
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            existed = conn.execute("SELECT 1 FROM agents WHERE agent_id = ?", (agent_id,)).fetchone() is not None
            self._ensure_agent(
                conn,
                agent_id,
                now,
                worktree=worktree,
                branch=branch,
                head_sha=head_sha,
            )
            ev: BoardEvent | None = None
            if not existed:
                cur_epoch = self.store.get_int(conn, "epoch")
                seq = self.store.append_event(
                    conn,
                    timestamp=now,
                    epoch=cur_epoch,
                    agent_id=agent_id,
                    kind="join",
                    summary="worker",
                    metadata={"worktree": worktree, "branch": branch},
                )
                ev = BoardEvent(seq=seq, timestamp=now, epoch=cur_epoch, agent_id=agent_id, kind="join", summary="worker")
            return self._load_agent_snapshot(conn, agent_id), ev

    def release_agent(
        self, agent_id: str, *, paths: list[str] | None = None, reason: str = "session_end",
        committed_paths: list[str] | None = None,
    ) -> BoardEvent:
        """Release active edit spans & focus entries for an agent (called automatically on Stop/commit)."""
        now = time.time()
        metadata = {"committed_paths": list(committed_paths)} if committed_paths is not None else {}
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            if paths:
                placeholders = ",".join("?" for _ in paths)
                conn.execute(
                    f"DELETE FROM active_edits WHERE agent_id = ? AND path IN ({placeholders})",
                    [agent_id, *paths],
                )
            else:
                conn.execute("DELETE FROM active_edits WHERE agent_id = ?", (agent_id,))
                conn.execute("DELETE FROM focus_ring WHERE agent_id = ?", (agent_id,))
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="release",
                paths=tuple(paths or ()),
                summary=reason,
                metadata=metadata,
            )
            return BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="release",
                paths=tuple(paths or ()),
                summary=reason,
                metadata=metadata,
            )

    def sync_base_epoch(self, agent_id: str, epoch: int | None = None, *, head_sha: str = "") -> int:
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            target = cur_epoch if epoch is None else int(epoch)
            self._ensure_agent(conn, agent_id, now, base_epoch=target, head_sha=head_sha or None)
            # Refresh read_surface api_hashes on sync only if file_state is explicitly re-read;
            # sync updates base_epoch so stale-base warnings clear.
            return target

    def _upsert_surface(self, conn: Any, surface: FileSurface, *, author: str, epoch: int, now: float) -> list[str]:
        if surface.api_hash == "conflict":
            # Never overwrite sym_defs or file_state while a file contains unresolved merge conflict markers
            return []
        prev_row = conn.execute("SELECT api_hash, body_hash, symbols_json FROM file_state WHERE path = ?", (surface.path,)).fetchone()
        old_surface: FileSurface | None = None
        if prev_row is not None and prev_row["symbols_json"]:
            from swarm_coordinator.symbols import SymbolSpan

            old_syms = tuple(SymbolSpan(**s) for s in json.loads(prev_row["symbols_json"]))
            old_surface = FileSurface(
                path=surface.path,
                api_hash=prev_row["api_hash"],
                body_hash=prev_row["body_hash"],
                symbols=old_syms,
            )
        prev_def_info = {
            r["symbol"]: (
                r["author"],
                int(r["epoch"]),
                r["baseline_sig_hash"] or r["sig_hash"],
                r["baseline_contract_hash"] or r["contract_hash"],
                r["sig_hash"],
                r["contract_hash"],
            )
            for r in conn.execute(
                "SELECT symbol, author, epoch, sig_hash, contract_hash, baseline_sig_hash, baseline_contract_hash FROM sym_defs WHERE path = ?",
                (surface.path,),
            ).fetchall()
        }
        # Compute changed symbols against baseline / same-author defs so another worktree's
        # newly added symbols are neither misattributed nor wiped across parallel worktrees.
        changed_syms: list[str] = []
        if prev_def_info:
            new_sym_map = {s.name: s for s in surface.symbols}
            for s in surface.symbols:
                pe = prev_def_info.get(s.name)
                if pe is None:
                    changed_syms.append(s.name)
                elif s.sig_hash != pe[4] or s.contract_hash != pe[5]:
                    if pe[0] == "" or pe[0] == author or s.sig_hash != pe[2] or s.contract_hash != pe[3]:
                        changed_syms.append(s.name)
            for sym_name, pe in prev_def_info.items():
                if sym_name not in new_sym_map and (pe[0] == "" or pe[0] == author):
                    changed_syms.append(sym_name)
            changed_syms = sorted(set(changed_syms))
        else:
            changed_syms = diff_changed_symbols(old_surface, surface)
        changed_set = set(changed_syms)
        syms_payload = json.dumps([asdict(s) for s in surface.symbols])
        conn.execute(
            """
            INSERT INTO file_state(path, version_epoch, api_hash, body_hash, last_author, symbols_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                api_hash = excluded.api_hash,
                body_hash = excluded.body_hash,
                last_author = CASE WHEN excluded.last_author != '' THEN excluded.last_author ELSE file_state.last_author END,
                symbols_json = excluded.symbols_json,
                updated_at = excluded.updated_at
            """,
            (surface.path, epoch, surface.api_hash, surface.body_hash, author, syms_payload, now),
        )
        if author:
            conn.execute("DELETE FROM sym_defs WHERE path = ? AND (author = '' OR author = ?)", (surface.path, author))
        else:
            conn.execute("DELETE FROM sym_defs WHERE path = ? AND author = ''", (surface.path,))
        for s in surface.symbols:
            prev_entry = prev_def_info.get(s.name)
            # Preserve prior author for unchanged sibling symbols so sibling edits don't falsely blame untouched defs
            if prev_entry is not None and s.name not in changed_set:
                sym_author, sym_epoch, base_sig, base_contract = prev_entry[0], prev_entry[1], prev_entry[2], prev_entry[3]
            else:
                sym_author, sym_epoch = author, epoch
                if prev_entry is not None:
                    base_sig, base_contract = prev_entry[2], prev_entry[3]
                elif author == "":
                    base_sig, base_contract = s.sig_hash, s.contract_hash
                else:
                    # Edited without prior baseline read -> mark baseline as pre-peer so late readers still see skew
                    base_sig, base_contract = "__PRE_PEER__", "__PRE_PEER__"
            conn.execute(
                """
                INSERT OR REPLACE INTO sym_defs(
                    symbol, path, sig_hash, contract_hash, contract_summary,
                    baseline_sig_hash, baseline_contract_hash, signature, author, epoch
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s.name,
                    surface.path,
                    s.sig_hash,
                    s.contract_hash,
                    s.contract_summary,
                    base_sig,
                    base_contract,
                    s.signature,
                    sym_author,
                    sym_epoch,
                ),
            )
            # If this is an unmodified baseline read (author == ''), backfill any earlier callers whose seen_sig_hash was blank
            if author == "":
                conn.execute(
                    """
                    UPDATE sym_refs
                    SET seen_sig_hash = ?, seen_contract_hash = ?, seen_def_path = ?
                    WHERE symbol = ? AND path != ? AND seen_sig_hash = ''
                    """,
                    (s.sig_hash, s.contract_hash, surface.path, s.name, surface.path),
                )
        return changed_syms

    def _record_sym_refs(self, conn: Any, agent_id: str, path: str, surface: FileSurface) -> None:
        conn.execute("DELETE FROM sym_refs WHERE agent_id = ? AND path = ?", (agent_id, path))
        for ref in surface.references:
            def_row = conn.execute(
                """
                SELECT path, sig_hash, contract_hash, baseline_sig_hash, baseline_contract_hash, author
                FROM sym_defs
                WHERE symbol = ? AND path != ?
                ORDER BY epoch DESC LIMIT 1
                """,
                (ref, path),
            ).fetchone()
            if def_row is None:
                seen_sig, seen_contract, seen_def_path = "", "", ""
            elif def_row["author"] and def_row["author"] != agent_id:
                # A peer already mutated this symbol in another worktree! Only treat as seen if caller read that peer's hash.
                fs = conn.execute("SELECT body_hash FROM file_state WHERE path = ?", (def_row["path"],)).fetchone()
                has_seen_peer = False
                if fs and fs["body_hash"]:
                    has_seen_peer = (
                        conn.execute(
                            "SELECT 1 FROM seen_peer_hashes WHERE agent_id = ? AND path = ? AND peer_hash = ?",
                            (agent_id, def_row["path"], fs["body_hash"]),
                        ).fetchone()
                        is not None
                    )
                if has_seen_peer:
                    seen_sig = def_row["sig_hash"]
                    seen_contract = def_row["contract_hash"]
                else:
                    seen_sig = def_row["baseline_sig_hash"] or "__PRE_PEER__"
                    seen_contract = def_row["baseline_contract_hash"] or "__PRE_PEER__"
                seen_def_path = def_row["path"]
            else:
                seen_sig = def_row["sig_hash"]
                seen_contract = def_row["contract_hash"]
                seen_def_path = def_row["path"]
            conn.execute(
                """
                INSERT OR REPLACE INTO sym_refs(agent_id, path, symbol, seen_sig_hash, seen_contract_hash, seen_def_path)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (agent_id, path, ref, seen_sig, seen_contract, seen_def_path),
            )

    def record_read(
        self,
        agent_id: str,
        path: str,
        *,
        content: str | None = None,
        candidates: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], BoardEvent]:
        """Record a read/grep/glob to build the SSI read surface, clear seen peer hashes, and compute ECN."""
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            self._ensure_agent(conn, agent_id, now)
            cur_epoch = self.store.get_int(conn, "epoch")

            surface: FileSurface | None = None
            if path and content is not None:
                surface = extract_file_surface(path, content)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO read_surface(agent_id, path, api_hash, body_hash, references_json, seen_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (agent_id, path, surface.api_hash, surface.body_hash, json.dumps(list(surface.references)), now),
                )
                # Mark current peer edit hashes on this path as seen (clears sequence-ordered gate!)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO seen_peer_hashes(agent_id, path, peer_hash, seen_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (agent_id, path, surface.body_hash, now),
                )
                # Record symbol references with seen (sig_hash, contract_hash) for fine-grained cross-file rw-skew
                self._record_sym_refs(conn, agent_id, path, surface)
                # Refresh any existing sym_refs from OTHER files pointing at definitions in THIS file (agent just re-read the def!)
                for s in surface.symbols:
                    conn.execute(
                        """
                        UPDATE sym_refs
                        SET seen_sig_hash = ?, seen_contract_hash = ?, seen_def_path = ?
                        WHERE agent_id = ? AND symbol = ?
                        """,
                        (s.sig_hash, s.contract_hash, path, agent_id, s.name),
                    )
                # Seed file_state baseline if unseen so later edits can detect api_hash/contract_hash deltas
                exists = conn.execute("SELECT 1 FROM file_state WHERE path = ?", (path,)).fetchone()
                if exists is None:
                    self._upsert_surface(conn, surface, author="", epoch=cur_epoch, now=now)
            elif path:
                row = conn.execute("SELECT api_hash, body_hash FROM file_state WHERE path = ?", (path,)).fetchone()
                api_h = row["api_hash"] if row else ""
                body_h = row["body_hash"] if row else ""
                conn.execute(
                    """
                    INSERT OR REPLACE INTO read_surface(agent_id, path, api_hash, body_hash, references_json, seen_at)
                    VALUES (?, ?, ?, ?, '[]', ?)
                    """,
                    (agent_id, path, api_h, body_h, now),
                )
                if body_h:
                    conn.execute(
                        "INSERT OR REPLACE INTO seen_peer_hashes(agent_id, path, peer_hash, seen_at) VALUES (?, ?, ?, ?)",
                        (agent_id, path, body_h, now),
                    )

            # L2-1: ONLY push a committed single-file read into focus_ring; NEVER pollute focus_ring with bulk Grep candidates!
            if path:
                self.store.push_focus(conn, agent_id, [path], kind="read", now=now)

            query_targets = [t for t in ([path] if path else []) + list(candidates or []) if t]
            ecn = self._compute_ecn(conn, agent_id, query_targets, allow_slice=bool(candidates))
            event_metadata = {
                "symbols": sorted({s.name for s in surface.symbols} | set(surface.references)) if surface else [],
                **(metadata or {}),
                "ecn_hot": ecn.get("hot", {}),
            }
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="read",
                paths=(path,) if path else tuple(query_targets[:4]),
                summary=f"read {path or len(query_targets)}",
                metadata=event_metadata,
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="read",
                paths=(path,) if path else tuple(query_targets[:4]),
                summary=f"read {path or len(query_targets)}",
                metadata=event_metadata,
            )
            return ecn, ev

    def record_branch_commit(
        self,
        agent_id: str,
        branch: str,
        paths: list[str],
        *,
        head_sha: str = "",
    ) -> int:
        """L3-3: Remember paths committed on an unmerged peer branch with a monotonic SQLite `commit_seq`."""
        if not branch or not paths:
            return 0
        now = time.time()
        with self.store.tx() as conn:
            seq = self.store.get_int(conn, "branch_commit_seq") + 1
            self.store.set_int(conn, "branch_commit_seq", seq)
            for p in paths[:32]:
                if p:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO branch_commits(branch, path, agent_id, head_sha, committed_at, commit_seq)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (branch, p, agent_id, head_sha, now, seq),
                    )
                    self.store.push_focus(conn, agent_id, [p], kind="commit", now=now)
            if head_sha:
                conn.execute(
                    """
                    UPDATE branch_commits
                    SET head_sha = ?, committed_at = ?, commit_seq = ?
                    WHERE branch = ? AND agent_id = ?
                    """,
                    (head_sha, now, seq, branch, agent_id),
                )
            return seq

    def list_earlier_committed_branches(self, agent_id: str, branch: str = "") -> list[dict[str, Any]]:
        """Return distinct peer branches whose latest commit was linearized earlier than this caller's branch.

        Guarantees deterministic single-owner merge handoff (no mutual merge race):
        - First committer sees 0 earlier peer branches and exits cleanly.
        - Later committer (higher `commit_seq`, or lexicographically later `agent_id` on tie) sees earlier peer branches.
        - If caller has not recorded a branch commit yet, returns all committed peer branches so uncommitted conflicts are caught.
        """
        with self.store.tx() as conn:
            my_seq = 0
            if branch:
                row = conn.execute(
                    "SELECT MAX(commit_seq) AS s FROM branch_commits WHERE branch = ? AND agent_id = ?",
                    (branch, agent_id),
                ).fetchone()
                my_seq = int(row["s"] or 0) if row else 0
            else:
                row = conn.execute(
                    "SELECT MAX(commit_seq) AS s FROM branch_commits WHERE agent_id = ?",
                    (agent_id,),
                ).fetchone()
                my_seq = int(row["s"] or 0) if row else 0

            peer_rows = conn.execute(
                """
                SELECT branch, agent_id, MAX(head_sha) AS head_sha, MAX(commit_seq) AS commit_seq, MAX(committed_at) AS committed_at
                FROM branch_commits
                WHERE agent_id != ? AND (? = '' OR branch != ?)
                GROUP BY branch, agent_id
                ORDER BY commit_seq ASC, agent_id ASC
                """,
                (agent_id, branch, branch),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in peer_rows:
                p_seq = int(r["commit_seq"] or 0)
                p_agent = str(r["agent_id"])
                if my_seq > 0:
                    if p_seq > my_seq:
                        continue
                    if p_seq == my_seq and p_agent >= agent_id:
                        continue
                out.append(
                    {
                        "branch": str(r["branch"]),
                        "agent_id": p_agent,
                        "head_sha": str(r["head_sha"] or ""),
                        "commit_seq": p_seq,
                    }
                )
            return out

    def _compute_ecn(
        self,
        conn: Any,
        agent_id: str,
        candidates: list[str],
        *,
        allow_slice: bool = False,
    ) -> dict[str, Any]:
        """O(1) Packet ECN congestion check over `focus_ring` + `branch_commits` + stateless consistent-hash slicing on t=0 stampedes."""
        if not candidates:
            return {}
        hot: dict[str, list[str]] = {}
        clear: list[str] = []
        unique_cands: list[str] = []
        seen: set[str] = set()
        for target in candidates:
            if not target or target in seen:
                continue
            seen.add(target)
            unique_cands.append(target)
            file_part = target.split("::", 1)[0] if "::" in target else target
            # Match both exact target, test file, and corresponding source module basename (e.g. test_mod_0.py <-> mod_0.py)
            mod_like = ""
            if file_part.endswith(".py") and Path(file_part).name.startswith("test_"):
                mod_like = "%/" + Path(file_part).name[5:]
            rows = conn.execute(
                "SELECT DISTINCT agent_id FROM focus_ring WHERE (target = ? OR target = ?) AND agent_id != ?",
                (target, file_part, agent_id),
            ).fetchall()
            peers = {r["agent_id"] for r in rows}
            bc_rows = conn.execute(
                "SELECT DISTINCT agent_id FROM branch_commits WHERE (path = ? OR (? != '' AND path LIKE ?)) AND agent_id != ?",
                (file_part, mod_like, mod_like, agent_id),
            ).fetchall()
            peers.update(r["agent_id"] for r in bc_rows)
            if mod_like:
                mod_rows = conn.execute(
                    "SELECT DISTINCT agent_id FROM focus_ring WHERE target LIKE ? AND agent_id != ?",
                    (mod_like, agent_id),
                ).fetchall()
                peers.update(r["agent_id"] for r in mod_rows)
            if peers:
                hot[target] = sorted(peers)
            else:
                clear.append(target)

        if hot:
            return {"hot": hot, "clear": clear[:4]}

        # L3-3: Stateless consistent-hash / rank slice when >=2 active peers hit a multi-target failure list at t=0
        if allow_slice and len(unique_cands) >= 2:
            active_rows = conn.execute("SELECT agent_id FROM agents ORDER BY agent_id").fetchall()
            active_ids = [r["agent_id"] for r in active_rows]
            if len(active_ids) >= 2 and agent_id in active_ids:
                rank = active_ids.index(agent_id)
                n_agents = len(active_ids)
                my_slice = [c for idx, c in enumerate(unique_cands) if idx % n_agents == rank]
                if my_slice and len(my_slice) < len(unique_cands):
                    return {"hot": {}, "clear": my_slice[:4], "slice_rank": f"{rank + 1}/{n_agents}"}
        return {}

    def _assess_conflict_in_tx(
        self,
        conn: Any,
        agent_id: str,
        paths: list[str],
        *,
        symbol: str = "",
        start_line: int = 0,
        end_line: int = 0,
        base_epoch: int | None = None,
        candidates: list[str] | None = None,
    ) -> ConflictAssessment:
        cur_epoch = self.store.get_int(conn, "epoch")
        row = conn.execute("SELECT base_epoch FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
        effective_base = (
            cur_epoch if base_epoch is None and row is None else (
                int(base_epoch) if base_epoch is not None else int(row["base_epoch"])
            )
        )

        overlapping: dict[str, list[str]] = {}
        disjoint_peers: dict[str, list[str]] = {}
        changed: list[str] = []

        for path in paths:
            if not path:
                continue
            fs = conn.execute("SELECT version_epoch FROM file_state WHERE path = ?", (path,)).fetchone()
            if fs is not None and int(fs["version_epoch"]) > effective_base:
                changed.append(path)

            peer_rows = conn.execute(
                """
                SELECT agent_id, seq, symbol, start_line, end_line, file_hash
                FROM active_edits
                WHERE path = ? AND agent_id != ?
                """,
                (path, agent_id),
            ).fetchall()
            for pr in peer_rows:
                # L2-2: If caller explicitly read this exact peer file hash, unblock (re-arms automatically on any new peer hash)
                if pr["file_hash"]:
                    seen = conn.execute(
                        "SELECT 1 FROM seen_peer_hashes WHERE agent_id = ? AND path = ? AND peer_hash = ?",
                        (agent_id, path, pr["file_hash"]),
                    ).fetchone()
                    if seen is not None:
                        continue
                is_overlap = spans_overlap(
                    symbol,
                    (start_line, end_line),
                    pr["symbol"] or "",
                    (int(pr["start_line"]), int(pr["end_line"])),
                )
                if is_overlap:
                    overlapping.setdefault(path, [])
                    if pr["agent_id"] not in overlapping[path]:
                        overlapping[path].append(pr["agent_id"])
                else:
                    disjoint_peers.setdefault(path, [])
                    if pr["agent_id"] not in disjoint_peers[path]:
                        disjoint_peers[path].append(pr["agent_id"])

        for k in overlapping:
            overlapping[k].sort()
        for k in disjoint_peers:
            disjoint_peers[k].sort()

        # L2-2: Symbol-level SSI rw-skew via sym_refs JOIN sym_defs (catches transitive callers + behavioral contract_hash,
        # and stays silent when a peer edits an unrelated sibling function in the same file!)
        rw_skew: list[dict[str, Any]] = []
        sym_checked_def_paths: set[str] = set()
        seen_skew_keys: set[tuple[str, str]] = set()
        ref_rows = conn.execute(
            """
            SELECT sr.path AS ref_path, sr.symbol, sr.seen_sig_hash, sr.seen_contract_hash,
                   sd.path AS def_path, sd.sig_hash, sd.contract_hash, sd.contract_summary,
                   sd.signature, sd.author, sd.epoch
            FROM sym_refs sr
            JOIN sym_defs sd ON sd.symbol = sr.symbol
            WHERE sr.agent_id = ? AND sd.path != sr.path
            """,
            (agent_id,),
        ).fetchall()
        for ref_r in ref_rows:
            def_path = ref_r["def_path"]
            sym_checked_def_paths.add(def_path)
            if not ref_r["author"] or ref_r["author"] == agent_id:
                continue
            sig_changed = bool(ref_r["seen_sig_hash"] and ref_r["sig_hash"] != ref_r["seen_sig_hash"])
            contract_changed = bool(
                ref_r["seen_contract_hash"] and ref_r["contract_hash"] != ref_r["seen_contract_hash"]
            )
            if sig_changed or contract_changed:
                key = (def_path, ref_r["symbol"])
                if key not in seen_skew_keys:
                    seen_skew_keys.add(key)
                    kind_lbl = "signature+contract" if (sig_changed and contract_changed) else ("signature" if sig_changed else "contract")
                    rw_skew.append(
                        {
                            "path": def_path,
                            "symbol": ref_r["symbol"],
                            "via": ref_r["ref_path"],
                            "by": ref_r["author"],
                            "epoch": int(ref_r["epoch"]),
                            "kind": kind_lbl,
                            "sig_hash": ref_r["sig_hash"],
                            "contract_hash": ref_r["contract_hash"],
                            "new_signature": ref_r["signature"][:100],
                            "new_contract": ref_r["contract_summary"][:100],
                        }
                    )

        # Fallback to file-level read_surface api_hash ONLY for read files not already covered by fine-grained sym_refs
        read_rows = conn.execute(
            "SELECT path, api_hash, references_json FROM read_surface WHERE agent_id = ?",
            (agent_id,),
        ).fetchall()
        for rr in read_rows:
            rpath = rr["path"]
            r_api = rr["api_hash"]
            if not r_api or rpath in sym_checked_def_paths:
                continue
            fs = conn.execute(
                "SELECT api_hash, last_author, version_epoch, symbols_json FROM file_state WHERE path = ?",
                (rpath,),
            ).fetchone()
            if fs is not None and fs["api_hash"] and fs["api_hash"] != r_api and fs["last_author"] != agent_id:
                rw_skew.append(
                    {
                        "path": rpath,
                        "symbol": "",
                        "by": fs["last_author"] or "peer",
                        "epoch": int(fs["version_epoch"]),
                        "kind": "signature",
                        "old_api_hash": r_api,
                        "new_api_hash": fs["api_hash"],
                    }
                )

        # Causal test taints touching caller's paths or symbols
        test_taints: list[dict[str, Any]] = []
        if paths:
            placeholders = ",".join("?" for _ in paths)
            t_rows = conn.execute(
                f"""
                SELECT test_name, path, symbol, agent_id, epoch, summary
                FROM test_taints
                WHERE path IN ({placeholders})
                ORDER BY updated_at DESC LIMIT 4
                """,
                paths,
            ).fetchall()
            for tr in t_rows:
                test_taints.append(dict(tr))
        if symbol and len(test_taints) < 4:
            t_rows = conn.execute(
                """
                SELECT test_name, path, symbol, agent_id, epoch, summary
                FROM test_taints
                WHERE symbol = ?
                ORDER BY updated_at DESC LIMIT 4
                """,
                (symbol,),
            ).fetchall()
            seen_tn = {(t["test_name"], t["path"]) for t in test_taints}
            for tr in t_rows:
                if (tr["test_name"], tr["path"]) not in seen_tn:
                    test_taints.append(dict(tr))

        # Provenance disagreements on caller's paths (Surfacing Disagreement, 2611.22461)
        disagreements = self._find_disagreements_in_tx(conn, paths=paths)

        # Peer unmerged branch commits touching caller's paths (prevents duplicate triage fixes)
        committed_branch_peers: list[dict[str, str]] = []
        clean_paths = [p for p in paths if p]
        if clean_paths:
            ph_bc = ",".join("?" for _ in clean_paths)
            bc_rows = conn.execute(
                f"SELECT path, branch, agent_id, head_sha FROM branch_commits WHERE path IN ({ph_bc}) AND agent_id != ? ORDER BY committed_at DESC LIMIT 8",
                [*clean_paths, agent_id],
            ).fetchall()
            committed_branch_peers = [
                {
                    "path": str(r["path"]),
                    "branch": str(r["branch"]),
                    "agent_id": str(r["agent_id"]),
                    "head_sha": str(r["head_sha"] or ""),
                }
                for r in bc_rows
            ]

        # Packet ECN check (only emit t=0 slice on explicit multi-target candidates, never on plain focus_paths)
        ecn = self._compute_ecn(
            conn,
            agent_id,
            list(candidates or paths),
            allow_slice=bool(candidates),
        )

        stale = bool(changed) or effective_base < cur_epoch
        if changed:
            risk = "HIGH"
            advice = (
                f"Rebase on epoch {cur_epoch} before writing/publishing; "
                f"modified since epoch {effective_base}: {', '.join(changed)}"
            )
        elif overlapping:
            risk = "HIGH" if len(paths) == 1 else "MEDIUM"
            details = "; ".join(f"{p} ({', '.join(a)})" for p, a in overlapping.items())
            advice = f"Active peer overlap on {details}; coordinate or pull latest before publishing."
        elif rw_skew:
            risk = "HIGH"
            skew_desc = "; ".join(f"{s['path']} by {s['by']}" for s in rw_skew[:2])
            advice = f"API signature drift (rw-skew) on read dependency: {skew_desc}; re-read before committing."
        elif disagreements:
            risk = "MEDIUM"
            advice = f"Unresolved peer disagreement on {disagreements[0]['topic']}; inspect both claims."
        elif test_taints:
            risk = "MEDIUM"
            advice = f"Peer test failure touches target: {test_taints[0]['test_name']} ({test_taints[0]['agent_id']})."
        else:
            risk = "LOW"
            advice = "Clear to proceed."

        return ConflictAssessment(
            risk=risk,
            stale_base=stale,
            current_epoch=cur_epoch,
            base_epoch=effective_base,
            overlapping_agents=overlapping,
            changed_since_base=changed,
            advice=advice,
            rw_skew=rw_skew,
            test_taints=test_taints,
            disagreements=disagreements,
            ecn=ecn,
            disjoint_same_file_peers=disjoint_peers,
            committed_branch_peers=committed_branch_peers,
        )

    def assess_conflict(
        self,
        agent_id: str,
        paths: list[str],
        *,
        symbol: str = "",
        start_line: int = 0,
        end_line: int = 0,
        base_epoch: int | None = None,
    ) -> ConflictAssessment:
        """Pure read-only conflict assessment (never mutates `active_edits`)."""
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            return self._assess_conflict_in_tx(
                conn,
                agent_id,
                paths,
                symbol=symbol,
                start_line=start_line,
                end_line=end_line,
                base_epoch=base_epoch,
            )

    def preflight_edit(
        self,
        agent_id: str,
        path: str,
        *,
        symbol: str = "",
        start_line: int = 0,
        end_line: int = 0,
        base_epoch: int | None = None,
    ) -> ConflictAssessment:
        """Strictly read-only PreToolUse check (eliminates the mutual-deadlock bug)."""
        return self.assess_conflict(
            agent_id,
            [path],
            symbol=symbol,
            start_line=start_line,
            end_line=end_line,
            base_epoch=base_epoch,
        )

    def record_edit(
        self,
        agent_id: str,
        path: str,
        *,
        symbol: str = "",
        summary: str = "",
        base_epoch: int | None = None,
        start_line: int = 0,
        end_line: int = 0,
        content: str | None = None,
        commit_claim: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[ConflictAssessment, BoardEvent]:
        """Assess conflict FIRST (no deadlock), then record edit span & update `(api_hash, body_hash)`."""
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            ep = self._ensure_agent(conn, agent_id, now, base_epoch=base_epoch)
            cur_epoch = self.store.get_int(conn, "epoch")

            # Assess BEFORE recording caller's own span so a refused edit never deadlocks peers
            assessment = self._assess_conflict_in_tx(
                conn,
                agent_id,
                [path],
                symbol=symbol,
                start_line=start_line,
                end_line=end_line,
                base_epoch=ep,
            )

            api_h = ""
            body_h = ""
            changed_syms: list[str] = []
            if content is not None:
                surface = extract_file_surface(path, content)
                api_h = surface.api_hash
                body_h = surface.body_hash
                changed_syms = self._upsert_surface(conn, surface, author=agent_id, epoch=cur_epoch, now=now)
                # Caller has obviously seen their own content + record its symbol references
                conn.execute(
                    "INSERT OR REPLACE INTO read_surface(agent_id, path, api_hash, body_hash, references_json, seen_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (agent_id, path, api_h, body_h, json.dumps(list(surface.references)), now),
                )
                self._record_sym_refs(conn, agent_id, path, surface)

            event_metadata = {
                "symbols": sorted(set(changed_syms) | ({symbol} if symbol else set())),
                **(metadata or {}),
                "symbol": symbol,
                "start_line": start_line,
                "end_line": end_line,
                "base_epoch": ep,
                "api_hash": api_h,
                "changed_symbols": changed_syms,
                "derived_from": self._recent_claim_sources_in_tx(conn, agent_id),
            }
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="edit",
                paths=(path,),
                summary=summary[:160],
                outcome=assessment.risk.lower(),
                metadata=event_metadata,
            )
            if commit_claim:
                if symbol or int(start_line) > 0:
                    # Remove stale whole-file wildcard rows once a concrete symbol or line span is known
                    conn.execute(
                        """
                        DELETE FROM active_edits
                        WHERE agent_id = ? AND path = ? AND symbol = '' AND start_line = 0 AND end_line = 0
                        """,
                        (agent_id, path),
                    )
                conn.execute(
                    """
                    INSERT INTO active_edits(agent_id, path, seq, symbol, start_line, end_line, summary, file_hash, api_hash, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(agent_id, path, symbol) DO UPDATE SET
                        start_line = excluded.start_line,
                        end_line = excluded.end_line,
                        summary = excluded.summary,
                        file_hash = CASE WHEN excluded.file_hash != '' THEN excluded.file_hash ELSE active_edits.file_hash END,
                        api_hash = CASE WHEN excluded.api_hash != '' THEN excluded.api_hash ELSE active_edits.api_hash END,
                        updated_at = excluded.updated_at
                    """,
                    (agent_id, path, seq, symbol, int(start_line), int(end_line), summary[:120], body_h, api_h, now),
                )
                focus_items = [path]
                if symbol:
                    focus_items.append(f"{path}::{symbol}")
                self.store.push_focus(conn, agent_id, focus_items, kind="edit", now=now)

            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="edit",
                paths=(path,),
                summary=summary[:160],
                outcome=assessment.risk.lower(),
                metadata=event_metadata,
            )
            return assessment, ev

    def record_test(
        self,
        agent_id: str,
        *,
        passed: bool,
        summary: str = "",
        paths: list[str] | None = None,
        output: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], BoardEvent]:
        """Record test status, parse failing `(test, file, sym)` taints, and compute ECN on failing tests."""
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            self._ensure_agent(conn, agent_id, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            status_str = "passed" if passed else "failed"
            conn.execute(
                "UPDATE agents SET last_test_status = ?, last_test_at = ?, last_seen = ? WHERE agent_id = ?",
                (status_str, now, now, agent_id),
            )

            failures = [] if passed else parse_test_failures(output)
            taint_paths = list(paths or ())
            failing_targets: list[str] = []
            if passed:
                # L2-4: Scope taint deletion to narrowed paths/tests from the passing command; only clear all agent taints on a full-suite pass
                cmd_paths: list[str] = []
                cmd_tests: list[str] = []
                for tok in summary.split():
                    cleaned = tok.strip("'\"")
                    if "::" in cleaned:
                        cmd_tests.append(cleaned)
                        cmd_paths.append(cleaned.split("::", 1)[0])
                    elif "/" in cleaned or cleaned.endswith((".py", ".rs", ".ts", ".tsx", ".js", ".jsx", ".go")):
                        cmd_paths.append(cleaned)
                scoped_paths = sorted(set(taint_paths + cmd_paths))
                if cmd_tests or scoped_paths:
                    if cmd_tests:
                        ph_t = ",".join("?" for _ in cmd_tests)
                        conn.execute(f"DELETE FROM test_taints WHERE test_name IN ({ph_t})", cmd_tests)
                    if scoped_paths:
                        ph_p = ",".join("?" for _ in scoped_paths)
                        conn.execute(f"DELETE FROM test_taints WHERE path IN ({ph_p})", scoped_paths)
                else:
                    conn.execute("DELETE FROM test_taints WHERE agent_id = ?", (agent_id,))
            else:
                for f in failures:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO test_taints(test_name, path, symbol, agent_id, epoch, summary, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (f.test_name, f.path, f.symbol, agent_id, cur_epoch, f.summary, now),
                    )
                    if f.test_name and not f.test_name.startswith(("tb:", "loc:")):
                        failing_targets.append(f.test_name)
                    if f.path and f.path not in taint_paths:
                        taint_paths.append(f.path)
                if not failures and taint_paths:
                    for p in taint_paths:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO test_taints(test_name, path, symbol, agent_id, epoch, summary, updated_at)
                            VALUES (?, ?, '', ?, ?, ?, ?)
                            """,
                            (summary[:80] or "test_failure", p, agent_id, cur_epoch, summary[:120], now),
                        )

            # L2-1: Query ECN read-only for failing test targets; do NOT pollute focus_ring with all failures before worker picks one!
            ecn: dict[str, Any] = self._compute_ecn(conn, agent_id, failing_targets, allow_slice=True) if failing_targets else {}

            # T2b thrash circuit breaker: pass resets consecutive failures; fail increments and trips at threshold
            guardrail_info = self._record_outcome_in_tx(
                conn,
                agent_id,
                success=passed,
                kind="test",
                paths=taint_paths[:8],
                summary=summary[:120],
                now=now,
                cur_epoch=cur_epoch,
            )

            event_metadata = {
                "symbols": sorted(
                    {f.symbol for f in failures if f.symbol}
                    | {t.strip("'\"").rsplit("::", 1)[-1].split("[", 1)[0] for t in summary.split() if "::" in t}
                    - {""}
                ),
                "attempt_status": "worked" if passed else "failed",
                **(metadata or {}),
                "failures": [asdict(f) for f in failures[:6]],
                "guardrail": guardrail_info,
            }
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="test",
                paths=tuple(taint_paths[:8]),
                summary=summary[:160],
                outcome=status_str,
                metadata=event_metadata,
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="test",
                paths=tuple(taint_paths[:8]),
                summary=summary[:160],
                outcome=status_str,
                metadata=event_metadata,
            )
            return {"failures": [asdict(f) for f in failures], "ecn": ecn, "guardrail": guardrail_info}, ev

    def record_claim(
        self,
        agent_id: str,
        topic: str,
        claim_text: str,
        *,
        paths: list[str] | None = None,
        evidence: str = "",
        authority: str = "peer",
        metadata: dict[str, Any] | None = None,
        predicate_key: str = "",
        deliver_conflicts: bool = False,
    ) -> tuple[dict[str, Any], BoardEvent]:
        """MIGRO + Surfacing Disagreement: append an immutable provenance claim; never silently overwrite."""
        now = time.time()
        clean_topic = topic.strip() or (paths[0] if paths else "general")
        norm_paths = sorted(set(p.strip().lstrip("./") for p in (paths or ()) if str(p).strip()))
        eff_authority = "operator" if str(authority).strip().lower() == "operator" else "peer"
        predicate_key = (predicate_key or str((metadata or {}).get("predicate_key") or "")).strip()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            if eff_authority != "operator":
                self._ensure_agent(conn, agent_id, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            derived_from = self._recent_claim_sources_in_tx(conn, agent_id)
            event_metadata = {
                "symbols": sorted({next(s for s in match.groups() if s) for match in
                                   _CLAIM_SYMBOL_RE.finditer(f"{clean_topic} {claim_text[:400]}")}),
                **(metadata or {}),
                "topic": clean_topic,
                "evidence": evidence[:200],
                "authority": eff_authority,
                "predicate_key": predicate_key,
                "derived_from": derived_from,
            }
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="operator_datum" if eff_authority == "operator" else "claim",
                paths=tuple(norm_paths),
                summary=f"{clean_topic}: {claim_text[:120]}",
                metadata=event_metadata,
            )
            cur = conn.execute(
                """
                INSERT INTO claims(seq, timestamp, epoch, agent_id, topic, claim_text, paths_json, evidence,
                                   authority, predicate_key, derived_from_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seq,
                    now,
                    cur_epoch,
                    agent_id,
                    clean_topic,
                    claim_text[:400],
                    json.dumps(norm_paths),
                    evidence[:240],
                    eff_authority,
                    predicate_key,
                    json.dumps(derived_from),
                ),
            )
            claim_id = int(cur.lastrowid)
            disagreements = self._find_disagreements_in_tx(conn, topic=clean_topic, paths=norm_paths)
            if deliver_conflicts:
                self._record_claim_reads_in_tx(
                    conn, agent_id,
                    {item["claim_id"] for group in disagreements for item in group["claims"]},
                    source="record_claim",
                )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="operator_datum" if eff_authority == "operator" else "claim",
                paths=tuple(norm_paths),
                summary=f"{clean_topic}: {claim_text[:120]}",
                metadata=event_metadata,
            )
            return {
                "claim_id": claim_id,
                "topic": clean_topic,
                "authority": eff_authority,
                "paths": norm_paths,
                "derived_from": derived_from,
                "disagreement": bool(disagreements),
                "conflict_set": disagreements,
            }, ev

    def pin_datum(
        self,
        topic: str,
        claim_text: str,
        *,
        paths: list[str] | None = None,
        evidence: str = "",
        operator_id: str = "operator",
    ) -> tuple[dict[str, Any], BoardEvent]:
        """Plant a non-destructive operator datum (`authority='operator'`) without retracting peer claims."""
        return self.record_claim(
            operator_id,
            topic,
            claim_text,
            paths=paths,
            evidence=evidence,
            authority="operator",
        )

    def retract_claim(self, agent_id: str, claim_id: int, *, reason: str = "") -> tuple[bool, BoardEvent]:
        """Peer audit/rollback primitive (`AI Agents Can Self-Govern`, arXiv:2612.07908)."""
        now = time.time()
        with self.store.tx() as conn:
            cur_epoch = self.store.get_int(conn, "epoch")
            cur = conn.execute(
                "UPDATE claims SET retracted_by = ?, retract_reason = ? WHERE claim_id = ? AND retracted_by = ''",
                (agent_id, reason[:200], int(claim_id)),
            )
            ok = cur.rowcount > 0
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="retract",
                summary=f"retract #{claim_id}: {reason[:120]}",
                outcome="retracted" if ok else "not_found",
            )
            return ok, BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="retract",
                summary=f"retract #{claim_id}: {reason[:120]}",
                outcome="retracted" if ok else "not_found",
            )

    def _recent_claim_sources_in_tx(self, conn: Any, agent_id: str) -> list[int]:
        return [int(row["seq"]) for row in conn.execute(
            """
            SELECT c.seq FROM claim_reads r JOIN claims c ON c.claim_id = r.claim_id
            WHERE r.agent_id = ?
            ORDER BY r.read_seq DESC, r.claim_id DESC LIMIT 8
            """,
            (agent_id,),
        )]

    def _record_claim_reads_in_tx(
        self, conn: Any, agent_id: str, claim_ids: set[int], *, source: str,
    ) -> None:
        if not agent_id or not claim_ids:
            return
        ids = [row["claim_id"] for row in conn.execute(
            "SELECT claim_id FROM claims WHERE agent_id != ? AND claim_id IN (SELECT value FROM json_each(?)) ORDER BY claim_id",
            (agent_id, json.dumps(sorted(claim_ids))),
        )]
        if not ids:
            return
        seq = self.store.append_event(
            conn,
            timestamp=time.time(),
            epoch=self.store.get_int(conn, "epoch"),
            agent_id=agent_id,
            kind="claim_read",
            summary=source,
            metadata={"claim_ids": ids},
        )
        conn.executemany(
            """
            INSERT INTO claim_reads(agent_id, claim_id, read_seq)
            VALUES (?, ?, ?)
            ON CONFLICT(agent_id, claim_id) DO UPDATE SET read_seq = excluded.read_seq
            """,
            [(agent_id, claim_id, seq) for claim_id in ids],
        )

    def _find_disagreements_in_tx(
        self,
        conn: Any,
        *,
        topic: str = "",
        paths: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        conditions = ["retracted_by = ''"]
        params: list[Any] = []
        if topic:
            conditions.append("topic = ?")
            params.append(topic)
        if paths:
            focus_json = json.dumps(paths)
            conditions.append(
                "(topic IN (SELECT value FROM json_each(?)) OR EXISTS ("
                "SELECT 1 FROM json_each(claims.paths_json) WHERE value IN (SELECT value FROM json_each(?))))"
            )
            params.extend((focus_json, focus_json))
        rows = conn.execute(
            f"""
            SELECT claim_id, agent_id, topic, claim_text, paths_json, evidence, authority, epoch,
                   predicate_key, derived_from_json
            FROM claims WHERE {' AND '.join(conditions)}
            ORDER BY CASE WHEN authority = 'operator' THEN 0 ELSE 1 END, claim_id DESC
            """,
            params,
        )
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in rows:
            grouped.setdefault((r["topic"], r["predicate_key"]), []).append(
                {
                    "claim_id": r["claim_id"],
                    "agent_id": r["agent_id"],
                    "claim": r["claim_text"],
                    "evidence": r["evidence"],
                    "authority": str(r["authority"] or "peer"),
                    "epoch": r["epoch"],
                    "paths": json.loads(r["paths_json"]),
                    "derived_from": json.loads(r["derived_from_json"]),
                }
            )
        disagreements: list[dict[str, Any]] = []
        for (t, predicate_key), items in grouped.items():
            if predicate_key:
                lead = items[0]
                others = [item for item in items if item["agent_id"] != lead["agent_id"]]
                if not others:
                    continue
                opposing = next((item for item in others if item["claim"].strip().lower() !=
                                 lead["claim"].strip().lower()), None)
                if opposing is None:
                    opposing = others[0]
                    lead = next((item for item in items if item["agent_id"] == lead["agent_id"] and
                                 item["claim"].strip().lower() != opposing["claim"].strip().lower()), None)
                if lead is None:
                    continue
                pair = sorted((lead, opposing), key=lambda it: (it["authority"] != "operator", -it["claim_id"]))
            else:
                pair = []
            by_agent: dict[str, dict[str, Any]] = {}
            for item in pair + items:
                by_agent.setdefault(item["agent_id"], item)
            distinct_texts = {it["claim"].strip().lower() for it in by_agent.values()}
            if len(by_agent) >= 2 and len(distinct_texts) >= 2:
                disagreements.append({
                    "topic": t, "claims": list(by_agent.values()),
                    **({"predicate_key": predicate_key} if predicate_key else {}),
                })
        return disagreements

    def query_claims(
        self,
        *,
        topic: str = "",
        paths: list[str] | None = None,
        query: str = "",
        limit: int = 12,
        agent_id: str = "",
    ) -> dict[str, Any]:
        """Deferred-selectivity query returning exact provenance claims (operator datums ranked first) + explicit conflict sets."""
        with self.store.tx() as conn:
            rows = conn.execute(
                """
                SELECT claim_id, agent_id, topic, claim_text, paths_json, evidence, authority, epoch,
                       predicate_key, derived_from_json
                FROM claims
                WHERE retracted_by = ''
                ORDER BY CASE WHEN authority = 'operator' THEN 0 ELSE 1 END, claim_id DESC
                LIMIT 200
                """
            ).fetchall()
            focus_set = set(paths or ())
            q_tokens = [tok.lower() for tok in query.split() if len(tok) >= 2]
            matched: list[dict[str, Any]] = []
            for r in rows:
                c_paths = json.loads(r["paths_json"])
                if topic and r["topic"] != topic:
                    continue
                if focus_set and r["topic"] not in focus_set and not (focus_set & set(c_paths)):
                    continue
                if q_tokens:
                    hay = f"{r['topic']} {r['claim_text']} {r['evidence']} {' '.join(c_paths)}".lower()
                    if not any(tok in hay for tok in q_tokens):
                        continue
                matched.append(
                    {
                        "claim_id": r["claim_id"],
                        "agent_id": r["agent_id"],
                        "topic": r["topic"],
                        "claim": r["claim_text"],
                        "evidence": r["evidence"],
                        "authority": str(r["authority"] or "peer"),
                        "epoch": r["epoch"],
                        "paths": c_paths,
                        "predicate_key": r["predicate_key"],
                        "derived_from": json.loads(r["derived_from_json"]),
                    }
                )
                if len(matched) >= limit:
                    break
            disagreements = self._find_disagreements_in_tx(conn, topic=topic, paths=paths)
            self._record_claim_reads_in_tx(
                conn, agent_id,
                {c["claim_id"] for c in matched} | {c["claim_id"] for d in disagreements for c in d["claims"]},
                source="query_claims",
            )
            return {
                "claims": matched,
                "disagreements": disagreements,
                "has_disagreement": bool(disagreements),
            }

    def get_intersecting_operator_datums(self, paths: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
        """Return active `authority='operator'` datums whose paths intersect `paths` (flags tainted paths)."""
        norm_set = {p.strip().lstrip("./") for p in paths if str(p).strip()}
        if not norm_set:
            return []
        with self.store.tx() as conn:
            return self._intersecting_operator_datums_in_tx(conn, norm_set)

    def _intersecting_operator_datums_in_tx(self, conn: Any, path_set: set[str]) -> list[dict[str, Any]]:
        if not path_set:
            return []
        rows = conn.execute(
            """
            SELECT claim_id, agent_id, topic, claim_text, paths_json, evidence, epoch, timestamp
            FROM claims
            WHERE retracted_by = '' AND authority = 'operator'
            ORDER BY claim_id DESC LIMIT 32
            """
        ).fetchall()
        if not rows:
            return []
        tainted_paths = {
            str(r["path"])
            for r in conn.execute("SELECT DISTINCT path FROM test_taints").fetchall()
            if str(r["path"])
        }
        out: list[dict[str, Any]] = []
        for r in rows:
            c_paths = [str(p).strip().lstrip("./") for p in json.loads(r["paths_json"]) if str(p).strip()]
            matched_paths = [p for p in path_set if any(_path_matches_pattern(p, cp) or p == cp for cp in c_paths)]
            if not matched_paths and r["topic"] not in path_set:
                continue
            out.append(
                {
                    "claim_id": int(r["claim_id"]),
                    "agent_id": str(r["agent_id"]),
                    "topic": str(r["topic"]),
                    "claim": str(r["claim_text"]),
                    "evidence": str(r["evidence"]),
                    "paths": c_paths,
                    "epoch": int(r["epoch"]),
                    "tainted": any(p in tainted_paths for p in (matched_paths or c_paths)),
                }
            )
        return out

    def try_publish(
        self,
        agent_id: str,
        updates: dict[str, str | None],
        *,
        base_epoch: int | None = None,
        summary: str = "",
    ) -> tuple[bool, ConflictAssessment, BoardEvent]:
        """Atomic publish preflight: rejects stale publishes on modified paths instead of clobbering."""
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            ep = self._ensure_agent(conn, agent_id, now, base_epoch=base_epoch)
            cur_epoch = self.store.get_int(conn, "epoch")
            paths = sorted(updates.keys())
            assessment = self._assess_conflict_in_tx(conn, agent_id, paths, base_epoch=ep)

            if assessment.changed_since_base:
                blocked = self.store.get_int(conn, "blocked_publishes") + 1
                self.store.set_int(conn, "blocked_publishes", blocked)
                seq = self.store.append_event(
                    conn,
                    timestamp=now,
                    epoch=cur_epoch,
                    agent_id=agent_id,
                    kind="publish_blocked",
                    paths=tuple(paths),
                    summary=assessment.advice,
                    outcome="blocked_stale",
                    metadata={"base_epoch": ep, "changed": assessment.changed_since_base},
                )
                return (
                    False,
                    assessment,
                    BoardEvent(
                        seq=seq,
                        timestamp=now,
                        epoch=cur_epoch,
                        agent_id=agent_id,
                        kind="publish_blocked",
                        paths=tuple(paths),
                        summary=assessment.advice,
                        outcome="blocked_stale",
                        metadata={"base_epoch": ep, "changed": assessment.changed_since_base},
                    ),
                )

            new_epoch = cur_epoch + 1
            self.store.set_int(conn, "epoch", new_epoch)
            accepted = self.store.get_int(conn, "accepted_publishes") + 1
            self.store.set_int(conn, "accepted_publishes", accepted)

            for path, content in updates.items():
                surface = extract_file_surface(path, content)
                self._upsert_surface(conn, surface, author=agent_id, epoch=new_epoch, now=now)
                conn.execute("UPDATE file_state SET version_epoch = ? WHERE path = ?", (new_epoch, path))
                conn.execute("DELETE FROM active_edits WHERE agent_id = ? AND path = ?", (agent_id, path))

            conn.execute("UPDATE agents SET base_epoch = ?, last_seen = ? WHERE agent_id = ?", (new_epoch, now, agent_id))
            conn.execute(
                "INSERT INTO recent_merges(epoch, agent_id, paths_json, summary, at) VALUES (?, ?, ?, ?, ?)",
                (new_epoch, agent_id, json.dumps(paths), summary[:120], now),
            )
            conn.execute(
                "DELETE FROM recent_merges WHERE id NOT IN (SELECT id FROM recent_merges ORDER BY id DESC LIMIT ?)",
                (self._max_recent_merges,),
            )
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=new_epoch,
                agent_id=agent_id,
                kind="publish_ok",
                paths=tuple(paths),
                summary=summary[:160],
                outcome="published",
                metadata={"new_epoch": new_epoch},
            )
            clear = ConflictAssessment(
                risk="LOW",
                stale_base=False,
                current_epoch=new_epoch,
                base_epoch=new_epoch,
                overlapping_agents={},
                changed_since_base=[],
                advice=f"Published cleanly at epoch {new_epoch}.",
            )
            return (
                True,
                clear,
                BoardEvent(
                    seq=seq,
                    timestamp=now,
                    epoch=new_epoch,
                    agent_id=agent_id,
                    kind="publish_ok",
                    paths=tuple(paths),
                    summary=summary[:160],
                    outcome="published",
                    metadata={"new_epoch": new_epoch},
                ),
            )

    def _consume_alert_budget_in_tx(
        self,
        conn: Any,
        agent_id: str,
        alert_key: str,
        *,
        max_count: int = 2,
        now: float,
    ) -> bool:
        d_row = conn.execute(
            "SELECT count FROM delivered_alerts WHERE agent_id = ? AND alert_key = ?",
            (agent_id, alert_key),
        ).fetchone()
        d_cnt = int(d_row["count"]) if d_row else 0
        if d_cnt >= max_count:
            return False
        conn.execute(
            """
            INSERT INTO delivered_alerts(agent_id, alert_key, count, updated_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(agent_id, alert_key) DO UPDATE SET count = count + 1, updated_at = excluded.updated_at
            """,
            (agent_id, alert_key, now),
        )
        return True

    def consume_alert_budget(self, agent_id: str, alert_key: str, *, max_count: int = 2) -> bool:
        """Atomically check and increment per-agent alert delivery budget in `delivered_alerts`."""
        now = time.time()
        with self.store.tx() as conn:
            return self._consume_alert_budget_in_tx(conn, agent_id, alert_key, max_count=max_count, now=now)

    def format_footer(
        self,
        agent_id: str,
        *,
        focus_paths: list[str] | None = None,
        focus_symbols: list[str] | None = None,
        candidates: list[str] | None = None,
        silence_on_clean: bool = False,
        suppress_same_file_overlap: bool = False,
        max_lines: int = 6,
        max_chars: int = 750,
    ) -> str:
        """O(1) Causal Error Frontier footer (<=256 tokens at N=100; 0 tokens when `silence_on_clean=True` and clean)."""
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            agent_count = int(conn.execute("SELECT COUNT(*) AS c FROM agents").fetchone()["c"])
            focus = [p for p in (focus_paths or ()) if p]
            sym = focus_symbols[0] if focus_symbols else ""

            assessment = self._assess_conflict_in_tx(
                conn,
                agent_id,
                focus,
                symbol=sym,
                candidates=candidates,
            )

            causal_lines: list[str] = []
            claim_lines: dict[int, set[int]] = {}
            focus_set = set(focus)
            # Priority 0: Non-destructive Operator Datums (`authority='operator'`), emitted once ONLY on intersecting paths
            datum_scope = set(focus_set)
            for r in conn.execute("SELECT path FROM active_edits WHERE agent_id = ?", (agent_id,)).fetchall():
                datum_scope.add(str(r["path"]))
            for r in conn.execute("SELECT path FROM read_surface WHERE agent_id = ?", (agent_id,)).fetchall():
                datum_scope.add(str(r["path"]))
            if datum_scope:
                ph = ",".join("?" for _ in datum_scope)
                for sr in conn.execute(
                    f"SELECT DISTINCT d.path FROM sym_refs sr JOIN sym_defs d ON d.symbol = sr.symbol WHERE sr.path IN ({ph}) LIMIT 16",
                    list(datum_scope),
                ).fetchall():
                    datum_scope.add(str(sr["path"]))
                for datum in self._intersecting_operator_datums_in_tx(conn, datum_scope)[:2]:
                    d_key = f"op_datum:{datum['claim_id']}"
                    if not silence_on_clean or self._consume_alert_budget_in_tx(
                        conn, agent_id, d_key, max_count=1, now=now
                    ):
                        taint_tag = " [tainted]" if datum.get("tainted") else ""
                        claim_lines[len(causal_lines) + 1] = {datum["claim_id"]}
                        causal_lines.append(
                            f"- [Operator Datum{taint_tag}] {datum['topic']}: {datum['claim'][:140]}"
                        )
            # Priority 1: SSI rw-skew (disjoint-file API signature or behavioral contract breaks, with live cross-worktree delta!)
            # L3-4: Deliver each unchanged (path, symbol, sig_hash, contract_hash) version at most twice per agent to cut repeat token spam ~70%
            for skew in assessment.rw_skew[:2]:
                if suppress_same_file_overlap and skew.get("path") in focus_set:
                    continue
                alert_key = f"rw:{skew['path']}:{skew.get('symbol','')}:{skew.get('sig_hash', skew.get('new_api_hash',''))}:{skew.get('contract_hash','')}"
                if silence_on_clean and not self._consume_alert_budget_in_tx(
                    conn, agent_id, alert_key, max_count=2, now=now
                ):
                    continue
                sym_part = f"::{skew['symbol']}" if skew.get("symbol") else ""
                kind_part = skew.get("kind", "API")
                detail_parts: list[str] = []
                if skew.get("new_signature"):
                    detail_parts.append(skew["new_signature"])
                if skew.get("new_contract"):
                    detail_parts.append(skew["new_contract"])
                detail = f" -> {' | '.join(detail_parts)}" if detail_parts else "; re-read before editing."
                causal_lines.append(
                    f"- rw-skew (HIGH): {skew['path']}{sym_part} {kind_part} changed by {skew['by']} (epoch {skew['epoch']}){detail}"
                )
            # Priority 2: Direct overlap / stale base / committed peer branch collision (deduped at cap 1 per path+peer set)
            if not suppress_same_file_overlap and (assessment.changed_since_base or assessment.overlapping_agents):
                conflict_paths = sorted(set(assessment.changed_since_base) | set(assessment.overlapping_agents.keys()))
                conflict_peers = sorted({a for ps in assessment.overlapping_agents.values() for a in ps})
                c_key = f"conflict:{','.join(conflict_paths[:4])}:{','.join(conflict_peers[:4])}"
                if not silence_on_clean or self._consume_alert_budget_in_tx(
                    conn, agent_id, c_key, max_count=1, now=now
                ):
                    causal_lines.append(f"- Conflict risk ({assessment.risk}): {assessment.advice}")
            elif not suppress_same_file_overlap and assessment.committed_branch_peers:
                for bc in assessment.committed_branch_peers[:2]:
                    bc_key = f"bc:{bc['branch']}:{bc['path']}:{bc.get('head_sha', '')}"
                    if silence_on_clean and not self._consume_alert_budget_in_tx(
                        conn, agent_id, bc_key, max_count=1, now=now
                    ):
                        continue
                    causal_lines.append(
                        f"- Already committed on branch {bc['branch']} by {bc['agent_id']}: {bc['path']}; finish your feature, commit, then run `git merge {bc['branch']}` if needed."
                    )
            # Priority 3: Provenance disagreements (Surfacing Disagreement, 2611.22461)
            disagreed_topics: set[str] = set()
            for dis in assessment.disagreements[:2]:
                disagreed_topics.add(str(dis["topic"]))
                c_ids = ",".join(str(c["claim_id"]) for c in dis["claims"][:2])
                dis_key = f"dis:{dis['topic']}:{c_ids}"
                if silence_on_clean and not self._consume_alert_budget_in_tx(
                    conn, agent_id, dis_key, max_count=2, now=now
                ):
                    continue
                sides = " vs ".join(f"{c['agent_id']}: {c['claim'][:55]}" for c in dis["claims"][:2])
                claim_lines[len(causal_lines) + 1] = {c["claim_id"] for c in dis["claims"][:2]}
                causal_lines.append(f"- Disagreement on {dis['topic']}: {sides}")
            # Priority 3b: Passive single-peer claims touching caller's focused files (deduped once per claim_id)
            if focus:
                focus_set = set(focus)
                claim_rows = conn.execute(
                    """
                    SELECT claim_id, agent_id, topic, claim_text, paths_json
                    FROM claims
                    WHERE retracted_by = '' AND agent_id != ?
                    ORDER BY claim_id DESC LIMIT 32
                    """,
                    (agent_id,),
                ).fetchall()
                emitted_claims = 0
                for cr in claim_rows:
                    if emitted_claims >= 2:
                        break
                    topic_s = str(cr["topic"])
                    if topic_s in disagreed_topics:
                        continue
                    c_paths = json.loads(cr["paths_json"])
                    if topic_s not in focus_set and not (focus_set & set(c_paths)):
                        continue
                    alert_key = f"claim:{int(cr['claim_id'])}"
                    if silence_on_clean and not self._consume_alert_budget_in_tx(
                        conn, agent_id, alert_key, max_count=1, now=now
                    ):
                        continue
                    claim_lines[len(causal_lines) + 1] = {cr["claim_id"]}
                    causal_lines.append(f"- Peer note ({cr['agent_id']}, {topic_s}): {str(cr['claim_text'])[:110]}")
                    emitted_claims += 1
            # Priority 4: Causal test taints touching caller's target
            for taint in assessment.test_taints[:2]:
                t_key = f"taint:{taint['test_name']}:{taint['path']}:{taint['epoch']}"
                if silence_on_clean and not self._consume_alert_budget_in_tx(
                    conn, agent_id, t_key, max_count=2, now=now
                ):
                    continue
                causal_lines.append(
                    f"- Test taint: {taint['test_name']} failed ({taint['agent_id']}): {taint['summary'][:60]}"
                )
            # Priority 5: Packet ECN hotspot / stampede hint (only emit hot when a clear alternative exists!)
            if assessment.ecn and (assessment.ecn.get("hot") or assessment.ecn.get("slice_rank")):
                hot_items = assessment.ecn.get("hot") or {}
                clr = assessment.ecn.get("clear") or []
                if hot_items and clr:
                    hot_keys = ",".join(sorted(hot_items.keys())[:3])
                    hot_peers = ",".join(sorted({p for ps in hot_items.values() for p in ps})[:4])
                    if not silence_on_clean or self._consume_alert_budget_in_tx(
                        conn, agent_id, f"ecn_hot:{hot_keys}:{hot_peers}", max_count=1, now=now
                    ):
                        hot_str = ", ".join(
                            f"{t} ({len(peers) + 1})" for t, peers in sorted(hot_items.items())[:2]
                        )
                        clr_str = f" | clear: {', '.join(clr[:3])}"
                        causal_lines.append(f"- [ECN | hot: {hot_str}{clr_str}]")
                elif assessment.ecn.get("slice_rank") and clr:
                    slice_key = f"ecn_slice:{assessment.ecn['slice_rank']}:{','.join(clr[:3])}"
                    if not silence_on_clean or self._consume_alert_budget_in_tx(
                        conn, agent_id, slice_key, max_count=1, now=now
                    ):
                        causal_lines.append(
                            f"- [ECN | swarm slice {assessment.ecn['slice_rank']} to avoid duplicate work | pick first: {', '.join(clr[:3])}]"
                        )

            # Priority 6: Checkpoint merge-train integration drift on overlapping active/read paths (at most once per integration_head)
            int_head = self.store.get_str(conn, "integration_head")
            int_branch = self.store.get_str(conn, "integration_branch")
            if int_head and int_branch:
                ag_row = conn.execute("SELECT base_epoch, head_sha FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
                ag_base = int(ag_row["base_epoch"]) if ag_row else 0
                ag_head = str(ag_row["head_sha"] or "") if ag_row else ""
                if cur_epoch > ag_base and ag_head != int_head:
                    watched = set(focus_paths or ())
                    for r in conn.execute("SELECT path FROM active_edits WHERE agent_id = ?", (agent_id,)).fetchall():
                        watched.add(str(r["path"]))
                    for r in conn.execute("SELECT path FROM read_surface WHERE agent_id = ?", (agent_id,)).fetchall():
                        watched.add(str(r["path"]))
                    if watched:
                        recent_m = conn.execute(
                            "SELECT agent_id, paths_json FROM recent_merges WHERE epoch > ? AND agent_id != ? ORDER BY id DESC LIMIT 6",
                            (ag_base, agent_id),
                        ).fetchall()
                        overlap_paths: list[str] = []
                        for mr in recent_m:
                            for mp in json.loads(mr["paths_json"]):
                                if mp in watched and mp not in overlap_paths:
                                    overlap_paths.append(mp)
                        if overlap_paths:
                            d_key = f"train_drift:{int_head[:12]}:{','.join(sorted(overlap_paths)[:3])}"
                            if not silence_on_clean or self._consume_alert_budget_in_tx(
                                conn, agent_id, d_key, max_count=1, now=now
                            ):
                                causal_lines.append(
                                    f"- Integration drift: `{int_branch}` advanced to `{int_head[:8]}` on {', '.join(overlap_paths[:3])} — commit a checkpoint and sync when clean."
                                )

            if silence_on_clean and not causal_lines:
                return ""

            lines = [f"[Swarm Board | {agent_count} active | epoch {cur_epoch}]"]
            lines.extend(causal_lines)

            # Only when explicit footer requested (non-silent) and room remains, add latest merge / relevant peer
            if not silence_on_clean and len(lines) < max_lines:
                merge_row = conn.execute(
                    "SELECT epoch, agent_id, paths_json FROM recent_merges ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if merge_row is not None:
                    m_paths = json.loads(merge_row["paths_json"])
                    lines.append(
                        f"- Latest merge: epoch {merge_row['epoch']} by {merge_row['agent_id']} ({', '.join(m_paths[:3])})"
                    )
                if len(lines) < max_lines and not causal_lines:
                    # Show at most 2 most-recently-active peers (O(1) via SQL LIMIT, never O(N) full scan)
                    peers = conn.execute(
                        """
                        SELECT e.agent_id, e.path, e.symbol, a.last_test_status
                        FROM active_edits e
                        JOIN agents a ON a.agent_id = e.agent_id
                        WHERE e.agent_id != ?
                        ORDER BY e.updated_at DESC LIMIT 2
                        """,
                        (agent_id,),
                    ).fetchall()
                    for pr in peers:
                        if len(lines) >= max_lines:
                            break
                        loc = f"{pr['path']} ({pr['symbol']})" if pr["symbol"] else pr["path"]
                        t_part = f"; tests {pr['last_test_status']}" if pr["last_test_status"] else ""
                        lines.append(f"- {pr['agent_id']}: editing {loc}{t_part}")

            text = "\n".join(lines[:max_lines])
            if len(text) > max_chars:
                text = text[: max_chars - 3].rstrip() + "..."
            def delivered(index: int) -> bool:
                if index >= max_lines:
                    return False
                last_char = sum(len(line) + 1 for line in lines[:index]) + len(lines[index])
                return len(text) >= last_char and text[:last_char] == "\n".join(lines[:index + 1])

            self._record_claim_reads_in_tx(
                conn, agent_id,
                {claim_id for i, ids in claim_lines.items() if delivered(i) for claim_id in ids},
                source="format_footer",
            )
            return text

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            accepted = self.store.get_int(conn, "accepted_publishes")
            blocked = self.store.get_int(conn, "blocked_publishes")
            agent_rows = conn.execute("SELECT agent_id FROM agents ORDER BY agent_id").fetchall()
            agents = {r["agent_id"]: asdict(self._load_agent_snapshot(conn, r["agent_id"])) for r in agent_rows}
            fs_rows = conn.execute("SELECT path, version_epoch, last_author, api_hash FROM file_state ORDER BY path").fetchall()
            file_versions = {r["path"]: int(r["version_epoch"]) for r in fs_rows if int(r["version_epoch"]) > 0}
            file_last_author = {r["path"]: r["last_author"] for r in fs_rows if r["last_author"]}
            merges = [
                {
                    "epoch": int(r["epoch"]),
                    "agent_id": r["agent_id"],
                    "paths": json.loads(r["paths_json"]),
                    "summary": r["summary"],
                    "at": r["at"],
                }
                for r in conn.execute("SELECT * FROM recent_merges ORDER BY id ASC").fetchall()
            ]
            disagreements = self._find_disagreements_in_tx(conn)
            taints = [
                dict(r)
                for r in conn.execute("SELECT test_name, path, symbol, agent_id, epoch, summary FROM test_taints ORDER BY updated_at DESC LIMIT 8").fetchall()
            ]
            ev_count = int(conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"])
            return {
                "epoch": cur_epoch,
                "active_agents": len(agents),
                "accepted_publishes": accepted,
                "blocked_publishes": blocked,
                "logged_events": ev_count,
                "agents": agents,
                "file_versions": file_versions,
                "file_last_author": file_last_author,
                "recent_merges": merges,
                "disagreements": disagreements,
                "test_taints": taints,
                "integration_branch": self.store.get_str(conn, "integration_branch"),
                "integration_head": self.store.get_str(conn, "integration_head"),
                "guardrails": self._guardrail_status_in_tx(conn),
                "operator": self._operator_summary_in_tx(conn),
            }

    def _get_float_meta(self, conn: Any, key: str, default: float = 0.0) -> float:
        raw = self.store.get_str(conn, key)
        if not raw:
            return default
        try:
            return float(raw)
        except ValueError:
            return default

    def _ensure_guardrail_row(self, conn: Any, agent_id: str, now: float) -> Any:
        conn.execute(
            "INSERT OR IGNORE INTO agent_guardrails(agent_id, updated_at) VALUES (?, ?)",
            (agent_id, now),
        )
        return conn.execute("SELECT * FROM agent_guardrails WHERE agent_id = ?", (agent_id,)).fetchone()

    def _guardrail_status_in_tx(self, conn: Any, agent_id: str | None = None) -> dict[str, Any]:
        limits = {
            "max_agent_usd": self._get_float_meta(conn, "max_agent_usd", 0.0),
            "max_swarm_usd": self._get_float_meta(conn, "max_swarm_usd", 0.0),
            "max_turns_per_agent": self.store.get_int(conn, "max_turns_per_agent"),
            "max_consecutive_failures": self.store.get_int(conn, "max_consecutive_failures"),
        }
        swarm_paused = self.store.get_str(conn, "swarm_paused") == "1"
        swarm_pause_reason = self.store.get_str(conn, "swarm_pause_reason")
        row_sum = conn.execute("SELECT COALESCE(SUM(spent_usd), 0.0) AS total FROM agent_guardrails").fetchone()
        swarm_spent_usd = round(float(row_sum["total"]) if row_sum else 0.0, 6)
        if agent_id is not None:
            rows = conn.execute("SELECT * FROM agent_guardrails WHERE agent_id = ?", (agent_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM agent_guardrails ORDER BY agent_id").fetchall()
        agents = {
            str(r["agent_id"]): {
                "spent_usd": round(float(r["spent_usd"]), 6),
                "turns": int(r["turns"]),
                "consecutive_failures": int(r["consecutive_failures"]),
                "last_failure_sig": str(r["last_failure_sig"]),
                "paused": bool(r["paused"]) or swarm_paused,
                "agent_paused": bool(r["paused"]),
                "pause_reason": str(r["pause_reason"]) or (swarm_pause_reason if swarm_paused else ""),
            }
            for r in rows
        }
        if agent_id is not None and agent_id not in agents:
            agents[agent_id] = {
                "spent_usd": 0.0,
                "turns": 0,
                "consecutive_failures": 0,
                "last_failure_sig": "",
                "paused": swarm_paused,
                "agent_paused": False,
                "pause_reason": swarm_pause_reason if swarm_paused else "",
            }
        return {
            "swarm_spent_usd": swarm_spent_usd,
            "swarm_paused": swarm_paused,
            "swarm_pause_reason": swarm_pause_reason,
            "limits": limits,
            "agents": agents,
        }

    def configure_guardrails(
        self,
        *,
        max_agent_usd: float | None = None,
        max_swarm_usd: float | None = None,
        max_turns_per_agent: int | None = None,
        max_consecutive_failures: int | None = None,
    ) -> dict[str, Any]:
        """Persist per-agent and swarm LLM budget / thrash circuit-breaker caps in SQLite meta."""
        with self.store.tx() as conn:
            if max_agent_usd is not None:
                self.store.set_str(conn, "max_agent_usd", f"{max(0.0, float(max_agent_usd)):.6f}")
            if max_swarm_usd is not None:
                self.store.set_str(conn, "max_swarm_usd", f"{max(0.0, float(max_swarm_usd)):.6f}")
            if max_turns_per_agent is not None:
                self.store.set_int(conn, "max_turns_per_agent", max(0, int(max_turns_per_agent)))
            if max_consecutive_failures is not None:
                self.store.set_int(conn, "max_consecutive_failures", max(0, int(max_consecutive_failures)))
            return self._guardrail_status_in_tx(conn)

    def _record_outcome_in_tx(
        self,
        conn: Any,
        agent_id: str,
        *,
        success: bool,
        kind: str,
        paths: list[str] | tuple[str, ...],
        summary: str,
        now: float,
        cur_epoch: int,
    ) -> dict[str, Any]:
        row = self._ensure_guardrail_row(conn, agent_id, now)
        if success:
            conn.execute(
                "UPDATE agent_guardrails SET consecutive_failures = 0, last_failure_sig = '', updated_at = ? WHERE agent_id = ?",
                (now, agent_id),
            )
            return {"agent_id": agent_id, "consecutive_failures": 0, "paused": bool(row["paused"]), "pause_reason": str(row["pause_reason"])}

        new_streak = int(row["consecutive_failures"]) + 1
        sig = f"{kind}:{','.join(sorted(str(p) for p in paths[:4]))}"
        max_fail = self.store.get_int(conn, "max_consecutive_failures")
        paused = bool(row["paused"])
        pause_reason = str(row["pause_reason"])
        tripped_now = False
        if max_fail > 0 and new_streak >= max_fail and not paused:
            paused = True
            tripped_now = True
            pause_reason = f"thrash_circuit_breaker: {new_streak} consecutive {kind} failures ({summary[:100]})"
        conn.execute(
            """
            UPDATE agent_guardrails
            SET consecutive_failures = ?, last_failure_sig = ?, paused = ?, pause_reason = ?, updated_at = ?
            WHERE agent_id = ?
            """,
            (new_streak, sig[:200], 1 if paused else 0, pause_reason[:300], now, agent_id),
        )
        if tripped_now:
            self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="worker_paused",
                paths=tuple(str(p) for p in paths[:6]),
                summary=pause_reason[:240],
                outcome="paused",
                metadata={"consecutive_failures": new_streak, "kind": kind},
            )
        return {
            "agent_id": agent_id,
            "consecutive_failures": new_streak,
            "paused": paused,
            "tripped_now": tripped_now,
            "pause_reason": pause_reason,
        }

    def record_agent_usage(
        self,
        agent_id: str,
        *,
        cost_usd: float = 0.0,
        turns: int = 1,
    ) -> tuple[dict[str, Any], BoardEvent]:
        """Record LLM spend & turns for `agent_id`, tripping per-agent or swarm budget circuit breakers if exceeded."""
        now = time.time()
        delta_usd = max(0.0, float(cost_usd))
        delta_turns = max(0, int(turns))
        with self.store.tx() as conn:
            self._ensure_agent(conn, agent_id, now)
            row = self._ensure_guardrail_row(conn, agent_id, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            new_usd = float(row["spent_usd"]) + delta_usd
            new_turns = int(row["turns"]) + delta_turns
            paused = bool(row["paused"])
            pause_reason = str(row["pause_reason"])

            max_agent_usd = self._get_float_meta(conn, "max_agent_usd", 0.0)
            max_turns = self.store.get_int(conn, "max_turns_per_agent")
            max_swarm_usd = self._get_float_meta(conn, "max_swarm_usd", 0.0)

            if max_agent_usd > 0.0 and new_usd >= max_agent_usd and not paused:
                paused = True
                pause_reason = f"budget_circuit_breaker: agent spent ${new_usd:.4f} >= cap ${max_agent_usd:.4f}"
            elif max_turns > 0 and new_turns >= max_turns and not paused:
                paused = True
                pause_reason = f"turn_circuit_breaker: agent reached {new_turns} >= cap {max_turns} turns"

            conn.execute(
                """
                UPDATE agent_guardrails
                SET spent_usd = ?, turns = ?, paused = ?, pause_reason = ?, updated_at = ?
                WHERE agent_id = ?
                """,
                (new_usd, new_turns, 1 if paused else 0, pause_reason[:300], now, agent_id),
            )

            row_sum = conn.execute("SELECT COALESCE(SUM(spent_usd), 0.0) AS total FROM agent_guardrails").fetchone()
            swarm_spent = float(row_sum["total"]) if row_sum else new_usd
            swarm_paused = self.store.get_str(conn, "swarm_paused") == "1"
            swarm_pause_reason = self.store.get_str(conn, "swarm_pause_reason")
            if max_swarm_usd > 0.0 and swarm_spent >= max_swarm_usd and not swarm_paused:
                swarm_paused = True
                swarm_pause_reason = f"swarm_budget_circuit_breaker: swarm spent ${swarm_spent:.4f} >= cap ${max_swarm_usd:.4f}"
                self.store.set_str(conn, "swarm_paused", "1")
                self.store.set_str(conn, "swarm_pause_reason", swarm_pause_reason)

            eff_paused = paused or swarm_paused
            eff_reason = pause_reason or (swarm_pause_reason if swarm_paused else "")
            kind = "budget_tripped" if eff_paused else "usage"
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind=kind,
                summary=eff_reason or f"spent=${new_usd:.4f} turns={new_turns}",
                outcome="paused" if eff_paused else "ok",
                metadata={"cost_usd": delta_usd, "spent_usd": round(new_usd, 6), "turns": new_turns, "swarm_spent_usd": round(swarm_spent, 6)},
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind=kind,
                summary=eff_reason or f"spent=${new_usd:.4f} turns={new_turns}",
                outcome="paused" if eff_paused else "ok",
            )
            return {
                "agent_id": agent_id,
                "spent_usd": round(new_usd, 6),
                "turns": new_turns,
                "swarm_spent_usd": round(swarm_spent, 6),
                "paused": eff_paused,
                "swarm_paused": swarm_paused,
                "pause_reason": eff_reason,
            }, ev

    def get_guardrail_status(self, agent_id: str | None = None) -> dict[str, Any]:
        with self.store.tx() as conn:
            return self._guardrail_status_in_tx(conn, agent_id=agent_id)

    def resume_agent(self, agent_id: str) -> dict[str, Any]:
        """Clear a tripped thrash/budget pause for one agent (or `*` for the whole swarm)."""
        now = time.time()
        with self.store.tx() as conn:
            if agent_id == "*":
                self.store.set_str(conn, "swarm_paused", "0")
                self.store.set_str(conn, "swarm_pause_reason", "")
                conn.execute("UPDATE agent_guardrails SET paused = 0, consecutive_failures = 0, pause_reason = '', updated_at = ?", (now,))
            else:
                self._ensure_guardrail_row(conn, agent_id, now)
                conn.execute(
                    "UPDATE agent_guardrails SET paused = 0, consecutive_failures = 0, pause_reason = '', updated_at = ? WHERE agent_id = ?",
                    (now, agent_id),
                )
            return self._guardrail_status_in_tx(conn, agent_id=None if agent_id == "*" else agent_id)

    def set_integration_meta(self, branch: str, head_sha: str) -> None:
        with self.store.tx() as conn:
            self.store.set_str(conn, "integration_branch", branch)
            self.store.set_str(conn, "integration_head", head_sha)

    def enqueue_checkpoint(
        self,
        agent_id: str,
        branch: str,
        commit_sha: str,
        *,
        paths: list[str] | tuple[str, ...] = (),
        lane: str | None = None,
    ) -> tuple[dict[str, Any], BoardEvent]:
        """Idempotently enqueue a verified worker checkpoint commit onto the SQLite WAL merge train."""
        now = time.time()
        norm_paths = sorted({p.strip().lstrip("./") for p in paths if str(p).strip()})
        with self.store.tx() as conn:
            self.store.prune_expired(conn, now)
            self._ensure_agent(conn, agent_id, now)
            cur_epoch = self.store.get_int(conn, "epoch")
            g_status = self._guardrail_status_in_tx(conn, agent_id=agent_id)
            agent_g = g_status["agents"].get(agent_id, {})
            if agent_g.get("paused"):
                reason = str(agent_g.get("pause_reason") or "paused by circuit breaker")
                ev = BoardEvent(
                    seq=0,
                    timestamp=now,
                    epoch=cur_epoch,
                    agent_id=agent_id,
                    kind="checkpoint_blocked",
                    paths=tuple(norm_paths),
                    summary=reason[:200],
                    outcome="paused",
                )
                return {
                    "queued": False,
                    "paused": True,
                    "status": "paused",
                    "error": reason,
                    "branch": branch,
                    "commit_sha": commit_sha,
                }, ev
            existing = conn.execute(
                "SELECT id, status, result_sha, strategy, lane FROM merge_queue WHERE branch = ? AND commit_sha = ?",
                (branch, commit_sha),
            ).fetchone()
            if existing is not None:
                ev = BoardEvent(
                    seq=0,
                    timestamp=now,
                    epoch=cur_epoch,
                    agent_id=agent_id,
                    kind="checkpoint_queued",
                    paths=tuple(norm_paths),
                    summary=f"already {existing['status']}: {branch}@{commit_sha[:8]}",
                    outcome=str(existing["status"]),
                )
                return {
                    "id": int(existing["id"]),
                    "queued": False,
                    "status": str(existing["status"]),
                    "lane": str(existing["lane"] or "root"),
                    "branch": branch,
                    "commit_sha": commit_sha,
                    "result_sha": str(existing["result_sha"]),
                    "strategy": str(existing["strategy"]),
                }, ev
            eff_lane = (lane or "").strip() or self._resolve_lane_in_tx(conn, norm_paths)
            cur = conn.execute(
                """
                INSERT INTO merge_queue(agent_id, branch, commit_sha, paths_json, lane, status, enqueued_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (agent_id, branch, commit_sha, json.dumps(norm_paths), eff_lane, now, now),
            )
            qid = int(cur.lastrowid)
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="checkpoint_queued",
                paths=tuple(norm_paths),
                summary=f"{branch}@{commit_sha[:8]} [{eff_lane}] ({len(norm_paths)} files)",
                metadata={"queue_id": qid, "branch": branch, "commit_sha": commit_sha, "lane": eff_lane},
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind="checkpoint_queued",
                paths=tuple(norm_paths),
                summary=f"{branch}@{commit_sha[:8]} [{eff_lane}]",
            )
            return {
                "id": qid,
                "queued": True,
                "status": "queued",
                "lane": eff_lane,
                "branch": branch,
                "commit_sha": commit_sha,
                "paths": norm_paths,
            }, ev

    def claim_next_checkpoint(self, *, lane: str | None = None) -> dict[str, Any] | None:
        """Atomically claim the oldest queued checkpoint commit (`BEGIN IMMEDIATE`), optionally scoped to `lane`."""
        claimed = self.claim_checkpoint_batch(lane=lane, max_items=1)
        return claimed[0] if claimed else None

    def claim_checkpoint_batch(self, *, lane: str | None = None, max_items: int = 1) -> list[dict[str, Any]]:
        """Atomically claim up to `max_items` queued checkpoints sharing one lane (`BEGIN IMMEDIATE`)."""
        now = time.time()
        lim = max(1, int(max_items))
        with self.store.tx() as conn:
            if lane:
                rows = conn.execute(
                    "SELECT * FROM merge_queue WHERE status = 'queued' AND lane = ? ORDER BY id ASC LIMIT ?",
                    (lane, lim),
                ).fetchall()
            else:
                first = conn.execute(
                    "SELECT * FROM merge_queue WHERE status = 'queued' ORDER BY id ASC LIMIT 1"
                ).fetchone()
                if first is None:
                    return []
                target_lane = str(first["lane"] or "root")
                if target_lane == "barrier" or lim == 1:
                    rows = [first]
                else:
                    rows = conn.execute(
                        "SELECT * FROM merge_queue WHERE status = 'queued' AND lane = ? ORDER BY id ASC LIMIT ?",
                        (target_lane, lim),
                    ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                conn.execute(
                    "UPDATE merge_queue SET status = 'integrating', updated_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
                out.append(
                    {
                        "id": int(row["id"]),
                        "agent_id": str(row["agent_id"]),
                        "branch": str(row["branch"]),
                        "commit_sha": str(row["commit_sha"]),
                        "lane": str(row["lane"] or "root"),
                        "paths": json.loads(row["paths_json"]),
                        "enqueued_at": float(row["enqueued_at"]),
                    }
                )
            return out

    def requeue_checkpoints(self, queue_ids: list[int]) -> int:
        """Return claimed/integrating checkpoints back to `queued` (used during batch bisect)."""
        if not queue_ids:
            return 0
        now = time.time()
        with self.store.tx() as conn:
            ph = ",".join("?" for _ in queue_ids)
            cur = conn.execute(
                f"UPDATE merge_queue SET status = 'queued', updated_at = ? WHERE id IN ({ph})",
                [now, *[int(q) for q in queue_ids]],
            )
            return int(cur.rowcount)

    def find_checkpoint(self, branch: str, commit_sha: str) -> dict[str, Any] | None:
        with self.store.tx() as conn:
            row = conn.execute(
                "SELECT id FROM merge_queue WHERE branch = ? AND commit_sha = ?", (branch, commit_sha)
            ).fetchone()
        return self.get_checkpoint(int(row["id"])) if row is not None else None

    def get_checkpoint(self, queue_id: int) -> dict[str, Any] | None:
        with self.store.tx() as conn:
            row = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (int(queue_id),)).fetchone()
            if row is None:
                return None
            return {
                "id": int(row["id"]),
                "agent_id": str(row["agent_id"]),
                "branch": str(row["branch"]),
                "commit_sha": str(row["commit_sha"]),
                "lane": str(row["lane"] or "root"),
                "paths": json.loads(row["paths_json"]),
                "status": str(row["status"]),
                "result_sha": str(row["result_sha"]),
                "strategy": str(row["strategy"]),
                "error": str(row["error"]),
            }

    def finish_checkpoint(
        self,
        queue_id: int,
        *,
        status: str,
        result_sha: str = "",
        strategy: str = "",
        error: str = "",
        changed_paths: list[str] | tuple[str, ...] = (),
        file_contents: dict[str, str] | None = None,
        update_integration_head: bool = True,
        lane_head_name: str | None = None,
    ) -> tuple[dict[str, Any], BoardEvent]:
        """Finalize a claimed merge-train item; advances `epoch` and `integration_head` (or `lane_heads`) on `merged`."""
        now = time.time()
        norm_paths = sorted({p.strip().lstrip("./") for p in changed_paths if str(p).strip()})
        with self.store.tx() as conn:
            row = conn.execute("SELECT * FROM merge_queue WHERE id = ?", (int(queue_id),)).fetchone()
            if row is None:
                raise KeyError(f"merge_queue item {queue_id} not found")
            agent_id = str(row["agent_id"])
            branch = str(row["branch"])
            commit_sha = str(row["commit_sha"])
            lane_name = str(row["lane"] or "root")
            paths_eff = norm_paths or list(json.loads(row["paths_json"]))
            conn.execute(
                """
                UPDATE merge_queue
                SET status = ?, result_sha = ?, strategy = ?, error = ?, paths_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, result_sha, strategy, error[:1000], json.dumps(paths_eff), now, int(queue_id)),
            )
            cur_epoch = self.store.get_int(conn, "epoch")
            if status == "merged":
                cur_epoch += 1
                self.store.set_int(conn, "epoch", cur_epoch)
                if result_sha and update_integration_head:
                    self.store.set_str(conn, "integration_head", result_sha)
                if result_sha and lane_head_name:
                    heads = dict(json.loads(self.store.get_str(conn, "lane_heads_json") or "{}"))
                    heads[str(lane_head_name)] = result_sha
                    self.store.set_str(conn, "lane_heads_json", json.dumps(heads, sort_keys=True))
                self.store.set_int(conn, "accepted_publishes", self.store.get_int(conn, "accepted_publishes") + 1)
                conn.execute(
                    "INSERT INTO recent_merges(epoch, agent_id, paths_json, summary, at) VALUES (?, ?, ?, ?, ?)",
                    (cur_epoch, agent_id, json.dumps(paths_eff), f"train({strategy}): {branch}@{commit_sha[:8]}", now),
                )
                for p in paths_eff:
                    content = (file_contents or {}).get(p)
                    if content is not None:
                        surf = extract_file_surface(p, content)
                        self._upsert_surface(conn, surf, author=agent_id, epoch=cur_epoch, now=now)
                    else:
                        conn.execute(
                            """
                            INSERT INTO file_state(path, version_epoch, last_author, updated_at)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(path) DO UPDATE SET
                                version_epoch = excluded.version_epoch,
                                last_author = excluded.last_author,
                                updated_at = excluded.updated_at
                            """,
                            (p, cur_epoch, agent_id, now),
                        )
            elif status == "failed":
                self.store.set_int(conn, "blocked_publishes", self.store.get_int(conn, "blocked_publishes") + 1)

            guardrail_info: dict[str, Any] | None = None
            if status in ("merged", "failed"):
                guardrail_info = self._record_outcome_in_tx(
                    conn,
                    agent_id,
                    success=(status == "merged"),
                    kind="merge_train",
                    paths=paths_eff,
                    summary=error[:120] or f"{branch}@{commit_sha[:8]}",
                    now=now,
                    cur_epoch=cur_epoch,
                )

            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind=f"checkpoint_{status}",
                paths=tuple(paths_eff),
                summary=f"{branch}@{commit_sha[:8]} via {strategy or status}" + (f": {error[:100]}" if error else ""),
                outcome=status,
                metadata={"queue_id": int(queue_id), "result_sha": result_sha, "strategy": strategy, "guardrail": guardrail_info or {}},
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id=agent_id,
                kind=f"checkpoint_{status}",
                paths=tuple(paths_eff),
                summary=f"{branch}@{commit_sha[:8]} ({status})",
                outcome=status,
            )
            out_dict: dict[str, Any] = {
                "id": int(queue_id),
                "agent_id": agent_id,
                "branch": branch,
                "commit_sha": commit_sha,
                "lane": lane_name,
                "status": status,
                "result_sha": result_sha,
                "strategy": strategy,
                "error": error[:500],
                "epoch": cur_epoch,
                "paths": paths_eff,
            }
            if guardrail_info is not None:
                out_dict["guardrail"] = guardrail_info
            return out_dict, ev

    def get_integration_state(self, *, limit: int = 20) -> dict[str, Any]:
        with self.store.tx() as conn:
            counts = {
                str(r["status"]): int(r["c"])
                for r in conn.execute("SELECT status, COUNT(*) AS c FROM merge_queue GROUP BY status").fetchall()
            }
            lane_counts = {
                str(r["lane"] or "root"): int(r["c"])
                for r in conn.execute(
                    "SELECT lane, COUNT(*) AS c FROM merge_queue WHERE status = 'queued' GROUP BY lane"
                ).fetchall()
            }
            recent = [
                {
                    "id": int(r["id"]),
                    "agent_id": str(r["agent_id"]),
                    "branch": str(r["branch"]),
                    "commit_sha": str(r["commit_sha"]),
                    "lane": str(r["lane"] or "root"),
                    "paths": json.loads(r["paths_json"]),
                    "status": str(r["status"]),
                    "result_sha": str(r["result_sha"]),
                    "strategy": str(r["strategy"]),
                    "error": str(r["error"]),
                }
                for r in conn.execute("SELECT * FROM merge_queue ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            ]
            latest_rows = conn.execute(
                "SELECT agent_id, status FROM merge_queue WHERE id IN (SELECT MAX(id) FROM merge_queue GROUP BY agent_id)"
            ).fetchall()
            latest_by_agent = {
                str(r["agent_id"]): str(r["status"])
                for r in latest_rows
                if str(r["agent_id"] or "").strip()
            }
            ever_failed_agents = {
                str(r["agent_id"])
                for r in conn.execute("SELECT DISTINCT agent_id FROM merge_queue WHERE status = 'failed'").fetchall()
                if str(r["agent_id"] or "").strip()
            }
            unresolved_failed_agents = sorted(
                aid for aid, st in latest_by_agent.items() if st == "failed"
            )
            recovered_failed_agents = sorted(
                aid for aid in ever_failed_agents if latest_by_agent.get(aid) in ("merged", "skipped")
            )
            return {
                "integration_branch": self.store.get_str(conn, "integration_branch"),
                "integration_head": self.store.get_str(conn, "integration_head"),
                "epoch": self.store.get_int(conn, "epoch"),
                "queued": counts.get("queued", 0),
                "integrating": counts.get("integrating", 0),
                "merged": counts.get("merged", 0),
                "failed": counts.get("failed", 0),
                "unresolved_failed": len(unresolved_failed_agents),
                "unresolved_failed_agents": unresolved_failed_agents,
                "recovered_failed": len(recovered_failed_agents),
                "recovered_failed_agents": recovered_failed_agents,
                "skipped": counts.get("skipped", 0),
                "tombstoned": counts.get("tombstoned", 0),
                "queued_by_lane": lane_counts,
                "lane_prefixes": json.loads(self.store.get_str(conn, "lane_prefixes_json") or "[]"),
                "lane_heads": json.loads(self.store.get_str(conn, "lane_heads_json") or "{}"),
                "sync_damper": self._sync_damper_in_tx(conn),
                "recent_items": recent,
            }

    # --- Operator Control Pack: Tombstones, Sync Damper, Rules (Seal/Contract Pin), Lanes ---

    def _sync_damper_in_tx(self, conn: Any) -> dict[str, Any]:
        raw_t = self.store.get_str(conn, "train_triggers_json")
        try:
            triggers = json.loads(raw_t) if raw_t else {}
        except Exception:
            triggers = {}
        return {
            "held": bool(self.store.get_int(conn, "train_hold_sync")),
            "reason": self.store.get_str(conn, "train_hold_reason"),
            "reject_streak": self.store.get_int(conn, "train_reject_streak"),
            "triggers": {
                "hold_on_llm_resolver": bool(triggers.get("hold_on_llm_resolver", False)),
                "hold_on_paths": list(triggers.get("hold_on_paths") or []),
                "hold_on_reject_streak": int(triggers.get("hold_on_reject_streak") or 0),
            },
        }

    def _operator_summary_in_tx(self, conn: Any) -> dict[str, Any]:
        tombstones = [
            dict(r)
            for r in conn.execute(
                "SELECT id, queue_id, result_sha, revert_sha, patch_id, invariant_cmd, reason, created_at FROM tombstones ORDER BY id DESC LIMIT 12"
            ).fetchall()
        ]
        rules = [
            dict(r)
            for r in conn.execute(
                "SELECT id, kind, pattern, symbol, pinned_sig_hash, pinned_contract_hash, reason, deny_count, created_at FROM operator_rules ORDER BY id DESC LIMIT 24"
            ).fetchall()
        ]
        datums = [
            {
                "claim_id": int(r["claim_id"]),
                "topic": str(r["topic"]),
                "claim": str(r["claim_text"]),
                "paths": json.loads(r["paths_json"]),
                "epoch": int(r["epoch"]),
            }
            for r in conn.execute(
                "SELECT claim_id, topic, claim_text, paths_json, epoch FROM claims WHERE retracted_by = '' AND authority = 'operator' ORDER BY claim_id DESC LIMIT 12"
            ).fetchall()
        ]
        lane_counts = {
            str(r["lane"] or "root"): int(r["c"])
            for r in conn.execute(
                "SELECT lane, COUNT(*) AS c FROM merge_queue WHERE status = 'queued' GROUP BY lane"
            ).fetchall()
        }
        return {
            "sync_damper": self._sync_damper_in_tx(conn),
            "tombstones": tombstones,
            "rules": rules,
            "datums": datums,
            "queued_by_lane": lane_counts,
            "lane_heads": json.loads(self.store.get_str(conn, "lane_heads_json") or "{}"),
        }

    def configure_sync_triggers(
        self,
        *,
        hold_on_llm_resolver: bool | None = None,
        hold_on_paths: list[str] | tuple[str, ...] | None = None,
        hold_on_reject_streak: int | None = None,
    ) -> dict[str, Any]:
        with self.store.tx() as conn:
            cur = self._sync_damper_in_tx(conn)["triggers"]
            if hold_on_llm_resolver is not None:
                cur["hold_on_llm_resolver"] = bool(hold_on_llm_resolver)
            if hold_on_paths is not None:
                cur["hold_on_paths"] = [str(p).strip().lstrip("./") for p in hold_on_paths if str(p).strip()]
            if hold_on_reject_streak is not None:
                cur["hold_on_reject_streak"] = max(0, int(hold_on_reject_streak))
            self.store.set_str(conn, "train_triggers_json", json.dumps(cur, sort_keys=True))
            return self._sync_damper_in_tx(conn)

    def set_sync_hold(self, held: bool, *, reason: str = "") -> tuple[dict[str, Any], BoardEvent]:
        now = time.time()
        with self.store.tx() as conn:
            cur_epoch = self.store.get_int(conn, "epoch")
            self.store.set_int(conn, "train_hold_sync", 1 if held else 0)
            self.store.set_str(conn, "train_hold_reason", reason[:240] if held else "")
            if not held:
                self.store.set_int(conn, "train_reject_streak", 0)
            state = self._sync_damper_in_tx(conn)
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id="operator",
                kind="sync_damper_hold" if held else "sync_damper_release",
                summary=reason[:200] if held else "sync hold released",
                outcome="held" if held else "released",
                metadata=state,
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id="operator",
                kind="sync_damper_hold" if held else "sync_damper_release",
                summary=reason[:200] if held else "sync hold released",
                outcome="held" if held else "released",
            )
            return state, ev

    def get_sync_damper_state(self) -> dict[str, Any]:
        with self.store.tx() as conn:
            return self._sync_damper_in_tx(conn)

    def evaluate_sync_triggers(
        self,
        *,
        queue_id: int,
        status: str,
        used_llm_resolver: bool = False,
        changed_paths: list[str] | tuple[str, ...] = (),
    ) -> tuple[dict[str, Any], BoardEvent | None]:
        """Evaluate armed Oscilloscope Sync Damper triggers after a checkpoint attempt."""
        now = time.time()
        with self.store.tx() as conn:
            damper = self._sync_damper_in_tx(conn)
            triggers = damper["triggers"]
            streak = self.store.get_int(conn, "train_reject_streak")
            if status == "failed":
                streak += 1
            elif status == "merged":
                streak = 0
            self.store.set_int(conn, "train_reject_streak", streak)

            reasons: list[str] = []
            if status == "merged" and used_llm_resolver and triggers.get("hold_on_llm_resolver"):
                reasons.append(f"llm_resolver used on checkpoint #{queue_id}")
            if status == "merged" and triggers.get("hold_on_paths"):
                matched = [
                    p
                    for p in changed_paths
                    if any(_path_matches_pattern(p, pat) for pat in triggers["hold_on_paths"])
                ]
                if matched:
                    reasons.append(f"protected path touched on #{queue_id}: {', '.join(matched[:3])}")
            limit_streak = int(triggers.get("hold_on_reject_streak") or 0)
            if limit_streak > 0 and streak >= limit_streak:
                reasons.append(f"reject streak reached {streak}/{limit_streak} at #{queue_id}")

            if reasons and not damper["held"]:
                hold_reason = "; ".join(reasons)[:240]
                self.store.set_int(conn, "train_hold_sync", 1)
                self.store.set_str(conn, "train_hold_reason", hold_reason)
                cur_epoch = self.store.get_int(conn, "epoch")
                state = self._sync_damper_in_tx(conn)
                seq = self.store.append_event(
                    conn,
                    timestamp=now,
                    epoch=cur_epoch,
                    agent_id="operator",
                    kind="sync_damper_triggered",
                    paths=tuple(changed_paths[:8]),
                    summary=hold_reason,
                    outcome="held",
                    metadata={"queue_id": int(queue_id), "reasons": reasons},
                )
                return state, BoardEvent(
                    seq=seq,
                    timestamp=now,
                    epoch=cur_epoch,
                    agent_id="operator",
                    kind="sync_damper_triggered",
                    paths=tuple(changed_paths[:8]),
                    summary=hold_reason,
                    outcome="held",
                )
            return self._sync_damper_in_tx(conn), None

    def record_tombstone(
        self,
        queue_id: int,
        *,
        result_sha: str,
        revert_sha: str,
        patch_id: str = "",
        invariant_cmd: str = "",
        reason: str = "",
        reverted_paths: list[str] | tuple[str, ...] = (),
    ) -> tuple[dict[str, Any], BoardEvent]:
        """Record a monotonic checkpoint tombstone, advancing epoch/integration_head and clearing stale seen hashes."""
        now = time.time()
        norm_paths = sorted({p.strip().lstrip("./") for p in reverted_paths if str(p).strip()})
        with self.store.tx() as conn:
            cur_epoch = self.store.get_int(conn, "epoch") + 1
            self.store.set_int(conn, "epoch", cur_epoch)
            if revert_sha:
                self.store.set_str(conn, "integration_head", revert_sha)
            conn.execute(
                "UPDATE merge_queue SET status = 'tombstoned', error = ?, updated_at = ? WHERE id = ?",
                (reason[:500] or "tombstoned by operator", now, int(queue_id)),
            )
            cur = conn.execute(
                """
                INSERT INTO tombstones(queue_id, result_sha, revert_sha, patch_id, invariant_cmd, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(queue_id),
                    result_sha,
                    revert_sha,
                    patch_id.strip(),
                    invariant_cmd.strip(),
                    reason[:300],
                    now,
                ),
            )
            tid = int(cur.lastrowid)
            if norm_paths:
                ph = ",".join("?" for _ in norm_paths)
                conn.execute(f"DELETE FROM seen_peer_hashes WHERE path IN ({ph})", norm_paths)
                conn.execute(
                    "INSERT INTO recent_merges(epoch, agent_id, paths_json, summary, at) VALUES (?, 'operator', ?, ?, ?)",
                    (cur_epoch, json.dumps(norm_paths), f"tombstone #{queue_id}: {reason[:100]}", now),
                )
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id="operator",
                kind="checkpoint_tombstoned",
                paths=tuple(norm_paths),
                summary=f"tombstone #{queue_id} ({result_sha[:8]} -> {revert_sha[:8]}): {reason[:100]}",
                outcome="tombstoned",
                metadata={
                    "tombstone_id": tid,
                    "queue_id": int(queue_id),
                    "result_sha": result_sha,
                    "revert_sha": revert_sha,
                    "patch_id": patch_id.strip(),
                    "invariant_cmd": invariant_cmd.strip(),
                },
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id="operator",
                kind="checkpoint_tombstoned",
                paths=tuple(norm_paths),
                summary=f"tombstone #{queue_id}",
                outcome="tombstoned",
            )
            return {
                "id": tid,
                "queue_id": int(queue_id),
                "result_sha": result_sha,
                "revert_sha": revert_sha,
                "patch_id": patch_id.strip(),
                "invariant_cmd": invariant_cmd.strip(),
                "reason": reason[:300],
                "epoch": cur_epoch,
                "reverted_paths": norm_paths,
            }, ev

    def list_tombstones(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.store.tx() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT id, queue_id, result_sha, revert_sha, patch_id, invariant_cmd, reason, created_at FROM tombstones ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            ]

    def find_tombstone_by_patch_id(self, patch_id: str) -> dict[str, Any] | None:
        pid = patch_id.strip()
        if not pid:
            return None
        with self.store.tx() as conn:
            row = conn.execute(
                "SELECT id, queue_id, result_sha, revert_sha, patch_id, invariant_cmd, reason, created_at FROM tombstones WHERE patch_id = ? LIMIT 1",
                (pid,),
            ).fetchone()
            return dict(row) if row is not None else None

    def add_operator_rule(
        self,
        kind: str,
        pattern: str,
        *,
        symbol: str = "",
        pinned_sig_hash: str = "",
        pinned_contract_hash: str = "",
        reason: str = "",
    ) -> tuple[dict[str, Any], BoardEvent]:
        clean_kind = kind.strip().lower()
        if clean_kind not in ("seal_test", "pin_contract"):
            raise ValueError(f"Unsupported operator rule kind: {kind!r} (expected 'seal_test' or 'pin_contract')")
        clean_pat = pattern.strip().lstrip("./")
        if not clean_pat:
            raise ValueError("pattern must be non-empty")
        now = time.time()
        with self.store.tx() as conn:
            cur_epoch = self.store.get_int(conn, "epoch")
            cur = conn.execute(
                """
                INSERT INTO operator_rules(kind, pattern, symbol, pinned_sig_hash, pinned_contract_hash, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_kind,
                    clean_pat,
                    symbol.strip(),
                    pinned_sig_hash.strip(),
                    pinned_contract_hash.strip(),
                    reason[:240],
                    now,
                ),
            )
            rid = int(cur.lastrowid)
            seq = self.store.append_event(
                conn,
                timestamp=now,
                epoch=cur_epoch,
                agent_id="operator",
                kind=f"operator_{clean_kind}",
                paths=(clean_pat,),
                summary=f"{clean_kind} {clean_pat}" + (f"::{symbol}" if symbol else "") + (f" ({reason[:80]})" if reason else ""),
                metadata={"rule_id": rid, "kind": clean_kind, "pattern": clean_pat, "symbol": symbol.strip()},
            )
            ev = BoardEvent(
                seq=seq,
                timestamp=now,
                epoch=cur_epoch,
                agent_id="operator",
                kind=f"operator_{clean_kind}",
                paths=(clean_pat,),
                summary=f"{clean_kind} {clean_pat}",
            )
            return {
                "id": rid,
                "kind": clean_kind,
                "pattern": clean_pat,
                "symbol": symbol.strip(),
                "pinned_sig_hash": pinned_sig_hash.strip(),
                "pinned_contract_hash": pinned_contract_hash.strip(),
                "reason": reason[:240],
                "deny_count": 0,
            }, ev

    def remove_operator_rule(self, rule_id: int) -> bool:
        with self.store.tx() as conn:
            cur = conn.execute("DELETE FROM operator_rules WHERE id = ?", (int(rule_id),))
            return cur.rowcount > 0

    def list_operator_rules(self, *, kind: str | None = None) -> list[dict[str, Any]]:
        with self.store.tx() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT id, kind, pattern, symbol, pinned_sig_hash, pinned_contract_hash, reason, deny_count, created_at FROM operator_rules WHERE kind = ? ORDER BY id ASC",
                    (kind.strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, kind, pattern, symbol, pinned_sig_hash, pinned_contract_hash, reason, deny_count, created_at FROM operator_rules ORDER BY id ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def match_sealed_path(self, path: str, *, record_deny: bool = False) -> dict[str, Any] | None:
        """Return the matching `seal_test` operator rule if `path` is sealed (optionally incrementing `deny_count`)."""
        norm = path.strip().lstrip("./")
        if not norm:
            return None
        with self.store.tx() as conn:
            rows = conn.execute(
                "SELECT id, kind, pattern, symbol, reason, deny_count FROM operator_rules WHERE kind = 'seal_test' ORDER BY id ASC"
            ).fetchall()
            for r in rows:
                if _path_matches_pattern(norm, str(r["pattern"])):
                    rule = dict(r)
                    if record_deny:
                        conn.execute(
                            "UPDATE operator_rules SET deny_count = deny_count + 1 WHERE id = ?",
                            (int(r["id"]),),
                        )
                        rule["deny_count"] = int(r["deny_count"]) + 1
                    return rule
            return None

    def configure_lanes(self, prefixes: list[str] | tuple[str, ...]) -> list[str]:
        """Configure top-level path prefixes that map commits to parallel merge-train lanes."""
        norm = sorted({str(p).strip().lstrip("./").rstrip("/") for p in prefixes if str(p).strip()})
        with self.store.tx() as conn:
            self.store.set_str(conn, "lane_prefixes_json", json.dumps(norm))
        return norm

    def get_lane_prefixes(self) -> list[str]:
        with self.store.tx() as conn:
            return list(json.loads(self.store.get_str(conn, "lane_prefixes_json") or "[]"))

    def _resolve_lane_in_tx(self, conn: Any, paths: list[str]) -> str:
        prefixes = list(json.loads(self.store.get_str(conn, "lane_prefixes_json") or "[]"))
        if not prefixes or not paths:
            return "root"
        matched_lanes: set[str] = set()
        for p in paths:
            norm = p.strip().lstrip("./")
            lane_hit = "root"
            for pref in prefixes:
                if norm == pref or norm.startswith(pref + "/"):
                    lane_hit = pref.replace("/", "_")
                    break
            matched_lanes.add(lane_hit)
        if len(matched_lanes) >= 2:
            return "barrier"
        return next(iter(matched_lanes))

    def resolve_lane(self, paths: list[str] | tuple[str, ...]) -> str:
        with self.store.tx() as conn:
            return self._resolve_lane_in_tx(conn, [str(p) for p in paths])

    def get_lane_heads(self) -> dict[str, str]:
        with self.store.tx() as conn:
            return dict(json.loads(self.store.get_str(conn, "lane_heads_json") or "{}"))

    def set_lane_head(self, lane: str, head_sha: str) -> dict[str, str]:
        with self.store.tx() as conn:
            heads = dict(json.loads(self.store.get_str(conn, "lane_heads_json") or "{}"))
            heads[str(lane)] = str(head_sha)
            self.store.set_str(conn, "lane_heads_json", json.dumps(heads, sort_keys=True))
            return heads


class ShadowNeuralBoard:
    """Wraps `DeterministicBoard` with JSONL trace logging + optional cloud neural oracle.

    In v0, every event is persisted in SQLite and optionally mirrored to `trace_path`
    (feeding Track 1 T4 work-trace training). When `oracle_url` is configured (v1),
    writes stream to the 1-GPU `cloud_board_server.py` and `briefing()` fetches a
    20-80 token neural briefing.
    """

    def __init__(
        self,
        *,
        board_id: str = "default",
        db_path: Path | str | None = None,
        ttl_seconds: float = 300.0,
        trace_path: Path | None = None,
        oracle_url: str | None = None,
        oracle_token: str | None = None,
        oracle_timeout_s: float = 1.5,
    ) -> None:
        self.board_id = board_id
        self.deterministic = DeterministicBoard(db_path=db_path, ttl_seconds=ttl_seconds)
        self.trace_path = Path(trace_path) if trace_path is not None else None
        self.oracle_url = oracle_url.rstrip("/") if oracle_url else None
        self.oracle_token = oracle_token
        self.oracle_timeout_s = float(oracle_timeout_s)
        self._trace_lock = threading.Lock()
        self.logged_events: int = 0

    def close(self) -> None:
        self.deterministic.close()

    def _emit(self, event: BoardEvent) -> None:
        record = {"board_id": self.board_id, **asdict(event)}
        if self.trace_path is not None:
            with self._trace_lock:
                self.trace_path.parent.mkdir(parents=True, exist_ok=True)
                with self.trace_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, sort_keys=True) + "\n")
                self.logged_events += 1
        else:
            self.logged_events += 1
        if self.oracle_url:
            self._post_oracle("/write", record)

    def _post_oracle(self, route: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not self.oracle_url:
            return None
        headers = {"Content-Type": "application/json"}
        if self.oracle_token:
            headers["Authorization"] = f"Bearer {self.oracle_token}"
        req = urlrequest.Request(
            f"{self.oracle_url}{route}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urlrequest.urlopen(req, timeout=self.oracle_timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def join(
        self,
        agent_id: str,
        *,
        role: str = "worker",
        base_epoch: int | None = None,
        worktree: str = "",
        branch: str = "",
        head_sha: str = "",
    ) -> AgentSnapshot:
        snap, ev = self.deterministic.join(
            agent_id,
            role=role,
            base_epoch=base_epoch,
            worktree=worktree,
            branch=branch,
            head_sha=head_sha,
        )
        self._emit(ev)
        return snap

    def update_agent_git(
        self,
        agent_id: str,
        *,
        worktree: str = "",
        branch: str = "",
        head_sha: str = "",
    ) -> AgentSnapshot:
        snap, ev = self.deterministic.update_agent_git(
            agent_id,
            worktree=worktree,
            branch=branch,
            head_sha=head_sha,
        )
        if ev is not None:
            self._emit(ev)
        return snap

    def release_agent(
        self, agent_id: str, *, paths: list[str] | None = None, reason: str = "session_end",
        committed_paths: list[str] | None = None,
    ) -> None:
        ev = self.deterministic.release_agent(agent_id, paths=paths, reason=reason, committed_paths=committed_paths)
        self._emit(ev)

    def sync_base_epoch(self, agent_id: str, epoch: int | None = None, *, head_sha: str = "") -> int:
        return self.deterministic.sync_base_epoch(agent_id, epoch, head_sha=head_sha)

    def consume_alert_budget(self, agent_id: str, alert_key: str, *, max_count: int = 2) -> bool:
        return self.deterministic.consume_alert_budget(agent_id, alert_key, max_count=max_count)

    def record_read(
        self,
        agent_id: str,
        path: str,
        *,
        content: str | None = None,
        candidates: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ecn, ev = self.deterministic.record_read(
            agent_id, path, content=content, candidates=candidates, metadata=metadata,
        )
        self._emit(ev)
        return ecn

    def preflight_edit(
        self,
        agent_id: str,
        path: str,
        *,
        symbol: str = "",
        start_line: int = 0,
        end_line: int = 0,
        base_epoch: int | None = None,
    ) -> ConflictAssessment:
        return self.deterministic.preflight_edit(
            agent_id,
            path,
            symbol=symbol,
            start_line=start_line,
            end_line=end_line,
            base_epoch=base_epoch,
        )

    def record_edit(
        self,
        agent_id: str,
        path: str,
        *,
        symbol: str = "",
        summary: str = "",
        base_epoch: int | None = None,
        start_line: int = 0,
        end_line: int = 0,
        content: str | None = None,
        commit_claim: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> ConflictAssessment:
        assessment, ev = self.deterministic.record_edit(
            agent_id,
            path,
            symbol=symbol,
            summary=summary,
            base_epoch=base_epoch,
            start_line=start_line,
            end_line=end_line,
            content=content,
            commit_claim=commit_claim,
            metadata=metadata,
        )
        self._emit(ev)
        return assessment

    def record_test(
        self,
        agent_id: str,
        *,
        passed: bool,
        summary: str = "",
        paths: list[str] | None = None,
        output: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        info, ev = self.deterministic.record_test(
            agent_id,
            passed=passed,
            summary=summary,
            paths=paths,
            output=output,
            metadata=metadata,
        )
        self._emit(ev)
        return info

    def record_claim(
        self,
        agent_id: str,
        topic: str,
        claim_text: str,
        *,
        paths: list[str] | None = None,
        evidence: str = "",
        metadata: dict[str, Any] | None = None,
        predicate_key: str = "",
        deliver_conflicts: bool = False,
    ) -> dict[str, Any]:
        res, ev = self.deterministic.record_claim(
            agent_id,
            topic,
            claim_text,
            paths=paths,
            evidence=evidence,
            metadata=metadata,
            predicate_key=predicate_key,
            deliver_conflicts=deliver_conflicts,
        )
        self._emit(ev)
        return res

    def retract_claim(self, agent_id: str, claim_id: int, *, reason: str = "") -> bool:
        ok, ev = self.deterministic.retract_claim(agent_id, claim_id, reason=reason)
        self._emit(ev)
        return ok

    def query_claims(
        self,
        *,
        topic: str = "",
        paths: list[str] | None = None,
        query: str = "",
        limit: int = 12,
        agent_id: str = "",
    ) -> dict[str, Any]:
        return self.deterministic.query_claims(topic=topic, paths=paths, query=query, limit=limit, agent_id=agent_id)

    def try_publish(
        self,
        agent_id: str,
        updates: dict[str, str | None],
        *,
        base_epoch: int | None = None,
        summary: str = "",
    ) -> tuple[bool, ConflictAssessment]:
        ok, assessment, ev = self.deterministic.try_publish(
            agent_id,
            updates,
            base_epoch=base_epoch,
            summary=summary,
        )
        self._emit(ev)
        return ok, assessment

    def briefing(
        self,
        agent_id: str,
        *,
        query: str = "",
        focus_paths: list[str] | None = None,
        focus_symbols: list[str] | None = None,
        candidates: list[str] | None = None,
        silence_on_clean: bool = False,
        suppress_same_file_overlap: bool = False,
        kind: str = "",
        query_mode: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> str:
        metadata = metadata or {}
        if focus_paths is None:
            focus_paths = metadata.get("focus_paths") or metadata.get("paths")
        if focus_symbols is None:
            focus_symbols = metadata.get("focus_symbols") or metadata.get("symbols")
        footer = self.deterministic.format_footer(
            agent_id,
            focus_paths=focus_paths,
            focus_symbols=focus_symbols,
            candidates=candidates,
            silence_on_clean=silence_on_clean,
            suppress_same_file_overlap=suppress_same_file_overlap,
        )
        if self.oracle_url:
            res = self._post_oracle(
                "/briefing",
                {
                    "board_id": self.board_id, "agent_id": agent_id, "query": query,
                    "focus_paths": focus_paths or [], "focus_symbols": focus_symbols or [],
                    "kind": kind or metadata.get("kind", ""), "query_mode": query_mode or metadata.get("query_mode", ""),
                },
            )
            if res and res.get("fired") != 0 and res.get("briefing"):
                if footer:
                    return f"{footer}\n- Neural oracle: {res['briefing']}"
                return f"[Swarm Neural Oracle]\n- {res['briefing']}"
        return footer

    def snapshot(self) -> dict[str, Any]:
        snap = self.deterministic.snapshot()
        snap["board_id"] = self.board_id
        snap["logged_events"] = max(self.logged_events, snap.get("logged_events", 0))
        snap["oracle_attached"] = bool(self.oracle_url)
        return snap

    def enqueue_checkpoint(
        self,
        agent_id: str,
        branch: str,
        commit_sha: str,
        *,
        paths: list[str] | tuple[str, ...] = (),
        lane: str | None = None,
    ) -> dict[str, Any]:
        res, ev = self.deterministic.enqueue_checkpoint(agent_id, branch, commit_sha, paths=paths, lane=lane)
        if ev.seq:
            self._emit(ev)
        return res

    def find_checkpoint(self, branch: str, commit_sha: str) -> dict[str, Any] | None:
        return self.deterministic.find_checkpoint(branch, commit_sha)

    def finish_checkpoint(
        self,
        queue_id: int,
        *,
        status: str,
        result_sha: str = "",
        strategy: str = "",
        error: str = "",
        changed_paths: list[str] | tuple[str, ...] = (),
        file_contents: dict[str, str] | None = None,
        update_integration_head: bool = True,
        lane_head_name: str | None = None,
    ) -> dict[str, Any]:
        res, ev = self.deterministic.finish_checkpoint(
            queue_id,
            status=status,
            result_sha=result_sha,
            strategy=strategy,
            error=error,
            changed_paths=changed_paths,
            file_contents=file_contents,
            update_integration_head=update_integration_head,
            lane_head_name=lane_head_name,
        )
        self._emit(ev)
        return res

    def get_integration_state(self, *, limit: int = 20) -> dict[str, Any]:
        return self.deterministic.get_integration_state(limit=limit)

    def configure_guardrails(
        self,
        *,
        max_agent_usd: float | None = None,
        max_swarm_usd: float | None = None,
        max_turns_per_agent: int | None = None,
        max_consecutive_failures: int | None = None,
    ) -> dict[str, Any]:
        return self.deterministic.configure_guardrails(
            max_agent_usd=max_agent_usd,
            max_swarm_usd=max_swarm_usd,
            max_turns_per_agent=max_turns_per_agent,
            max_consecutive_failures=max_consecutive_failures,
        )

    def record_agent_usage(self, agent_id: str, *, cost_usd: float = 0.0, turns: int = 1) -> dict[str, Any]:
        res, ev = self.deterministic.record_agent_usage(agent_id, cost_usd=cost_usd, turns=turns)
        self._emit(ev)
        return res

    def get_guardrail_status(self, agent_id: str | None = None) -> dict[str, Any]:
        return self.deterministic.get_guardrail_status(agent_id=agent_id)

    def resume_agent(self, agent_id: str) -> dict[str, Any]:
        return self.deterministic.resume_agent(agent_id)

    def pin_datum(
        self,
        topic: str,
        claim_text: str,
        *,
        paths: list[str] | None = None,
        evidence: str = "",
        operator_id: str = "operator",
    ) -> dict[str, Any]:
        res, ev = self.deterministic.pin_datum(
            topic,
            claim_text,
            paths=paths,
            evidence=evidence,
            operator_id=operator_id,
        )
        self._emit(ev)
        return res

    def add_operator_rule(
        self,
        kind: str,
        pattern: str,
        *,
        symbol: str = "",
        pinned_sig_hash: str = "",
        pinned_contract_hash: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        res, ev = self.deterministic.add_operator_rule(
            kind,
            pattern,
            symbol=symbol,
            pinned_sig_hash=pinned_sig_hash,
            pinned_contract_hash=pinned_contract_hash,
            reason=reason,
        )
        self._emit(ev)
        return res

    def remove_operator_rule(self, rule_id: int) -> bool:
        return self.deterministic.remove_operator_rule(rule_id)

    def list_operator_rules(self, *, kind: str | None = None) -> list[dict[str, Any]]:
        return self.deterministic.list_operator_rules(kind=kind)

    def match_sealed_path(self, path: str, *, record_deny: bool = False) -> dict[str, Any] | None:
        return self.deterministic.match_sealed_path(path, record_deny=record_deny)

    def configure_sync_triggers(
        self,
        *,
        hold_on_llm_resolver: bool | None = None,
        hold_on_paths: list[str] | tuple[str, ...] | None = None,
        hold_on_reject_streak: int | None = None,
    ) -> dict[str, Any]:
        return self.deterministic.configure_sync_triggers(
            hold_on_llm_resolver=hold_on_llm_resolver,
            hold_on_paths=hold_on_paths,
            hold_on_reject_streak=hold_on_reject_streak,
        )

    def set_sync_hold(self, held: bool, *, reason: str = "") -> dict[str, Any]:
        state, ev = self.deterministic.set_sync_hold(held, reason=reason)
        self._emit(ev)
        return state

    def get_sync_damper_state(self) -> dict[str, Any]:
        return self.deterministic.get_sync_damper_state()

    def list_tombstones(self, *, limit: int = 50) -> list[dict[str, Any]]:
        return self.deterministic.list_tombstones(limit=limit)

    def configure_lanes(self, prefixes: list[str] | tuple[str, ...]) -> list[str]:
        return self.deterministic.configure_lanes(prefixes)
