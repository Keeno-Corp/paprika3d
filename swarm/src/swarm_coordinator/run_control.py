"""What a person may change while a swarm runs, read from the run's output folder.

`control.json` is theirs: limits, and messages for the workers. `applied.json` is the swarm's answer: the limits in
force, and the wave whose workers were given each message or brief edit. Both are read and written whole.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_CHARS = 8000
_LIMITS: dict[str, tuple[float, float]] = {
    "minutes": (1, 1440),
    "maxWaves": (1, 100),
    "targetScore": (1, 10),
    "maxUsd": (1, 10_000),
}


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
    tmp.replace(path)


class RunControl:
    """With no folder, or no `control.json` in it, nothing ever changes."""

    def __init__(self, directory: Path | str | None) -> None:
        self.directory = Path(directory).resolve() if directory is not None else None
        self.limits: dict[str, Any] = {}
        self.history: list[str] = []
        self._messages: dict[str, int] = {}
        self._briefs: list[dict[str, Any]] = []
        self._note = ""
        self._pending = ""
        self._offered: list[str] = []
        self._brief_diff = ""

    def restore(self, receipts):
        if isinstance(receipts, dict):
            prior = dict(self.unread())
            self._messages = {key: wave for key, wave in receipts.items()
                              if isinstance(key, str) and isinstance(wave, int)}
            self.history = ["+ " + prior[key] for key in self._messages if key in prior]

    def receipts(self):
        return dict(self._messages)

    def _read(self) -> Mapping[str, Any]:
        if self.directory is None:
            return {}
        try:
            data = json.loads((self.directory / "control.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def new_limits(self) -> dict[str, Any]:
        """The limits asked for that are usable and differ from those in force."""
        asked = self._read().get("limits")
        out: dict[str, Any] = {}
        for key, (low, high) in _LIMITS.items():
            if not isinstance(asked, dict) or key not in asked or asked[key] == self.limits.get(key):
                continue
            value = asked[key]
            if value is None and key == "targetScore":
                out[key] = None
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high:
                if key != "maxWaves" or value == int(value):
                    out[key] = value
        return out

    def set_limits(self, **limits: Any) -> None:
        self.limits = limits
        self._save()

    def unread(self) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        messages = self._read().get("messages")
        for item in messages if isinstance(messages, list) else []:
            if not isinstance(item, dict):
                continue
            key, text = item.get("id"), item.get("text")
            if isinstance(key, str) and isinstance(text, str) and text.strip() and key not in self._messages:
                found.append((key, text.strip()[:MAX_MESSAGE_CHARS]))
        return found

    def prepare(self, brief_diff: str) -> str:
        """Takes what is new for the next wave. Returns it as `+ line` text, like a brief diff, or an empty string."""
        unread = self.unread()
        self._offered = [key for key, _ in unread]
        self._brief_diff = brief_diff
        new = "\n".join([*([brief_diff] if brief_diff else []), *(f"+ {text}" for _, text in unread)])
        self._note = ""
        earlier = "\n".join(self.history)[-MAX_HISTORY_CHARS:]
        if new:
            self._note += (
                "FROM THE PERSON WHO ASKED FOR THIS GAME, new since the last wave. Do this first: it wins over the critic's "
                f"notes and the older brief (`+` was added, `-` was taken out):\n{new}\n\n"
            )
        if earlier:
            self._note += f"ASKED EARLIER by the same person. If the game still lacks any of it, finish it; never undo it:\n{earlier}\n\n"
        self._pending = new
        return new

    def note(self) -> str:
        return self._note

    def delivered(self, wave: int) -> None:
        """Called as a wave's workers start, so nothing is reported as read that no worker was given."""
        if not self._offered and not self._brief_diff:
            return
        if self._pending:
            self.history.append(self._pending)
            self._pending = ""
        self._messages.update(dict.fromkeys(self._offered, wave))
        if self._brief_diff:
            self._briefs.append({"wave": wave, "diff": self._brief_diff[:600]})
        self._offered, self._brief_diff = [], ""
        self._save()

    def critic_block(self, *, staged: bool = False) -> str:
        entries = self.history + ([self._pending] if staged and self._pending else [])
        if not entries:
            return ""
        asked = "\n".join(entries)[-MAX_HISTORY_CHARS:]
        return (
            "\nTHE PERSON WHO ASKED FOR THIS GAME SENT THIS DURING THE RUN (`+` added, `-` taken out). Check each one in the "
            f"running game, and list each that is missing first in `glitches`, with a `lane_tasks` fix:\n{asked}\n"
        )

    def save_wave(
        self, wave: int, *, critique: Mapping[str, Any] | None, merged: int, stale_waves: int, promoted_wave: int | None, outcomes=None,
    ) -> None:
        """The light record a viewer reads. A full checkpoint also copies the repository and the board."""
        if self.directory is None:
            return
        folder = self.directory / "checkpoints"
        folder.mkdir(parents=True, exist_ok=True)
        kept = {k: critique[k] for k in ("score", "summary", "glitches", "lane_tasks") if k in critique} if critique else None
        _write_json(folder / f"wave-{wave}-state.json", {
            "contributions": outcomes or [], "pending_requests": len(self.unread()),
            "v": 1, "wave": wave, "critique": kept, "merged": int(merged),
            "stale_waves": max(0, int(stale_waves)), "promoted_wave": promoted_wave,
        })

    def _save(self) -> None:
        if self.directory is None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        _write_json(self.directory / "applied.json", {
            "v": 1, "limits": self.limits, "messages": self._messages, "briefs": self._briefs,
        })


def contributions(summary):
    """Process exit, pause, merge and final selection are independent facts."""
    rows = (summary.get("train_status") or {}).get("recent_items", [])
    guards = (summary.get("guardrails") or {}).get("agents", {})
    results = []
    for worker in summary.get("worker_results") or ():
        aid = worker["agent_id"]
        submitted = worker.get("enqueued") or {}
        landed = next((r for r in rows if r["agent_id"] == aid and
                       (not worker.get("branch") or worker["branch"] == r["branch"])), {})
        reason = str(guards.get(aid, {}).get("pause_reason") or worker.get("pause_reason")
                     or (submitted.get("error") if submitted.get("paused") else "") or "")
        category = {"thrash_circuit_breaker": "consecutive failures", "budget_circuit_breaker": "spend limit",
                    "turn_circuit_breaker": "turn limit", "swarm_budget_circuit_breaker": "swarm spend limit"}
        pause = category.get(reason.partition(":")[0], "paused") if reason or worker.get("status") == "paused" else None
        sha = landed.get("commit_sha") or submitted.get("commit_sha")
        state = landed.get("status") or submitted.get("status") or "unknown"
        if worker.get("status") == "no_commit" and state != "merged":
            state, sha = "no commit", None
        elif state == "paused" and sha:
            state = "saved"
        results.append(dict(agent=aid, process=worker.get("status"), pause=pause, branch=worker.get("branch"),
                            commit=sha, queue=state, salvaged=bool((worker.get("salvaged") or {}).get("salvaged"))))
    return results
