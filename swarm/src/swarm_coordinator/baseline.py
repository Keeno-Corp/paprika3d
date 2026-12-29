"""Classify the incoming revision before spending a wave on an existing game."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from swarm_coordinator.board import DeterministicBoard
from swarm_coordinator.swarm_runner import _link_shared_runtime_files


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True, stderr=subprocess.PIPE).strip()


def failure(stdout):
    """Only a complete deterministic check result can justify spending a repair slot."""
    try:
        data = json.loads(stdout)
        if "outcomes" not in data:
            # The public CLI exposes the full report as text, without the internal outcomes array.
            lines = data["text"].splitlines()
            bad = [line for line in lines if line.startswith("✗ ")]
            if not bad or len(bad) != data["failed"] or not isinstance(data["passed"], int):
                return None
            if any("launch_failed" in line or line.startswith("Stopped:") for line in lines):
                return None
            total = data["passed"] + data["failed"]
            if not any(line.startswith((f"{data['passed']} of {total} saved checks passed in ",
                                        f"{data['passed']} of {total} keypoints passed in ")) for line in lines):
                return None
            if any(not re.match(r"^✗ .+?(?:: | — )\S", line) for line in bad):
                return None
            ids = [m[1] for line in bad if (m := re.match(r"^✗ ([a-zA-Z0-9_.-]{1,60}): ", line))]
            return hashlib.sha256(json.dumps(bad).encode()).digest(), ids[:8]
        rows = data["outcomes"]
        bad = [r for r in rows if r["outcome"] != "passed"]
        if not bad or data["failed"] != len(bad) or data["passed"] != len(rows) - len(bad):
            return None
        if any(r["outcome"] not in ("state_not_realized", "outcome_mismatch", "actions_incomplete")
               or not isinstance(r["detail"], str) or not r["detail"].strip()
               or not isinstance(r["id"], str) for r in bad):
            return None
        ids = [r["id"] for r in bad if re.fullmatch(r"[a-zA-Z0-9_.-]{1,60}", r["id"])]
        # Compare measured values too. Never hand the command output to a model.
        digest = hashlib.sha256(json.dumps(bad, sort_keys=True).encode()).digest()
        return digest, ids[:8]
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def probe(root, sha, command, run, *, until, db_path=None, extra_env=None, shared=None):
    started = time.monotonic()
    def result(status, checks=None):
        return dict(status=status, sha=sha, checks=checks or [], seconds=round(time.monotonic()-started, 3))

    env = {**os.environ, **(extra_env or {})}
    for key in ("VISUAL", "EDITOR", "GIT_EDITOR", "PAGER"):
        env.pop(key, None)
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    commands = [command]
    try:
        if db_path and Path(db_path).is_file():
            board = DeterministicBoard(db_path=Path(db_path))
            try:
                commands.extend(t["invariant_cmd"] for t in board.list_tombstones(limit=100)
                                if str(t.get("invariant_cmd") or "").strip())
            finally:
                board.close()
        first = None
        for _ in range(2):
            with tempfile.TemporaryDirectory(prefix="paprika-start-") as tmp:
                wt = Path(tmp) / "game"
                git(root, "worktree", "add", "--detach", str(wt), sha)
                try:
                    _link_shared_runtime_files(root, wt, Path(tmp), shared)
                    for name in ("fx.d.ts", "navmesh.js"):
                        src, dst = root / name, wt / name
                        if src.is_file() and not src.is_symlink() and not dst.exists() and not dst.is_symlink():
                            shutil.copy2(src, dst)
                    for idx, cmd in enumerate(commands):
                        remaining = until - time.monotonic()
                        if remaining <= 0:
                            return result("timeout")
                        rc, out, _, timed_out = run(cmd, cwd=wt, env=env, timeout_s=remaining, label="starting check")
                        if timed_out or rc in (124, 143):
                            return result("cancelled" if rc == 143 else "timeout")
                        if rc:
                            evidence = failure(out)
                            if first is not None:
                                if evidence and first == (idx, rc, evidence):
                                    return result("reproduced", evidence[1])
                                return result("inconclusive")
                            first = (idx, rc, evidence)
                            break
                    else:
                        return result("inconclusive" if first else "clean")
                finally:
                    git(root, "worktree", "remove", "--force", str(wt))
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return result("unavailable")


def repair_task(root, check, wave, command, timeout, custom=None):
    from swarm_coordinator import recovery
    from swarm_coordinator.swarm_runner import WorkerTask

    sources = [p for p in recovery.list_repo_source_files(root, check["sha"])
               if re.fullmatch(r"(?:src/)?[a-zA-Z0-9_./-]+\.(?:html|[cm]?js|ts)", p)
               and not re.search(r"(?i)(?:^|[./_-])(?:spec|tests?|scripts|contract|config|tools|fixtures)(?:[./_-]|$)", p)]
    # A check name does not grant write access. Only the sole tracked game source is unambiguous.
    if len(sources) != 1 or not git(root, "ls-tree", check["sha"], "--", sources[0]).startswith("100644 "):
        return None
    path = sources[0]
    if custom is not None:
        owners = [t for t in custom(wave) if path in t.paths and t.command == command]
        if len(owners) != 1:
            return None
        timeout = min(timeout, owners[0].timeout_s or timeout)
    aid = f"w{wave}-repair-start"
    return WorkerTask(agent_id=aid, branch="swarm/"+aid, paths=(path,), command=command, timeout_s=timeout,
                      task=f"Repair only the reproducible starting failure in {path}. "
                           "Run the saved checks. Preserve their expectations and user work. "
                           "If a check itself needs correction, report the blocker and do not commit. "
                           "No feature work. Check identifiers: " + json.dumps(check["checks"]))


def within_scope(root, before, after, allowed):
    """Include every committed change, even a rename, deletion or mode-only swap."""
    diff = git(root, "diff", "--no-renames", "--raw", "-z", before, after, "--").split("\0")
    if not diff[-1]:
        diff.pop()
    return bool(diff) and len(diff) % 2 == 0 and all(
        diff[i+1] in allowed and diff[i].startswith(":100644 100644 ") and diff[i].endswith(" M")
        for i in range(0, len(diff), 2))


def inline_game(root, sha):
    """Recognize only pages with a sole editable inline implementation."""
    from swarm_coordinator import recovery
    if recovery.list_repo_source_files(root, sha) != ["index.html"]:
        return False
    if not git(root, "ls-tree", sha, "--", "index.html").startswith("100644 "):
        return False
    try:
        page = git(root, "show", sha + ":index.html")
    except UnicodeError:
        return False
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script\s*>", page, re.I | re.S)
    if any(re.search(r"\bsrc\s*=", attrs, re.I) for attrs, _ in scripts):
        return False
    return any(re.search(r"\b(?:function|const|let|var|class)\s+\w+", body)
               for attrs, body in scripts if not re.search(r"\b(?:json|importmap)\b", attrs, re.I))
