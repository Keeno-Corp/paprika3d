"""Multi-worker swarm launcher pairing `SandboxBackend` isolation with a live `CheckpointMergeTrain` daemon.

Runs N isolated workers in parallel (local worktrees on Mac Studio or Modal microVMs in cloud)
while a background `train.watch` thread continuously drains verified checkpoint commits onto
`swarm/integration` and enforces T2b budget/thrash circuit breakers.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import json
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from swarm_coordinator.merge_train import CheckpointMergeTrain, ResolverCallback
from swarm_coordinator.sandbox import SandboxBackend, SandboxHandle

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)


def build_claude_worker_command(
    *,
    model: str | None = None,
    max_turns: int | None = None,
    effort: str | None = None,
    strict_mcp: bool = False,
    mcp_config: str | None = None,
    setting_sources: str | None = None,
    no_session_persistence: bool = False,
    claude_bin: str = "claude",
) -> str:
    """Build a non-interactive Claude Code worker command reading `$SWARM_TASK`."""
    parts = [
        shlex.quote(claude_bin),
        "-p",
        '"$SWARM_TASK"',
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
    ]
    if model:
        parts.extend(["--model", shlex.quote(model)])
    if effort:
        parts.extend(["--effort", shlex.quote(effort)])
    if max_turns and max_turns > 0:
        parts.extend(["--max-turns", str(int(max_turns))])
    if setting_sources:
        parts.extend(["--setting-sources", shlex.quote(setting_sources)])
    if strict_mcp:
        parts.append("--strict-mcp-config")
    if mcp_config:
        parts.extend(["--mcp-config", shlex.quote(mcp_config)])
    if no_session_persistence:
        parts.append("--no-session-persistence")
    return " ".join(parts)


def _parse_claude_result(stdout: str) -> dict[str, Any] | None:
    raw = (stdout or "").strip()
    if not raw:
        return None
    for candidate in (raw, *(line.strip() for line in reversed(raw.splitlines()) if line.strip().startswith("{"))):
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        if isinstance(data, dict) and (data.get("type") == "result"
                                      or any(k in data for k in ("total_cost_usd", "cost_usd", "num_turns"))):
            return data
    return None


def _claude_usage(result: dict[str, Any] | None) -> tuple[float, int] | None:
    if not result or not any(k in result for k in ("total_cost_usd", "cost_usd", "num_turns")):
        return None
    cost = float(result.get("total_cost_usd") or result.get("cost_usd") or 0.0)
    turns = int(result.get("num_turns") or 1)
    return max(0.0, cost), max(0, turns)


def _claude_token_usage(result: dict[str, Any] | None) -> dict[str, int] | None:
    """Extract prompt/cache/output token counts from Claude Code JSON output if present."""
    if not isinstance(result, dict):
        return None
    usage = result.get("usage")
    if isinstance(usage, dict) and any(
        k in usage for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    ):
        return {
            "input_tokens": max(0, int(usage.get("input_tokens") or 0)),
            "cache_creation_input_tokens": max(0, int(usage.get("cache_creation_input_tokens") or 0)),
            "cache_read_input_tokens": max(0, int(usage.get("cache_read_input_tokens") or 0)),
            "output_tokens": max(0, int(usage.get("output_tokens") or 0)),
        }
    model_usage = result.get("modelUsage")
    if isinstance(model_usage, dict) and model_usage:
        inp = create = read = out = 0
        found = False
        for entry in model_usage.values():
            if not isinstance(entry, dict):
                continue
            found = True
            inp += max(0, int(entry.get("inputTokens") or entry.get("input_tokens") or 0))
            create += max(0, int(entry.get("cacheCreationInputTokens") or entry.get("cache_creation_input_tokens") or 0))
            read += max(0, int(entry.get("cacheReadInputTokens") or entry.get("cache_read_input_tokens") or 0))
            out += max(0, int(entry.get("outputTokens") or entry.get("output_tokens") or 0))
        if found:
            return {
                "input_tokens": inp,
                "cache_creation_input_tokens": create,
                "cache_read_input_tokens": read,
                "output_tokens": out,
            }
    return None


def parse_claude_json_usage(stdout: str) -> tuple[float, int] | None:
    """Extract `(cost_usd, turns)` from `claude -p --output-format json` stdout if present."""
    return _claude_usage(_parse_claude_result(stdout))


def install_claude_worktree_hooks(
    worktree: Path,
    git_common_dir: Path,
    *,
    db_path: Path | None,
    agent_id: str,
    python_bin: str = sys.executable,
    merge_mode: str = "train",
    decision_url: str | None = None,
) -> Path:
    """Install git-excluded `.claude/settings.local.json` hooks inside one local worker worktree."""
    exclude_file = git_common_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    if ".claude/settings.local.json" not in existing.splitlines():
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude_file.write_text(existing + prefix + ".claude/settings.local.json\n", encoding="utf-8")

    def _hook_cmd(event: str) -> str:
        parts = [
            f"PYTHONPATH={shlex.quote(_SRC_ROOT)}",
            shlex.quote(python_bin),
            "-m",
            "swarm_coordinator.cli",
            "hook",
            "--event",
            event,
            "--agent",
            shlex.quote(agent_id),
            "--merge-mode",
            shlex.quote(merge_mode),
        ]
        if db_path is not None:
            parts.extend(["--db", shlex.quote(str(db_path))])
        if decision_url:
            parts.extend(["--decision-url", shlex.quote(decision_url)])
        return " ".join(parts)

    settings = {
        "hooks": {
            "PreToolUse": [{"matcher": "Edit|Write|MultiEdit|Bash|Read", "hooks": [{"type": "command", "command": _hook_cmd("PreToolUse")}]}],
            "PostToolUse": [{"matcher": "Edit|Write|MultiEdit|Read|Grep|Glob|Bash", "hooks": [{"type": "command", "command": _hook_cmd("PostToolUse")}]}],
            "PostToolUseFailure": [{"matcher": "Bash", "hooks": [{"type": "command", "command": _hook_cmd("PostToolUseFailure")}]}],
            "Stop": [{"hooks": [{"type": "command", "command": _hook_cmd("Stop")}]}],
            "SessionEnd": [{"hooks": [{"type": "command", "command": _hook_cmd("SessionEnd")}]}],
        }
    }
    target = worktree / ".claude" / "settings.local.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return target


@dataclass(frozen=True)
class WorkerTask:
    """One partitioned task executed inside its own encapsulated worker sandbox."""

    agent_id: str
    command: str
    task: str = ""
    branch: str | None = None
    paths: tuple[str, ...] = ()
    timeout_s: float | None = None


def load_worker_tasks(
    manifest_path: Path | str,
    *,
    default_command: str | None = None,
) -> list[WorkerTask]:
    """Load worker tasks from a JSON list or JSONL manifest file."""
    path = Path(manifest_path)
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    items: list[dict[str, Any]]
    if text.startswith("["):
        raw = json.loads(text)
        if not isinstance(raw, list):
            raise ValueError("Task manifest JSON must be a list of objects.")
        items = [x for x in raw if isinstance(x, dict)]
    else:
        items = [json.loads(line) for line in text.splitlines() if line.strip()]

    tasks: list[WorkerTask] = []
    for idx, item in enumerate(items, start=1):
        agent_id = str(item.get("agent_id") or f"worker-{idx}").strip()
        cmd = str(item.get("command") or item.get("cmd") or default_command or "").strip()
        if not cmd:
            raise ValueError(f"Task {agent_id!r} missing required 'command' field (or pass --claude / --cmd).")
        tasks.append(
            WorkerTask(
                agent_id=agent_id,
                command=cmd,
                task=str(item.get("task") or ""),
                branch=str(item["branch"]).strip() if item.get("branch") else None,
                paths=tuple(str(p) for p in (item.get("paths") or ())),
            )
        )
    return tasks


def _salvage_owned_dirty_edits(
    worktree: Path,
    agent_id: str,
    owned_paths: Sequence[str],
) -> dict[str, Any] | None:
    """Safely salvage syntax-valid uncommitted edits to a worker's explicitly owned files before enqueue."""
    if not owned_paths:
        return None
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(worktree),
        capture_output=True,
        text=True,
        check=False,
    )
    if status.returncode != 0 or not status.stdout.strip():
        return None

    owned_set = {str(p).strip().lstrip("./") for p in owned_paths if str(p).strip()}
    candidates: list[str] = []
    for raw_line in status.stdout.splitlines():
        if len(raw_line) < 4:
            continue
        rel = raw_line[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1].strip()
        rel = rel.lstrip("./")
        if rel in owned_set and (worktree / rel).is_file():
            candidates.append(rel)

    if not candidates:
        return None

    for rel in candidates:
        fp = worktree / rel
        if rel.endswith(".js"):
            chk = subprocess.run(["node", "--check", rel], cwd=str(worktree), capture_output=True, text=True, check=False)
            if chk.returncode != 0:
                return {"salvaged": False, "reason": f"js_syntax_error:{rel}", "detail": (chk.stderr or chk.stdout)[-300:]}
        elif rel.endswith(".json"):
            try:
                json.loads(fp.read_text(encoding="utf-8"))
            except Exception as exc:
                return {"salvaged": False, "reason": f"json_syntax_error:{rel}", "detail": str(exc)[:200]}

    add_res = subprocess.run(["git", "add", "--", *candidates], cwd=str(worktree), capture_output=True, text=True, check=False)
    if add_res.returncode != 0:
        return {"salvaged": False, "reason": "git_add_failed"}
    cm_res = subprocess.run(
        [
            "git",
            "-c",
            f"user.name=Swarm-Salvage-{agent_id}",
            "-c",
            "user.email=salvage@swarm.local",
            "commit",
            "-m",
            f"salvage({agent_id}): commit verified owned edits at worker exit",
        ],
        cwd=str(worktree),
        capture_output=True,
        text=True,
        check=False,
    )
    if cm_res.returncode != 0:
        return {"salvaged": False, "reason": "git_commit_failed", "detail": (cm_res.stderr or cm_res.stdout)[-200:]}
    return {"salvaged": True, "paths": candidates}


def _link_shared_runtime_files(
    repo_root: Path,
    worktree: Path,
    git_common_dir: Path,
    shared_node_modules: Path | None = None,
) -> None:
    """Symlink ignored shared runtime files (`node_modules`, `fx.js`, `geo.js`) into linked worktrees cleanly."""
    candidates: list[tuple[Path, str]] = []
    nm_src = shared_node_modules or (repo_root / "node_modules")
    if nm_src.is_dir():
        candidates.append((nm_src.resolve(), "node_modules"))
    for fname in ("fx.js", "geo.js"):
        src = repo_root / fname
        if src.is_file():
            candidates.append((src.resolve(), fname))
    if not candidates:
        return
    exclude_file = git_common_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    lines = set(existing.splitlines())
    additions = [p for p in ("node_modules/", "fx.js", "geo.js") if p not in lines]
    if additions:
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude_file.write_text(existing + prefix + "\n".join(additions) + "\n", encoding="utf-8")
    for src, rel in candidates:
        dst = worktree / rel
        if not dst.exists() and not dst.is_symlink():
            try:
                dst.symlink_to(src)
            except OSError:
                pass


def _recover_rejected(
    train: CheckpointMergeTrain,
    backend: SandboxBackend,
    handles: Mapping[str, SandboxHandle],
    tasks: Sequence[WorkerTask],
    may_recover: Callable[[], bool],
    *,
    wave_base: str,
    extra_env: Mapping[str, str],
    resolver_fn: ResolverCallback | None,
    python_bin: str | None,
    run_tests: bool,
    test_cmd: str | None,
) -> dict[str, Any]:
    """Tries rejected work again on the game as it now is. If it still fails, its worker gets one short turn to fix it."""
    commands = {task.agent_id: task.command for task in tasks}
    spent: list[tuple[str, float, int]] = []
    tried: set[str] = set()

    def repair(ctx: Mapping[str, Any]) -> None:
        agent = str(ctx["agent_id"])
        paused = train.board.get_guardrail_status(agent)["agents"].get(agent, {}).get("paused")
        if agent in tried or paused or not may_recover():
            return
        tried.add(agent)
        task = (
            "Your work was not added to the game: it fails the check below. This folder now also has the other workers' latest work.\n"
            f"The files you changed: {', '.join(ctx['delta_paths'][:40])}\n"
            "Fix only what makes the check fail. Keep the other workers' changes, and adapt your code to them. Do not commit.\n"
            f"The check said:\n{str(ctx['recheck_error'])[-4000:]}"
        )
        done = backend.exec(handles[agent], commands[agent], timeout=180.0, extra_env={**extra_env, "SWARM_TASK": task})
        usage = _claude_usage(_parse_claude_result(done.stdout) or {})
        if usage is not None:
            spent.append((agent, usage[0], usage[1]))

    try:
        return train.recover_rejected_checkpoints(
            worker_worktrees={agent: Path(handle.workdir) for agent, handle in handles.items()},
            wave_base=wave_base or None, repair_fn=repair, resolver_fn=resolver_fn, python_bin=python_bin or sys.executable,
            run_tests=run_tests, test_cmd=test_cmd,
        )
    finally:
        # Counted last: an agent over its cap is paused, and paused work does not merge.
        for agent, cost, turns in spent:
            train.board.record_agent_usage(agent, cost_usd=cost, turns=turns)


def run_swarm(
    repo_root: Path | str,
    tasks: Sequence[WorkerTask],
    *,
    backend: SandboxBackend,
    base_ref: str = "HEAD",
    integration_branch: str = "swarm/integration",
    remote: str | None = None,
    db_path: Path | str | None = None,
    trace_path: Path | str | None = None,
    test_cmd: str | None = None,
    run_tests: bool = True,
    resolver_fn: ResolverCallback | None = None,
    python_bin: str | None = None,
    watch_interval_s: float = 1.0,
    worker_timeout_s: float = 1800.0,
    max_concurrency: int | None = None,
    auto_enqueue: bool = True,
    install_claude_hooks: bool = False,
    install_paprika_mcp: bool = False,
    paprika_cmd: Sequence[str] | None = None,
    shared_node_modules: Path | None = None,
    cleanup: bool = False,
    extra_env: Mapping[str, str] | None = None,
    decision_url: str | None = None,
    no_commit_retries: int = 1,
    may_recover: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Spawn N isolated workers, run them in parallel with a live merge train, and return a full summary."""
    t0 = time.monotonic()
    task_list = list(tasks)
    if not task_list:
        return {"wall_s": 0.0, "workers_total": 0, "workers_ok": 0, "workers_failed": 0, "workers_paused": 0, "worker_results": []}
    if len(task_list) > backend.policy.max_sandboxes:
        raise RuntimeError(
            f"Requested {len(task_list)} workers exceeds policy.max_sandboxes ({backend.policy.max_sandboxes}); "
            "raise --max-sandboxes explicitly to allow more concurrent sandboxes."
        )

    train = CheckpointMergeTrain(
        repo_root,
        db_path=db_path,
        integration_branch=integration_branch,
        remote=remote,
        trace_path=trace_path,
    )
    int_wt = train.ensure_worktree(base_ref=base_ref)
    wave_base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(int_wt), capture_output=True, text=True, check=False,
    ).stdout.strip()
    if backend.backend_name == "local":
        _link_shared_runtime_files(Path(repo_root).resolve(), int_wt, train.git_common_dir, shared_node_modules)
    pol = backend.policy
    train.board.configure_guardrails(
        max_agent_usd=pol.max_agent_usd,
        max_swarm_usd=pol.max_swarm_usd,
        max_turns_per_agent=pol.max_turns_per_agent,
        max_consecutive_failures=pol.max_consecutive_failures,
    )

    handles: dict[str, SandboxHandle] = {}
    stop_watch = threading.Event()
    watch_summary: dict[str, Any] = {}

    def _watch_loop() -> None:
        nonlocal watch_summary
        watch_kwargs: dict[str, Any] = {
            "interval_s": watch_interval_s,
            "resolver_fn": resolver_fn,
            "run_tests": run_tests,
            "test_cmd": test_cmd,
            "stop_event": stop_watch,
            # Never mutate an active worker's worktree mid-exec; workers sync at clean boundaries
            "auto_sync_registered": False,
        }
        if python_bin:
            watch_kwargs["python_bin"] = python_bin
        watch_summary = train.watch(**watch_kwargs)

    watcher = threading.Thread(target=_watch_loop, name="swarm-train-watch", daemon=True)
    watcher.start()

    worker_results: list[dict[str, Any]] = []
    base_extra = dict(extra_env or {})
    base_extra.setdefault("SWARM_MERGE_MODE", "train")
    if train.db_path is not None and backend.backend_name == "local":
        base_extra.setdefault("SWARM_COORDINATOR_DB", str(train.db_path))

    try:
        # Spawn sandboxes up front so cap violations fail fast before launching partial work
        for wt in task_list:
            w_env = dict(base_extra)
            if wt.task:
                w_env["SWARM_TASK"] = wt.task
            h = backend.spawn(wt.agent_id, branch=wt.branch, base_ref=integration_branch, extra_env=w_env)
            handles[wt.agent_id] = h
            if backend.backend_name == "local":
                _link_shared_runtime_files(Path(repo_root).resolve(), Path(h.workdir), train.git_common_dir, shared_node_modules)
            if install_claude_hooks and backend.backend_name == "local":
                install_claude_worktree_hooks(
                    Path(h.workdir),
                    train.git_common_dir,
                    db_path=train.db_path,
                    agent_id=wt.agent_id,
                    python_bin=python_bin or sys.executable,
                    decision_url=decision_url,
                )
            if install_paprika_mcp and backend.backend_name == "local":
                from swarm_coordinator.paprika_swarm import install_paprika_worktree_mcp

                mcp_kwargs: dict[str, Any] = {}
                if paprika_cmd is not None:
                    mcp_kwargs["paprika_cmd"] = paprika_cmd
                if shared_node_modules is not None:
                    mcp_kwargs["shared_node_modules"] = shared_node_modules
                install_paprika_worktree_mcp(Path(h.workdir), train.git_common_dir, **mcp_kwargs)
            train.board.join(
                wt.agent_id,
                role="worker",
                worktree=h.workdir if backend.backend_name == "local" else "",
                branch=h.branch,
            )

        def _run_one(wt: WorkerTask) -> dict[str, Any]:
            w_t0 = time.monotonic()
            w_started_ts = time.time()
            h = handles[wt.agent_id]
            g = train.board.get_guardrail_status(wt.agent_id)["agents"].get(wt.agent_id, {})
            if g.get("paused"):
                backend.suspend(h)
                return {
                    "agent_id": wt.agent_id,
                    "branch": h.branch,
                    "status": "paused",
                    "pause_reason": g.get("pause_reason", ""),
                    "wall_s": round(time.monotonic() - w_t0, 3),
                }

            w_env = dict(base_extra)
            if wt.task:
                w_env["SWARM_TASK"] = wt.task
            base_head = (
                subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=str(h.workdir),
                    capture_output=True,
                    text=True,
                    check=False,
                ).stdout.strip()
                if backend.backend_name == "local"
                else ""
            )
            no_commit_attempts = 0
            reported_cost: float | None = None
            reported_turns: int | None = None
            # Retries share the worker's single timeout budget instead of restarting it
            deadline = time.monotonic() + (wt.timeout_s or worker_timeout_s)
            while True:
                ex = backend.exec(h, wt.command, timeout=max(1.0, deadline - time.monotonic()), extra_env=w_env)
                if ex.returncode != 0 and not ex.timed_out and "still loading your organization's settings" in ((ex.stdout or "") + (ex.stderr or "")):
                    time.sleep(4.0)
                    ex = backend.exec(h, wt.command, timeout=max(1.0, deadline - time.monotonic()), extra_env=w_env)

                # Salvage verified owned edits if worker hit --max-turns right before `git commit`,
                # and ALWAYS enqueue completed commits BEFORE `record_agent_usage` can retroactively pause the worker!
                salvaged: dict[str, Any] | None = None
                enqueued: dict[str, Any] | None = None
                has_new_commit = False
                if auto_enqueue:
                    if backend.backend_name == "local":
                        salvaged = _salvage_owned_dirty_edits(Path(h.workdir), wt.agent_id, wt.paths)
                        cur_head = subprocess.run(
                            ["git", "rev-parse", "HEAD"],
                            cwd=str(h.workdir),
                            capture_output=True,
                            text=True,
                            check=False,
                        ).stdout.strip()
                        has_new_commit = bool(cur_head and cur_head != base_head)
                        if ex.returncode == 0 or has_new_commit:
                            enqueued = train.enqueue(wt.agent_id, h.workdir, require_clean=False, push=bool(remote))
                    elif remote and ex.returncode == 0:
                        sha_res = backend.exec(h, "git rev-parse HEAD", timeout=30.0)
                        head_sha = sha_res.stdout.strip()
                        if sha_res.returncode == 0 and head_sha:
                            enqueued = train.enqueue_remote_ref(wt.agent_id, h.branch, head_sha, paths=wt.paths)

                claude_result = _parse_claude_result(ex.stdout) or {}
                usage = _claude_usage(claude_result)
                if usage is not None:
                    train.board.record_agent_usage(wt.agent_id, cost_usd=usage[0], turns=usage[1])
                    reported_cost = (reported_cost or 0.0) + usage[0]
                    reported_turns = (reported_turns or 0) + usage[1]

                # An owned-path worker that exits 0 without moving HEAD (e.g. its edit was denied) left only its fork base
                no_commit = bool(
                    backend.backend_name == "local"
                    and auto_enqueue
                    and wt.paths
                    and ex.returncode == 0
                    and not has_new_commit
                    and not (enqueued and enqueued.get("status") in ("queued", "merged"))
                    # Rate-limit wrappers (Paprika) mask transient limits as exit 0 and own their backoff and outcome
                    and wt.agent_id not in getattr(backend, "limited", {})
                )
                if not no_commit or no_commit_attempts >= max(0, int(no_commit_retries)):
                    break
                if deadline - time.monotonic() < 1.0:
                    break
                if train.board.get_guardrail_status(wt.agent_id)["agents"].get(wt.agent_id, {}).get("paused"):
                    break
                no_commit_attempts += 1

            committed_ok = bool(enqueued and (enqueued.get("queued") or enqueued.get("status") in ("queued", "merged")))
            if (ex.returncode != 0 or no_commit) and not committed_ok:
                train.board.record_test(
                    wt.agent_id,
                    passed=False,
                    summary="worker_no_commit" if no_commit else f"worker_exit_{ex.returncode}",
                    paths=list(wt.paths),
                    output=(ex.stderr or ex.stdout)[-1000:],
                )

            g_after = train.board.get_guardrail_status(wt.agent_id)["agents"].get(wt.agent_id, {})
            if g_after.get("paused"):
                backend.suspend(h)
            train.board.release_agent(wt.agent_id, reason="worker_complete")
            if no_commit and not committed_ok:
                eff_status = "no_commit"
            else:
                eff_status = "ok" if (ex.returncode == 0 or committed_ok) else ("paused" if g_after.get("paused") else "failed")
            return {
                "agent_id": wt.agent_id,
                "branch": h.branch,
                "returncode": ex.returncode,
                "timed_out": ex.timed_out,
                "status": eff_status,
                "enqueued": enqueued,
                "salvaged": salvaged,
                "no_commit_retries": no_commit_attempts,
                "stdout_tail": ex.stdout[-400:],
                "stderr_tail": ex.stderr[-400:],
                "wall_s": round(time.monotonic() - w_t0, 3),
                "started_ts": round(w_started_ts, 3),
                "finished_ts": round(time.time(), 3),
                "reported_cost_usd": reported_cost,
                "turns": reported_turns,
                "token_usage": _claude_token_usage(claude_result),
                "claude_error": bool(claude_result.get("is_error") or str(claude_result.get("subtype", "")).startswith("error")),
            }

        workers_pool = max(1, int(max_concurrency or len(task_list)))
        with ThreadPoolExecutor(max_workers=workers_pool) as pool:
            futs = {pool.submit(_run_one, wt): wt for wt in task_list}
            for fut in as_completed(futs):
                worker_results.append(fut.result())

        stop_watch.set()
        watcher.join()
        final_drain_kwargs: dict[str, Any] = {
            "resolver_fn": resolver_fn,
            "run_tests": run_tests,
            "test_cmd": test_cmd,
        }
        if python_bin:
            final_drain_kwargs["python_bin"] = python_bin
        final_drain_count = 0
        while items := train.drain(**final_drain_kwargs):
            final_drain_count += len(items)

        rejection_repairs = None
        if may_recover is not None and may_recover() and backend.backend_name == "local":
            rejection_repairs = _recover_rejected(
                train, backend, handles, task_list, may_recover, wave_base=wave_base,
                extra_env=base_extra, resolver_fn=resolver_fn, python_bin=python_bin, run_tests=run_tests, test_cmd=test_cmd,
            )

        if cleanup:
            for h in handles.values():
                backend.destroy(h)

        worker_results.sort(key=lambda r: str(r.get("agent_id", "")))
        return {
            "wall_s": round(time.monotonic() - t0, 3),
            "workers_total": len(task_list),
            "workers_ok": sum(1 for r in worker_results if r.get("status") == "ok"),
            "workers_failed": sum(1 for r in worker_results if r.get("status") in ("failed", "no_commit")),
            "workers_paused": sum(1 for r in worker_results if r.get("status") == "paused"),
            "workers_no_commit": sum(1 for r in worker_results if r.get("status") == "no_commit"),
            "final_drain_count": final_drain_count,
            "rejection_repairs": rejection_repairs,
            "watch_cycles": int(watch_summary.get("cycles") or 0),
            "train_status": train.status(),
            "guardrails": train.board.get_guardrail_status(),
            "trace_path": str(train.trace_path) if train.trace_path else "",
            "worker_results": worker_results,
        }
    finally:
        stop_watch.set()
        watcher.join(timeout=5.0)
        train.close()
