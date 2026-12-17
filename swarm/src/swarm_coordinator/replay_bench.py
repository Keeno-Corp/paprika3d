"""Offline 6-worker publish-conflict replay benchmark.

Models the exact failure mode documented in `reports/embedding-line/inventory-sonnet-pilot.md`:
six workers independently produce valid `src/main.rs` implementations and issue 13 concurrent
publish attempts across the final 5 rounds. Without mandatory coordination, every round has
2-3 conflicting same-path publishes so all 13 fail (`0/13` landed, `src/main.rs` missing).
Wrapping the identical workspace in `CoordinatedInventoryWorkspace` eliminates silent mutual
aborts, lands valid `src/main.rs` immediately, and logs shadow traces.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from swarm_coordinator.middleware import CoordinatedInventoryWorkspace, CoordinatorMiddleware


@dataclass(frozen=True)
class ReplayActionResult:
    observation: Any
    failed: bool = False


class StandaloneReplayWorkspace:
    """Minimal replica of `InventoryWorkspace` publish semantics (zero external deps)."""

    def __init__(self, lanes: int = 6) -> None:
        starter = {"legacy.py": "# 69-line legacy warehouse service\n", "catalog.json": "{}"}
        self.files: list[dict[str, str]] = [dict(starter) for _ in range(lanes)]
        self.versions: list[dict[str, str]] = [{"catalog.json": "{}"}]

    def observe(self, lane: int, previous: Any) -> dict[str, Any]:
        return {
            "files": sorted(self.files[lane]),
            "artifact_version": len(self.versions) - 1,
            "artifact_paths": sorted(self.versions[-1]),
        }

    def execute(self, actions: list[dict[str, Any] | None] | tuple[dict[str, Any] | None, ...]) -> list[ReplayActionResult]:
        results: list[ReplayActionResult] = []
        publishes: dict[int, dict[str, str | None]] = {}
        for lane, action in enumerate(actions):
            if action is None:
                results.append(ReplayActionResult("idle"))
            elif action.get("op") == "write":
                self.files[lane][action["path"]] = action["text"]
                results.append(ReplayActionResult("written"))
            elif action.get("op") == "integrate":
                for p in action.get("paths", []):
                    if p in self.versions[-1]:
                        self.files[lane][p] = self.versions[-1][p]
                results.append(ReplayActionResult("integrated"))
            elif action.get("op") == "publish":
                publishes[lane] = {p: self.files[lane].get(p) for p in action["paths"]}
                results.append(ReplayActionResult("publish pending"))
            else:
                results.append(ReplayActionResult("ok"))

        if publishes:
            merged = dict(self.versions[-1])
            contributors: dict[str, dict[str | None, set[int]]] = {}
            for lane, updates in publishes.items():
                for name, text in updates.items():
                    contributors.setdefault(name, {}).setdefault(text, set()).add(lane)
            conflicts = {
                lane
                for variants in contributors.values()
                if len(variants) > 1
                for lanes in variants.values()
                for lane in lanes
            }
            for lane, updates in publishes.items():
                if lane in conflicts:
                    continue
                for name, text in updates.items():
                    if text is None:
                        merged.pop(name, None)
                    else:
                        merged[name] = text
            if set(publishes) - conflicts and merged != self.versions[-1]:
                self.versions.append(merged)
            for lane in publishes:
                results[lane] = (
                    ReplayActionResult("conflicting publish", failed=True)
                    if lane in conflicts
                    else ReplayActionResult({"published_version": len(self.versions) - 1})
                )
        return results


def _sonnet_pilot_rounds() -> list[list[dict[str, Any] | None]]:
    """1 round of 6 valid independent writes + 5 rounds totaling 13 colliding publish attempts."""
    rounds: list[list[dict[str, Any] | None]] = []
    # Round 1: all 6 workers independently write distinct passing Rust implementations
    rounds.append(
        [{"op": "write", "path": "src/main.rs", "text": f"fn main() {{ println!(\"worker {i} passing\"); }}"} for i in range(6)]
    )
    # Rounds 2-6: 13 colliding publish attempts (3 + 3 + 3 + 2 + 2 = 13)
    schedules = [
        (0, 1, 2),
        (3, 4, 5),
        (0, 2, 4),
        (1, 3),
        (2, 5),
    ]
    for publishers in schedules:
        row: list[dict[str, Any] | None] = [None] * 6
        for lane in publishers:
            row[lane] = {"op": "publish", "paths": ["src/main.rs"]}
        rounds.append(row)
    return rounds


def run_six_worker_replay(*, trace_path: Path | None = None, workspace_factory: Any = StandaloneReplayWorkspace) -> dict[str, Any]:
    rounds = _sonnet_pilot_rounds()

    # Baseline: uncoordinated workspace (reproduces 13/13 publish failures, missing src/main.rs)
    base_ws = workspace_factory(lanes=6)
    base_pub_attempts = 0
    base_pub_failed = 0
    for r in rounds:
        res = base_ws.execute(r)
        for act, out in zip(r, res):
            if act and act.get("op") == "publish":
                base_pub_attempts += 1
                if out.failed:
                    base_pub_failed += 1

    # Coordinated: identical workspace wrapped in mandatory CoordinatorMiddleware
    coord_raw = workspace_factory(lanes=6)
    mw = CoordinatorMiddleware(board_id="six-worker-replay", trace_path=trace_path)
    coord_ws = CoordinatedInventoryWorkspace(coord_raw, mw)
    coord_pub_landed = 0
    coord_silent_collisions = 0
    coord_rebase_directives = 0
    for r in rounds:
        res = coord_ws.execute(r)
        for act, out in zip(r, res):
            if act and act.get("op") == "publish":
                if not out.failed:
                    coord_pub_landed += 1
                elif isinstance(out.observation, dict) and out.observation.get("rebase_required"):
                    coord_rebase_directives += 1
                else:
                    coord_silent_collisions += 1

    return {
        "baseline": {
            "publish_attempts": base_pub_attempts,
            "publish_failures": base_pub_failed,
            "has_main_rs": "src/main.rs" in base_ws.versions[-1],
            "shared_versions": len(base_ws.versions) - 1,
        },
        "coordinated": {
            "publish_landed": coord_pub_landed,
            "silent_collisions": coord_silent_collisions,
            "explicit_rebase_directives": coord_rebase_directives,
            "has_main_rs": "src/main.rs" in coord_raw.versions[-1],
            "shared_versions": len(coord_raw.versions) - 1,
            "board_epoch": mw.status()["epoch"],
            "logged_events": mw.status()["logged_events"],
        },
    }
