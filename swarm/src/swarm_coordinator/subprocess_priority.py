"""Thread-safe POSIX subprocess CPU deprioritization for worker/test children.

Under high worker concurrency (e.g. N=32 concurrent claude/pytest subprocesses on
4 vCPUs), equal Linux CFS nice values cause CPU-heavy worker/test subprocesses to
preempt the lightweight loopback ``/decision`` HTTP server and parent coordinator
threads, adding 20-26 ms of pre/post-handler wakeup delay to <2 ms HTTP handlers.

Prefixing subprocess argv with POSIX ``nice -n <inc>`` (resolved once via
``shutil.which("nice")``) lowers child scheduling priority before ``exec`` without
using ``preexec_fn`` (which disables ``posix_spawn`` and is unsafe in multi-threaded
Python processes) and without requiring root privileges.
"""

from __future__ import annotations

from functools import lru_cache
import os
import shutil
from typing import Sequence

WORKER_SUBPROCESS_NICE_INCREMENT = 10
_NICE_ENV_VAR = "SWARM_WORKER_SUBPROCESS_NICE"


@lru_cache(maxsize=1)
def _resolve_nice_bin() -> str | None:
    if os.name != "posix":
        return None
    return shutil.which("nice")


def _effective_nice_increment(nice_increment: int | None) -> int:
    if nice_increment is not None:
        raw = int(nice_increment)
    else:
        env_val = os.environ.get(_NICE_ENV_VAR, "").strip()
        if env_val:
            try:
                raw = int(env_val)
            except ValueError:
                raw = WORKER_SUBPROCESS_NICE_INCREMENT
        else:
            raw = WORKER_SUBPROCESS_NICE_INCREMENT
    return max(0, min(19, raw))


def deprioritize_command(
    cmd: Sequence[str],
    *,
    nice_increment: int | None = None,
) -> list[str]:
    """Return ``cmd`` prefixed with POSIX ``nice -n <inc>`` when available.

    Uses ``nice`` (execvp in-place, preserving ``posix_spawn`` and PID) rather than
    ``preexec_fn`` so multi-threaded coordinator worker pools cannot deadlock across
    ``fork()``. Returns a plain ``list[str]`` unchanged on non-POSIX platforms, when
    ``nice`` is unavailable, when already wrapped with ``nice``, or when ``inc <= 0``.
    """
    args = [str(part) for part in cmd]
    if not args:
        return args
    inc = _effective_nice_increment(nice_increment)
    if inc <= 0:
        return args
    nice_bin = _resolve_nice_bin()
    if not nice_bin:
        return args
    if os.path.basename(args[0]) == "nice":
        return args
    if args[0].startswith("-"):
        return [nice_bin, "-n", str(inc), "--", *args]
    return [nice_bin, "-n", str(inc), *args]

