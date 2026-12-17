"""Coordinator-owned wave boundaries in the SQLite event log."""

from contextlib import closing
import json
from pathlib import Path
import time

from swarm_coordinator.git_snoop import resolve_repo_context
from swarm_coordinator.store import SQLiteBoardStore


def _open_store(repo, db_path):
    if db_path is None:
        ctx = resolve_repo_context(Path(repo))
        if ctx is None:
            raise ValueError("Decision wave tracking requires a git repository")
        db_path = ctx.default_db_path
    return SQLiteBoardStore(db_path)


def _append(store, conn, branch, kind, agents=()):
    store.append_event(
        conn, timestamp=time.time(), epoch=store.get_int(conn, "epoch"),
        agent_id="paprika-wave", kind=kind, metadata={"wave": branch, "agents": list(agents)},
    )


def record_wave_boundary(repo, db_path, branch, kind, *, agents=()):
    with closing(_open_store(repo, db_path)) as store, store.tx() as conn:
        _append(store, conn, branch, kind, agents)


def finish_decision_wave(repo, db_path, integration_branch, wave, *, rolled_back, baseline_advanced):
    key = f"decision_pending_waves:{integration_branch}"
    with closing(_open_store(repo, db_path)) as store, store.tx() as conn:
        pending = json.loads(store.get_str(conn, key) or "[]")
        if wave is not None:
            pending.append(wave)
        if rolled_back:
            for branch in reversed(pending):
                _append(store, conn, branch, "decision_wave_rollback")
            pending.clear()
        elif baseline_advanced:
            for branch in pending:
                _append(store, conn, branch, "decision_wave_commit")
            pending.clear()
        elif wave is not None:
            _append(store, conn, wave, "decision_wave_pending")
        store.set_str(conn, key, json.dumps(pending))
