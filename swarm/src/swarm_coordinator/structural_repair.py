"""Persisted structural repair tickets and checkpoint-triggered wave reconciliation.

Runs `reconcile_landed_contracts` from committed `checkpoint_merged` events in the
SQLite board DB, independently of subsequent reads, outside `DecisionBoardSlot.lock`,
and gated past a persisted high-water mark so SQLite `replay=True` restarts never
duplicate repair tickets.
"""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any, Mapping, Sequence

from swarm_coordinator.import_graph import GitImportGraph, _TransientGitError
from swarm_coordinator.store import SQLiteBoardStore
from swarm_coordinator.structural_contract import reconcile_landed_contracts


class StructuralRepairStore:
    """SQLite-backed store for structural repair tickets and reconciliation HWM."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.store = SQLiteBoardStore(self.db_path)

    def close(self) -> None:
        self.store.close()

    def set_base(self, base_sha: str, *, reset_hwm: bool = False) -> None:
        with self.store.tx() as conn:
            self.store.set_str(conn, "structural_recheck_base_sha", str(base_sha or ""))
            if reset_hwm:
                self.store.set_int(conn, "structural_recheck_hwm_seq", 0)

    def get_state(self) -> dict[str, Any]:
        with self.store.tx(immediate=False) as conn:
            hwm = self.store.get_int(conn, "structural_recheck_hwm_seq")
            base_sha = self.store.get_str(conn, "structural_recheck_base_sha")
            return {"hwm_seq": hwm, "base_sha": base_sha}

    @staticmethod
    def _row_to_ticket(row: Any) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "wave_base": str(row["wave_base"]),
            "caller": str(row["caller"]),
            "provider": str(row["provider"]),
            "symbol": str(row["symbol"]),
            "detail": str(row["detail"]),
            "caller_agent_id": str(row["caller_agent_id"]),
            "trigger_seq": int(row["trigger_seq"]),
            "result_sha": str(row["result_sha"]),
            "epoch": int(row["epoch"]),
            "status": str(row["status"]),
            "created_at": float(row["created_at"]),
            "delivered_at": float(row["delivered_at"]),
            "delivered_to": str(row["delivered_to"]),
            "resolved_at": float(row["resolved_at"]),
            "resolved_sha": str(row["resolved_sha"]),
        }

    @staticmethod
    def _recent_checkpoints(conn: Any) -> list[tuple[str, list[str], list[str]]]:
        declared = {}
        for row in conn.execute(
            "SELECT paths_json, metadata_json FROM events WHERE kind='checkpoint_queued' ORDER BY seq DESC LIMIT 128"
        ):
            paths = json.loads(row["paths_json"])
            queue_id = json.loads(row["metadata_json"]).get("queue_id")
            if queue_id is not None and paths:
                declared[queue_id] = paths
        return [
            (str(row["agent_id"]), json.loads(row["paths_json"]), declared.get(row["id"], []))
            for row in conn.execute(
                "SELECT id, agent_id, paths_json FROM merge_queue WHERE status='merged' ORDER BY id DESC LIMIT 64"
            )
        ]

    @staticmethod
    def _lookup_caller_agent(
        conn: Any, checkpoints: Sequence[tuple[str, list[str], list[str]]], caller: str, provider: str,
    ) -> str:
        for agent, merged, declared in checkpoints:
            if caller in merged and caller in declared:
                return agent
        fallback_agent = ""
        for aid, paths, _ in checkpoints:
            if caller in paths:
                if not provider or provider not in paths:
                    return aid
                if not fallback_agent:
                    fallback_agent = aid
        if fallback_agent:
            return fallback_agent
        row = conn.execute(
            "SELECT last_author FROM file_state WHERE path=? LIMIT 1",
            (caller,),
        ).fetchone()
        if row is not None and row["last_author"]:
            return str(row["last_author"])
        return ""

    def _landed_caller_owners(self, repo: Path | str, trigger_seq: int, callers: set[str]) -> dict[str, str]:
        if not callers:
            return {}
        with self.store.tx(immediate=False) as conn:
            rows = conn.execute(
                "SELECT agent_id, paths_json, metadata_json FROM events "
                "WHERE kind='checkpoint_merged' AND seq <= ? ORDER BY seq DESC LIMIT 64",
                (trigger_seq,),
            ).fetchall()
        graph = GitImportGraph(repo)
        owners = {}
        for row in rows:
            if not callers.intersection(json.loads(row["paths_json"])):
                continue
            sha = json.loads(row["metadata_json"]).get("result_sha")
            if not sha:
                continue
            try:
                changed = graph.changed_path_origins(f"{sha}^1", sha)
            except _TransientGitError:
                continue
            for caller in callers.intersection(changed):
                owners[caller] = str(row["agent_id"])
                callers.remove(caller)
            if not callers:
                break
        return owners

    def sync_tickets(
        self,
        *,
        wave_base: str,
        trigger_seq: int,
        result_sha: str,
        epoch: int,
        mismatches: Sequence[Mapping[str, Any]],
        now: float | None = None,
        force: bool = False,
        caller_owners: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        ts = float(now if now is not None else time.time())
        with self.store.tx() as conn:
            hwm = self.store.get_int(conn, "structural_recheck_hwm_seq")
            if not force and trigger_seq > 0 and trigger_seq <= hwm:
                open_rows = conn.execute(
                    "SELECT * FROM structural_repair_tickets WHERE wave_base=? AND status='open' ORDER BY id ASC",
                    (wave_base,),
                ).fetchall()
                return {
                    "skipped": True,
                    "hwm_seq": hwm,
                    "opened": [],
                    "resolved": [],
                    "open": [self._row_to_ticket(r) for r in open_rows],
                }

            current_keys: dict[tuple[str, str, str], Mapping[str, Any]] = {}
            for item in mismatches:
                caller = str(item.get("caller") or "").strip()
                provider = str(item.get("provider") or "").strip()
                symbol = str(item.get("symbol") or "").strip()
                if caller and provider and symbol:
                    current_keys[(caller, provider, symbol)] = item

            existing_rows = conn.execute(
                "SELECT * FROM structural_repair_tickets WHERE wave_base=? ORDER BY id ASC",
                (wave_base,),
            ).fetchall()
            existing_by_key = {
                (str(r["caller"]), str(r["provider"]), str(r["symbol"])): r
                for r in existing_rows
            }

            opened: list[dict[str, Any]] = []
            resolved: list[dict[str, Any]] = []
            checkpoints = self._recent_checkpoints(conn) if current_keys else []

            for key, item in current_keys.items():
                caller, provider, symbol = key
                detail = str(item.get("detail") or "")
                prev = existing_by_key.get(key)
                caller_agent_id = (
                    (caller_owners or {}).get(caller)
                    or (str(prev["caller_agent_id"]) if force and prev is not None else "")
                    or self._lookup_caller_agent(conn, checkpoints, caller, provider)
                )
                if prev is None:
                    cur = conn.execute(
                        "INSERT INTO structural_repair_tickets("
                        "wave_base, caller, provider, symbol, detail, caller_agent_id, "
                        "trigger_seq, result_sha, epoch, status, created_at"
                        ") VALUES(?,?,?,?,?,?,?,?,?,'open',?)",
                        (
                            wave_base, caller, provider, symbol, detail, caller_agent_id,
                            int(trigger_seq), str(result_sha), int(epoch), ts,
                        ),
                    )
                    new_row = conn.execute(
                        "SELECT * FROM structural_repair_tickets WHERE id=?",
                        (int(cur.lastrowid),),
                    ).fetchone()
                    if new_row is not None:
                        opened.append(self._row_to_ticket(new_row))
                elif str(prev["status"]) != "open":
                    conn.execute(
                        "UPDATE structural_repair_tickets "
                        "SET detail=?, caller_agent_id=CASE WHEN ?!='' THEN ? ELSE caller_agent_id END, "
                        "trigger_seq=?, result_sha=?, epoch=?, status='open', resolved_at=0.0, resolved_sha='' "
                        "WHERE id=?",
                        (detail, caller_agent_id, caller_agent_id, int(trigger_seq), str(result_sha), int(epoch), int(prev["id"])),
                    )
                    reopened = conn.execute(
                        "SELECT * FROM structural_repair_tickets WHERE id=?",
                        (int(prev["id"]),),
                    ).fetchone()
                    if reopened is not None:
                        opened.append(self._row_to_ticket(reopened))
                else:
                    conn.execute(
                        "UPDATE structural_repair_tickets "
                        "SET detail=?, caller_agent_id=CASE WHEN ?!='' THEN ? ELSE caller_agent_id END, "
                        "result_sha=?, epoch=? WHERE id=?",
                        (detail, caller_agent_id, caller_agent_id, str(result_sha), int(epoch), int(prev["id"])),
                    )

            for key, prev in existing_by_key.items():
                if str(prev["status"]) == "open" and key not in current_keys:
                    conn.execute(
                        "UPDATE structural_repair_tickets "
                        "SET status='resolved', resolved_at=?, resolved_sha=? WHERE id=?",
                        (ts, str(result_sha), int(prev["id"])),
                    )
                    res_row = conn.execute(
                        "SELECT * FROM structural_repair_tickets WHERE id=?",
                        (int(prev["id"]),),
                    ).fetchone()
                    if res_row is not None:
                        resolved.append(self._row_to_ticket(res_row))

            new_hwm = max(hwm, int(trigger_seq))
            self.store.set_int(conn, "structural_recheck_hwm_seq", new_hwm)
            open_rows = conn.execute(
                "SELECT * FROM structural_repair_tickets WHERE wave_base=? AND status='open' ORDER BY id ASC",
                (wave_base,),
            ).fetchall()
            return {
                "skipped": False,
                "hwm_seq": new_hwm,
                "opened": opened,
                "resolved": resolved,
                "open": [self._row_to_ticket(r) for r in open_rows],
            }

    def list_tickets(
        self,
        *,
        wave_base: str | None = None,
        status: str | None = "open",
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if wave_base is not None:
            clauses.append("wave_base=?")
            params.append(wave_base)
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.store.tx(immediate=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM structural_repair_tickets{where} ORDER BY id ASC",
                params,
            ).fetchall()
            return [self._row_to_ticket(r) for r in rows]

    def mark_delivered(
        self,
        ticket_id: int,
        agent_id: str,
        *,
        now: float | None = None,
    ) -> None:
        ts = float(now if now is not None else time.time())
        with self.store.tx() as conn:
            conn.execute(
                "UPDATE structural_repair_tickets "
                "SET delivered_at=CASE WHEN delivered_at<=0 THEN ? ELSE delivered_at END, "
                "delivered_to=CASE WHEN delivered_to='' THEN ? ELSE delivered_to END "
                "WHERE id=?",
                (ts, str(agent_id), int(ticket_id)),
            )

    def rollback_tickets(
        self,
        wave_base: str,
        *,
        now: float | None = None,
    ) -> int:
        ts = float(now if now is not None else time.time())
        with self.store.tx() as conn:
            cur = conn.execute(
                "UPDATE structural_repair_tickets SET status='rolled_back', resolved_at=? "
                "WHERE wave_base=? AND status='open'",
                (ts, wave_base),
            )
            return int(cur.rowcount or 0)

    def reconcile_committed_checkpoints(
        self,
        repo: Path | str,
        *,
        base_sha: str | None = None,
    ) -> dict[str, Any]:
        """Reconcile committed `checkpoint_merged` events strictly past the persisted HWM."""
        state = self.get_state()
        effective_base = str(base_sha or state.get("base_sha") or "").strip()
        if not effective_base:
            return {"skipped": True, "hwm_seq": state["hwm_seq"], "opened": [], "resolved": [], "open": []}
        hwm = int(state["hwm_seq"])
        with self.store.tx(immediate=False) as conn:
            rows = conn.execute(
                "SELECT seq, epoch, metadata_json FROM events WHERE kind='checkpoint_merged' AND seq > ? ORDER BY seq ASC",
                (hwm,),
            ).fetchall()
        if not rows:
            return {
                "skipped": True,
                "hwm_seq": hwm,
                "opened": [],
                "resolved": [],
                "open": self.list_tickets(wave_base=effective_base, status="open"),
            }
        last_seq = hwm
        last_sha = ""
        last_epoch = 0
        for row in rows:
            seq = int(row["seq"])
            try:
                payload = json.loads(row["metadata_json"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            sha = str(payload.get("result_sha") or "").strip()
            if sha:
                last_seq = seq
                last_sha = sha
                last_epoch = int(row["epoch"] or payload.get("epoch", 0) or 0)
        if not last_sha or last_seq <= hwm:
            return {
                "skipped": True,
                "hwm_seq": hwm,
                "opened": [],
                "resolved": [],
                "open": self.list_tickets(wave_base=effective_base, status="open"),
            }
        try:
            mismatches = reconcile_landed_contracts(repo, effective_base, last_sha)
        except _TransientGitError:
            return {
                "skipped": True,
                "hwm_seq": hwm,
                "opened": [],
                "resolved": [],
                "open": self.list_tickets(wave_base=effective_base, status="open"),
            }
        caller_owners = self._landed_caller_owners(repo, last_seq, {item["caller"] for item in mismatches})
        return self.sync_tickets(
            wave_base=effective_base,
            trigger_seq=last_seq,
            result_sha=last_sha,
            epoch=last_epoch,
            mismatches=mismatches,
            caller_owners=caller_owners,
        )


class StructuralRepairWatcher:
    """Background daemon that reconciles committed checkpoints outside `DecisionBoardSlot.lock`."""

    def __init__(
        self,
        repo: Path | str,
        db_path: Path | str,
        *,
        base_sha: str,
        poll_interval_s: float = 0.1,
    ) -> None:
        self.repo = Path(repo)
        self.db_path = Path(db_path)
        self.base_sha = str(base_sha)
        self.poll_interval_s = max(0.02, float(poll_interval_s))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._store = StructuralRepairStore(self.db_path)
        self._store.set_base(self.base_sha)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="structural-repair-watcher", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._store.reconcile_committed_checkpoints(self.repo, base_sha=self.base_sha)
            except Exception:
                pass
            self._stop_event.wait(self.poll_interval_s)

    def flush(self) -> dict[str, Any]:
        return self._store.reconcile_committed_checkpoints(self.repo, base_sha=self.base_sha)

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        try:
            return self.flush()
        finally:
            self._store.close()
