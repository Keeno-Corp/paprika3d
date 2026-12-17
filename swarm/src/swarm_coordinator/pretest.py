"""Private, opt-in workspace receipts for pre-test tool calls."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from swarm_coordinator.git_snoop import resolve_repo_context

CAPTURE_DIR = "SWARM_PRETEST_CAPTURE_DIR"
CAPTURE_BASE = "SWARM_PRETEST_BASE"
_MAX_DIFF_BYTES = 256 * 1024
_SENSITIVE_PATH = re.compile(
    r"(?:^|/)(?:\.env(?:\.[^/]*)?|\.netrc|credentials(?:\.[^/]*)?|id_(?:rsa|ed25519)|[^/]+\.(?:pem|key|p12))$",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(
    r"""(?i)(?:token|password|secret|api[_-]?key)\s*[:=]\s*['"]?[A-Za-z0-9_./+-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"""
)


def capture_id(agent: str, payload: dict) -> str | None:
    tool_id = payload.get("tool_use_id")
    return hashlib.sha256(f"{agent}:{tool_id}".encode()).hexdigest() if tool_id else None


def _contains_secret(text: str) -> bool:
    return bool(_SECRET_VALUE.search(text)) or any(
        len(value) >= 12 and value in text
        for key, value in os.environ.items()
        if any(word in key.upper() for word in ("TOKEN", "SECRET", "PASSWORD", "API_KEY"))
    )


def capture_pretest(directory: Path, cwd: Path, command: str, agent: str, payload: dict) -> None:
    identifier = capture_id(agent, payload) or uuid.uuid4().hex
    record = {"capture_id": identifier, "agent_id": agent, "status": "unavailable"}
    if _contains_secret(command):
        record["status"] = "sensitive_command"
    else:
        record["command"] = command
        try:
            context = resolve_repo_context(cwd)
            if context is not None:
                root = context.toplevel
                record.update(cwd=cwd.resolve().relative_to(root).as_posix(), head=context.head_sha)
                base = os.environ.get(CAPTURE_BASE) or context.head_sha
                record["base_commit"] = base
                with tempfile.TemporaryDirectory(dir=directory) as scratch:
                    env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}

                    def git(*args):
                        return subprocess.run(["git", *args], cwd=root, env=env, check=True, timeout=5,
                                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout

                    git("read-tree", "HEAD")
                    git("add", "--intent-to-add", "--all", "--", ".")
                    diff = ("diff", "--no-ext-diff", "--no-textconv", "--no-color")
                    files = git(*diff, "--name-only", "-z", base, "--").decode(errors="replace").split("\0")
                    if any(_SENSITIVE_PATH.search(path) for path in files):
                        record["status"] = "sensitive_workspace"
                    else:
                        patch = git(*diff, "--binary", "--full-index", base, "--")
                        if len(patch) > _MAX_DIFF_BYTES:
                            record["status"] = "diff_too_large"
                        else:
                            text = patch.decode("utf-8", errors="surrogateescape")
                            if _contains_secret(text):
                                record["status"] = "sensitive_workspace"
                            else:
                                record.update(status="captured", diff=text)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    try:
        fd = os.open(directory / f"{identifier}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
            stream.write("\n")
    except OSError:
        pass
