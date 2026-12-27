"""Finds event listeners nothing can trigger, once every worker's code is together.

One worker listens for `dock_stub` while another emits `cargo_docked`: the page loads, no check fails, and the feature
never happens. A listener is reported only when its event name is written nowhere else in the game's code, so a name
built at run time, read from data or kept in a constant is never reported.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable, Mapping, Sequence

from swarm_coordinator.swarm_runner import WorkerTask

MAX_REPAIRS = 4
_CODE = re.compile(r"\.(?:js|mjs|jsx|ts|tsx|html)$")
_SKIP = re.compile(
    r"(?:^|/)(?:node_modules|dist|build|vendor|tests?|paprika-swarm|paprika3d)/|\.min\.|\.(?:test|spec)\."
    r"|(?:^|/)(?:fx\.js|geo\.js|game-tests\.json|game-contract\.json|package(?:-lock)?\.json)$"
)
_NAME = r"""(['"`])([A-Za-z0-9_.:-]+)\1"""
_VARS = (
    re.compile(r"\bfor\s*\(\s*(?:const|let|var)\s+(\w+|\{[^}]*\})\s+of\s+[^\n{]*?[eE]vents\b"),
    re.compile(r"[eE]vents\b(?:\??\.\w+\([^()]*\))*\??\.(?:forEach|filter|find|findLast|some|every|map)\(\s*\(?\s*(\w+|\{[^}]*\})"),
    re.compile(r"\b(?:const|let|var)\s+(\w+)\s*=\s*[^;\n]*[eE]vents(?:\?\.)?(?:\[|\.at\()"),
)
_BUS = re.compile(r"\b(?:\w*[bB]us|emitter)\.(?:on|once|subscribe|addEventListener)\(\s*" + _NAME)
_EMIT = re.compile(r"\bemit(?:Event)?\s*\(\s*(?:[\w.]+\s*,\s*)?" + _NAME)


def _files(repo: Path, sha: str) -> dict[str, str]:
    listed = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", sha], cwd=repo, capture_output=True, check=True,
    ).stdout.decode("utf-8", "surrogateescape").split("\0")
    paths = [p for p in listed if p and "\n" not in p and (_CODE.search(p) or p.endswith(".json")) and not _SKIP.search(p)]
    raw = subprocess.run(
        ["git", "cat-file", "--batch"], cwd=repo, capture_output=True, check=True,
        input="".join(f"{sha}:{p}\n" for p in paths).encode("utf-8", "surrogateescape"),
    ).stdout
    files: dict[str, str] = {}
    at = 0
    for path in paths:
        end = raw.index(b"\n", at)
        size = int(raw[at:end].rsplit(b" ", 1)[1])
        files[path] = raw[end + 1:end + 1 + size].decode("utf-8", "replace")
        at = end + size + 2
    return files


def _in_comment(text: str, at: int) -> bool:
    line = text[text.rfind("\n", 0, at) + 1:at]
    return bool(re.search(r"(?:^|\s)//", line) or re.match(r"\s*/?\*", line))


def _switch_cases(text: str, start: int) -> Iterable[re.Match[str]]:
    """The cases of the switch whose `{` is at `start`, leaving out those of a switch inside it."""
    depth = 0
    case = re.compile(r"\bcase\s+" + _NAME + r"\s*:")
    at = start
    while at < len(text):
        if text[at] == "{":
            depth += 1
        elif text[at] == "}":
            depth -= 1
            if depth == 0:
                return
        elif depth == 1 and (found := case.match(text, at)):
            yield found
            at = found.end()
            continue
        at += 1


def _listeners(text: str) -> list[list[re.Match[str]]]:
    """Each group is one test: `a || b`, or cases that share a body. One known name in it is enough."""
    found: list[re.Match[str]] = [*_BUS.finditer(text)]
    for pattern in _VARS:
        for var in {m.group(1) for m in pattern.finditer(text)}:
            if var.startswith("{"):
                if not re.search(r"\bkind\b\s*[,}]", var):
                    continue
                read = r"(?<![.\w])kind"
            else:
                read = rf"(?<![.\w]){re.escape(var)}\??\.(?:kind|type|name)"
            found += re.finditer(read + r"\s*[=!]==?\s*" + _NAME, text)
            for switch in re.finditer(r"\bswitch\s*\(\s*" + read + r"\s*\)\s*\{", text):
                found += _switch_cases(text, switch.end() - 1)
    groups: list[list[re.Match[str]]] = []
    for match in sorted({m.start(): m for m in found if not _in_comment(text, m.start())}.values(), key=lambda m: m.start()):
        if groups and re.fullmatch(r"[\s()]*(?:\|\||&&)?[\s()]*", text[groups[-1][-1].end():match.start()]):
            groups[-1].append(match)
        else:
            groups.append([match])
    return groups


def unmatched_listeners(repo: Path, sha: str) -> list[dict[str, str]]:
    files = _files(Path(repo), sha)
    groups = {path: _listeners(text) for path, text in files.items() if _CODE.search(path)}
    heard = {path: {m.start(2) for group in found for m in group} for path, found in groups.items()}

    def written(name: str) -> bool:
        quoted = re.compile(r"""['"`]""" + re.escape(name) + r"""['"`]|(?<![\w.?])""" + re.escape(name) + r"\s*:(?!:)")
        for path, text in files.items():
            for m in quoted.finditer(text):
                if m.start() + 1 not in heard.get(path, ()) and not _in_comment(text, m.start()):
                    return True
        return any(name.startswith(prefix) for prefix in prefixes)

    if any(re.search(r"\bemit(?:Event)?\([^\n]*?`\$\{", text) for text in files.values()):
        return []  # a name that starts with a variable could be any of them
    # `hit-${kind}` and 'hit-' + kind
    prefixes = {
        p for text in files.values()
        for p in re.findall(r"`([A-Za-z0-9_.:-]+)\$\{", text) + re.findall(r"""['"]([A-Za-z0-9_.:-]+)['"]\s*\+""", text)
    }
    return [
        {"path": path, "event": name}
        for path, found in sorted(groups.items())
        for group in found
        if not any(written(m.group(2)) for m in group)
        for name in dict.fromkeys(m.group(2) for m in group)
    ]


def emitted_events(repo: Path, sha: str) -> list[str]:
    return sorted({
        m.group(2) for path, text in _files(Path(repo), sha).items() if _CODE.search(path)
        for m in _EMIT.finditer(text) if not _in_comment(text, m.start())
    })


def new_unmatched_listeners(repo: Path, base: str, head: str) -> list[dict[str, str]]:
    """Those this wave brought. A game may have come with some, and they are not this wave's to pay for."""
    now = unmatched_listeners(repo, head)
    if not now:
        return []
    before = {(m["path"], m["event"]) for m in unmatched_listeners(repo, base)}
    return [dict(t) for t in dict.fromkeys(tuple(m.items()) for m in now if (m["path"], m["event"]) not in before)]


def build_event_repair_tasks(
    wave: int, unmatched: Sequence[Mapping[str, str]], emitted: Sequence[str], *, command: str,
) -> list[WorkerTask]:
    by_path: dict[str, list[str]] = {}
    for item in unmatched:
        by_path.setdefault(item["path"], []).append(item["event"])
    return [
        WorkerTask(
            agent_id=f"w{wave}-repair-event-{i}",
            branch=f"swarm/w{wave}-repair-event-{i}",
            paths=(path,),
            command=command,
            task=(
                f"Event name repair for wave {wave}. You own ONLY `{path}`.\n"
                f"It listens for events that no code in the game emits: {json.dumps(names)}.\n"
                f"Events the game emits: {json.dumps(list(emitted)[:80])}.\n"
                f"Search `src/` for where each thing it waits for really happens. If that code emits another name, listen for "
                f"that name in `{path}` and read the payload fields it sends. If nothing emits it, change nothing for that name: "
                f"do not guess, and do not edit another file. Commit only `{path}`, and only if you changed it."
            ),
            timeout_s=180.0,
        )
        for i, (path, names) in enumerate(list(by_path.items())[:MAX_REPAIRS], 1)
    ]


def critic_block(unmatched: Sequence[Mapping[str, str]]) -> str:
    if not unmatched:
        return ""
    lines = "\n".join(f"- `{m['path']}` waits for `{m['event']}`" for m in unmatched[:12])
    return (
        "\nNo code in the game emits these events, so what waits for them never happens. For each that a player would miss, "
        f"add a `lane_tasks` fix:\n{lines}\n"
    )
