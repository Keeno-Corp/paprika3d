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
        self._offered: list[str] = []
        self._brief_diff = ""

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
        if new:
            self.history.append(new)
        return new

    def note(self) -> str:
        return self._note

    def delivered(self, wave: int) -> None:
        """Called as a wave's workers start, so nothing is reported as read that no worker was given."""
        if not self._offered and not self._brief_diff:
            return
        self._messages.update(dict.fromkeys(self._offered, wave))
        if self._brief_diff:
            self._briefs.append({"wave": wave, "diff": self._brief_diff[:600]})
        self._offered, self._brief_diff = [], ""
        self._save()

    def critic_block(self) -> str:
        if not self.history:
            return ""
        asked = "\n".join(self.history)[-MAX_HISTORY_CHARS:]
        return (
            "\nTHE PERSON WHO ASKED FOR THIS GAME SENT THIS DURING THE RUN (`+` added, `-` taken out). Check each one in the "
            f"running game, and list each that is missing first in `glitches`, with a `lane_tasks` fix:\n{asked}\n"
        )

    def save_wave(
        self, wave: int, *, critique: Mapping[str, Any] | None, merged: int, stale_waves: int, promoted_wave: int | None,
    ) -> None:
        """The light record a viewer reads. A full checkpoint also copies the repository and the board."""
        if self.directory is None:
            return
        folder = self.directory / "checkpoints"
        folder.mkdir(parents=True, exist_ok=True)
        kept = {k: critique[k] for k in ("score", "summary", "glitches", "lane_tasks") if k in critique} if critique else None
        _write_json(folder / f"wave-{wave}-state.json", {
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
