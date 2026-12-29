"""Portable snapshots and durable per-attempt spend ledger for Paprika swarm waves."""

from __future__ import annotations

from contextlib import closing
from hashlib import file_digest
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
from typing import Any, Mapping, Sequence

INTEGRATION_BRANCH = "swarm/integration"
INTEGRATION_REF = f"refs/heads/{INTEGRATION_BRANCH}"
BEST_TAG = "paprika-swarm/best"
BEST_TAG_REF = f"refs/tags/{BEST_TAG}"
_HEX_SHA_RE = re.compile(r"[0-9a-f]{40,64}")


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _git_ok(*args: str, cwd: Path) -> str | None:
    res = subprocess.run(
        ["git", *args], cwd=cwd, check=False, capture_output=True, text=True,
    )
    return res.stdout.strip() if res.returncode == 0 else None


def _copy_board(source: Path, destination: Path) -> None:
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _spend_dedupe_key(event: Mapping[str, Any]) -> tuple[int, int, str]:
    return (int(event.get("wave") or 0), int(event.get("attempt") or 0), str(event.get("kind") or ""))


def append_spend_event(
    log_path: Path | str,
    *,
    wave: int,
    attempt: int,
    kind: str,
    cost_usd: float | str,
    tokens: int = 0,
    merged: int = 0,
    status: str = "ok",
    note: str = "",
) -> dict[str, Any]:
    """Append one durable spend event (fsynced) to `<out-dir>/spend-events.jsonl`."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if cost_usd == "unknown":
        eff_cost: float | str = "unknown"
    else:
        val = float(cost_usd)
        if not math.isfinite(val) or val < 0:
            raise ValueError(f"Invalid spend event cost_usd: {cost_usd!r}")
        eff_cost = round(val, 6)
    event: dict[str, Any] = {
        "v": 1,
        "wave": int(wave),
        "attempt": int(attempt),
        "kind": str(kind),
        "cost_usd": eff_cost,
        "tokens": max(0, int(tokens)),
        "merged": max(0, int(merged)),
        "status": str(status),
        "note": str(note)[:300],
        "ts": round(time.time(), 3),
    }
    line = json.dumps(event, sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    return event


def read_spend_events(log_path: Path | str | None) -> list[dict[str, Any]]:
    """Read durable spend events deduplicated by `(wave, attempt, kind)` (last record wins)."""
    if log_path is None:
        return []
    path = Path(log_path)
    if not path.is_file():
        return []
    deduped: dict[tuple[int, int, str], dict[str, Any]] = {}
    order: list[tuple[int, int, str]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or not item.get("kind"):
            continue
        key = _spend_dedupe_key(item)
        if key not in deduped:
            order.append(key)
        deduped[key] = item
    return [deduped[k] for k in order]


def sum_spend_events(log_path: Path | str | None) -> dict[str, Any]:
    """Summarize deduplicated worker, critic, and total USD spend from `spend-events.jsonl`."""
    worker_usd = 0.0
    critic_usd = 0.0
    unknown_events = 0
    events = read_spend_events(log_path)
    for item in events:
        cost = item.get("cost_usd")
        if cost == "unknown":
            unknown_events += 1
            continue
        try:
            val = float(cost or 0.0)
        except (TypeError, ValueError):
            unknown_events += 1
            continue
        if not math.isfinite(val) or val < 0:
            continue
        kind = str(item.get("kind") or "")
        if kind in ("critic", "judge", "gate"):
            critic_usd += val
        else:
            worker_usd += val
    return {
        "worker_usd": round(worker_usd, 6),
        "critic_usd": round(critic_usd, 6),
        "total_usd": round(worker_usd + critic_usd, 6),
        "event_count": len(events),
        "unknown_events": unknown_events,
    }


def merge_spend_log(src: Path | str, dst: Path | str) -> int:
    """Merge deduplicated spend events from `src` into `dst` without duplicating `(wave, attempt, kind)`."""
    src_events = read_spend_events(src)
    if not src_events:
        return 0
    existing = {_spend_dedupe_key(e) for e in read_spend_events(dst)}
    added = 0
    dst_path = Path(dst)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with dst_path.open("a", encoding="utf-8") as handle:
        for ev in src_events:
            key = _spend_dedupe_key(ev)
            if key in existing:
                continue
            handle.write(json.dumps(ev, sort_keys=True) + "\n")
            existing.add(key)
            added += 1
        handle.flush()
    return added


def _rotate_existing_wave(directory: Path, wave: int, names: Sequence[str]) -> Path:
    attempt = 1
    while (directory / f"wave-{wave}.attempt-{attempt}").exists():
        attempt += 1
    archive = directory / f"wave-{wave}.attempt-{attempt}"
    archive.mkdir(parents=True, exist_ok=False)
    for name in names:
        existing = directory / name
        if existing.exists():
            existing.replace(archive / name)
    return archive


def export_wave(
    root: Path,
    directory: Path,
    board_db: Path,
    wave: int,
    critique: Mapping[str, Any] | None,
    worker_spend_usd: float,
    merged: int,
    *,
    legacy_best: Mapping[str, Any] | None = None,
    best_sha: str | None = None,
    promoted_wave: int | None = None,
    promotion_mode: str | None = None,
    best_critique: Mapping[str, Any] | None = None,
    stale_waves: int = 0,
    promotion_history: Sequence[Mapping[str, Any]] | None = None,
    passed_public_requirements: Sequence[str] | None = None,
    critic_spend_usd: float = 0.0,
    requirements_path: Path | None = None,
    scratchpad_path: Path | None = None,
    spend_log_path: Path | None = None,
    experiments_path: Path | None = None,
    run_id: str | None = None,
    board_db_bytes: int | None = None,
    receipts: Mapping[str, int] | None = None,
    pending_build: Mapping[str, Any] | None = None,
    allow_overwrite: bool = True,
) -> Path | None:
    """Export an atomic, portable wave checkpoint; rotates prior wave artifacts on retry when `allow_overwrite=True`."""
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    bundle = f"wave-{wave}.bundle"
    board = f"board-wave-{wave}.db"
    state = f"wave-{wave}-state.json"
    req_name = f"requirements-wave-{wave}.json"
    scratch_name = f"scratchpad-wave-{wave}.md"
    spend_name = f"spend-events-wave-{wave}.jsonl"
    exp_name = f"experiments-wave-{wave}.json"
    all_names = (bundle, board, state, req_name, scratch_name, spend_name, exp_name)

    if (directory / state).exists() and not allow_overwrite:
        raise ValueError(f"Wave {wave} already has a checkpoint in {directory}")

    head_sha = _git("rev-parse", INTEGRATION_REF, cwd=root)
    bundle_refs = [INTEGRATION_REF]
    best_tag_sha = _git_ok("rev-parse", "--verify", BEST_TAG_REF, cwd=root)
    if promotion_mode == "external_gate":
        eff_best_sha = str(best_sha or "")
        if eff_best_sha and best_tag_sha == eff_best_sha:
            bundle_refs.append(BEST_TAG_REF)
    else:
        if best_tag_sha:
            bundle_refs.append(BEST_TAG_REF)
        eff_best_sha = (best_sha or (legacy_best.get("sha") if isinstance(legacy_best, Mapping) else None) or best_tag_sha or "")

    attempt_refs: list[str] = []
    if run_id:
        ref_prefix = f"refs/tags/paprika-swarm/attempts/{run_id}"
        raw_refs = _git_ok("for-each-ref", "--format=%(refname)", ref_prefix, cwd=root) or ""
        attempt_refs = sorted(r.strip() for r in raw_refs.splitlines() if r.strip())
        for ref in attempt_refs:
            if ref not in bundle_refs:
                bundle_refs.append(ref)

    def _trim_critique(c: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if not c:
            return None
        return {k: c[k] for k in ("score", "summary", "glitches", "lane_tasks", "wave", "head_sha", "review_kind", "last_full_review", "basis", "comparison_pending") if k in c}

    coaching = _trim_critique(critique)
    best_coaching = _trim_critique(best_critique)

    rotated_dir: Path | None = None
    with TemporaryDirectory(prefix=".checkpoint-", dir=directory) as tmp:
        staging = Path(tmp)
        _git("bundle", "create", str(staging / bundle), *bundle_refs, cwd=root)
        _copy_board(board_db, staging / board)
        staged_names = [bundle, board, state]

        payload: dict[str, Any] = {
            "v": 1,
            "wave": wave,
            **({"receipts": receipts} if receipts else {}),
            **({"pending_build": pending_build} if pending_build else {}),
            "head_sha": head_sha,
            "critique": coaching,
            "worker_spend_usd": float(worker_spend_usd),
            "critic_spend_usd": float(critic_spend_usd),
            "total_worker_spend_usd": round(float(worker_spend_usd), 6),
            "total_critic_spend_usd": round(float(critic_spend_usd), 6),
            "total_spend_usd": round(float(worker_spend_usd) + float(critic_spend_usd), 6),
            "merged": int(merged),
            "board_sha256": _digest(staging / board),
            "board_db_bytes": int(board_db_bytes if board_db_bytes is not None else (staging / board).stat().st_size),
            "legacy_best": dict(legacy_best) if isinstance(legacy_best, Mapping) else None,
            "best_sha": str(eff_best_sha) if eff_best_sha else None,
            "promoted_wave": int(promoted_wave) if promoted_wave is not None else (
                int(legacy_best["wave"]) if isinstance(legacy_best, Mapping) and legacy_best.get("wave") is not None else None
            ),
            "promotion_mode": str(promotion_mode) if promotion_mode else None,
            "best_critique": best_coaching,
            "stale_waves": max(0, int(stale_waves)),
            "promotion_history": list(promotion_history) if promotion_history is not None else [],
            "passed_public_requirements": sorted(str(r) for r in (passed_public_requirements or ())),
            "run_id": str(run_id) if run_id else None,
            "attempt_refs": attempt_refs,
        }

        for src_path, sidecar_name, digest_key in (
            (requirements_path, req_name, "requirements_sha256"),
            (scratchpad_path, scratch_name, "scratchpad_sha256"),
            (spend_log_path, spend_name, "spend_log_sha256"),
            (experiments_path, exp_name, "experiments_sha256"),
        ):
            if src_path is not None and Path(src_path).is_file():
                shutil.copy2(Path(src_path), staging / sidecar_name)
                payload[digest_key] = _digest(staging / sidecar_name)
                staged_names.append(sidecar_name)

        (staging / state).write_text(json.dumps(payload) + "\n", encoding="utf-8")
        if (directory / state).exists():
            rotated_dir = _rotate_existing_wave(directory, wave, all_names)
        for name in staged_names:
            (staging / name).replace(directory / name)
    return rotated_dir


def _bundle_heads(bundle: Path, cwd: Path) -> dict[str, str]:
    out = _git("bundle", "list-heads", str(bundle.resolve()), cwd=cwd)
    heads: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.strip().split()
        if len(parts) == 2:
            heads[parts[1]] = parts[0]
    return heads


def restore_wave(
    root: Path,
    bundle: Path,
    state_path: Path,
    board_snapshot: Path | None,
    board_db: Path,
    start_wave: int | None,
    *,
    requirements_dest: Path | None = None,
    scratchpad_dest: Path | None = None,
    spend_log_dest: Path | None = None,
    experiments_dest: Path | None = None,
) -> dict[str, Any]:
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("v") not in (1, 2) or type(state.get("wave")) is not int or state["wave"] < 1:
        raise ValueError("Invalid wave checkpoint state")
    if start_wave is not None and start_wave != state["wave"] + 1:
        raise ValueError("--start-wave must follow the resumed checkpoint wave")
    merged, spend, critique = state.get("merged"), state.get("worker_spend_usd"), state.get("critique")
    if (type(merged) is not int or merged < 0 or type(spend) not in (int, float)
            or not math.isfinite(spend) or spend < 0 or (critique is not None and not isinstance(critique, dict))):
        raise ValueError("Invalid wave checkpoint counters or coaching state")
    head = state.get("head_sha")
    if not isinstance(head, str) or not _HEX_SHA_RE.fullmatch(head):
        raise ValueError("Invalid wave checkpoint commit")
    best = state.get("legacy_best")
    if best is not None and (
        not isinstance(best, dict)
        or type(best.get("score")) not in (int, float)
        or not math.isfinite(best["score"])
        or best["score"] < 0
        or not isinstance(best.get("sha"), str)
        or not _HEX_SHA_RE.fullmatch(best["sha"])
        or type(best.get("wave")) is not int
        or not 1 <= best["wave"] <= state["wave"]
    ):
        raise ValueError("Invalid wave checkpoint legacy critic winner")
    best_sha = state.get("best_sha")
    if best_sha is not None and (not isinstance(best_sha, str) or not _HEX_SHA_RE.fullmatch(best_sha)):
        raise ValueError("Invalid wave checkpoint best_sha")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError("--resume-bundle needs an empty --project-dir")
    if any(Path(str(board_db) + suffix).exists() for suffix in ("", "-wal", "-shm")):
        raise ValueError("Resume requires an unused destination board database")
    if board_snapshot is not None and _digest(board_snapshot) != state.get("board_sha256"):
        raise ValueError("Wave checkpoint board does not match its state")

    ckpt_dir = state_path.resolve().parent
    wave_num = state["wave"]
    sidecars = (
        (ckpt_dir / f"requirements-wave-{wave_num}.json", state.get("requirements_sha256"), requirements_dest, False),
        (ckpt_dir / f"scratchpad-wave-{wave_num}.md", state.get("scratchpad_sha256"), scratchpad_dest, False),
        (ckpt_dir / f"spend-events-wave-{wave_num}.jsonl", state.get("spend_log_sha256"), spend_log_dest, True),
        (ckpt_dir / f"experiments-wave-{wave_num}.json", state.get("experiments_sha256"), experiments_dest, False),
    )
    for src_sidecar, expected_sha, _dest, _is_spend in sidecars:
        if expected_sha is not None:
            if not src_sidecar.is_file() or _digest(src_sidecar) != expected_sha:
                raise ValueError(f"Wave checkpoint sidecar {src_sidecar.name} missing or digest mismatch")

    root.parent.mkdir(parents=True, exist_ok=True)
    heads = _bundle_heads(bundle, cwd=root.parent)
    if heads.get(INTEGRATION_REF) != head:
        raise ValueError("Wave checkpoint bundle does not match its state")
    _git("clone", "--branch", INTEGRATION_BRANCH, "--", str(bundle.resolve()), str(root), cwd=root.parent)
    if BEST_TAG_REF in heads:
        _git("fetch", str(bundle.resolve()), f"{BEST_TAG_REF}:{BEST_TAG_REF}", cwd=root)
    for ref_name in sorted(heads):
        if ref_name.startswith("refs/tags/paprika-swarm/attempts/"):
            _git("fetch", str(bundle.resolve()), f"{ref_name}:{ref_name}", cwd=root)
    if best is not None:
        _git("merge-base", "--is-ancestor", best["sha"], head, cwd=root)
    target_best_sha = best_sha or (best["sha"] if isinstance(best, dict) else None)
    if target_best_sha:
        _git("rev-parse", "--verify", f"{target_best_sha}^{{commit}}", cwd=root)
        _git("tag", "-f", BEST_TAG, target_best_sha, cwd=root)
    _git("switch", "-c", "main", cwd=root)
    if board_snapshot is not None:
        board_db.parent.mkdir(parents=True, exist_ok=True)
        _copy_board(board_snapshot, board_db)
    for src_sidecar, expected_sha, dest, is_spend in sidecars:
        if dest is not None and src_sidecar.is_file() and (expected_sha is None or _digest(src_sidecar) == expected_sha):
            dest.parent.mkdir(parents=True, exist_ok=True)
            if is_spend:
                merge_spend_log(src_sidecar, dest)
            else:
                shutil.copy2(src_sidecar, dest)
    return state
