"""CLI entrypoint for Swarm Coordinator (`serve`, `mcp-stdio`, `hook`, `init`, `preflight-merge`, `cloud-board`, `replay`) and unified `swarm-run` (`build | research | paprika`)."""

from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Mapping, Sequence

from swarm_coordinator.cloud_board_server import CloudBoardPool, create_cloud_board_server
from swarm_coordinator.git_http import SessionGitRemote
from swarm_coordinator.git_snoop import resolve_repo_context
from swarm_coordinator.hooks import handle_hook_payload
from swarm_coordinator.mcp_server import create_http_server, serve_stdio
from swarm_coordinator.merge_resolver import build_merge_resolution_brief, start_diff3_merge
from swarm_coordinator.merge_train import CheckpointMergeTrain, RejectionRepairCallback
from swarm_coordinator.middleware import CoordinatorMiddleware
from swarm_coordinator.paprika_swarm import (
    DEFAULT_PAPRIKA_WORKERS,
    PAPRIKA_GAME_PRESETS,
    build_paprika_test_cmd,
    install_paprika_worktree_mcp,
    run_paprika_swarm,
    run_visual_critic,
    scaffold_paprika_game,
)
from swarm_coordinator.replay_bench import run_six_worker_replay
from swarm_coordinator.resolver_agent import make_llm_resolver_callback
from swarm_coordinator.sandbox import LocalWorktreeSandbox, SandboxPolicy
from swarm_coordinator.sandbox_modal import DEFAULT_MODAL_APP, ModalSandboxBackend
from swarm_coordinator.smat_worker_runner import sanitized_oauth_env
from swarm_coordinator.swarm_runner import (
    DEFAULT_CLAUDE_WORKER_TOOLS,
    WorkerTask,
    build_claude_worker_command,
    load_worker_tasks,
    run_swarm,
)
from swarm_coordinator.symbols import extract_file_surface


def _resolve_default_db(explicit_db: Path | None, cwd: Path | None = None) -> tuple[Path | None, Path | None]:
    ctx = resolve_repo_context(cwd or Path.cwd())
    repo_root = ctx.toplevel if ctx is not None else None
    if explicit_db is not None:
        return explicit_db, repo_root
    env_db = os.environ.get("SWARM_COORDINATOR_DB")
    if env_db:
        return Path(env_db), repo_root
    if ctx is not None:
        return ctx.default_db_path, repo_root
    return None, None


def _swarm_run_exit_code(summary: Mapping[str, Any]) -> int:
    if int(summary.get("workers_failed", 0) or 0) > 0:
        return 1
    current_agents = {
        str(r.get("agent_id") or "").strip()
        for r in (summary.get("worker_results") or [])
        if isinstance(r, Mapping) and str(r.get("agent_id") or "").strip()
    }
    repairs = summary.get("rejection_repairs")
    if isinstance(repairs, Mapping):
        rem = [str(a) for a in (repairs.get("remaining_failed") or []) if str(a).strip()]
        if current_agents:
            rem = [a for a in rem if a in current_agents]
        if rem:
            return 1
    train_status = summary.get("train_status")
    if isinstance(train_status, Mapping):
        if int(train_status.get("queued", 0) or 0) > 0:
            return 1
        if int(train_status.get("integrating", 0) or 0) > 0:
            return 1
        if current_agents and isinstance(train_status.get("unresolved_failed_agents"), list):
            if any(str(a) in current_agents for a in train_status["unresolved_failed_agents"]):
                return 1
        elif "unresolved_failed" in train_status:
            if int(train_status.get("unresolved_failed") or 0) > 0:
                return 1
        elif int(train_status.get("failed", 0) or 0) > 0:
            if not (isinstance(repairs, Mapping) and "remaining_failed" in repairs and not repairs["remaining_failed"]):
                return 1
    return 0


def _build_claude_rejection_repair_prompt(ctx: Mapping[str, Any]) -> str:
    agent_id = str(ctx.get("agent_id") or "worker")
    branch = str(ctx.get("branch") or "")
    int_head = str(ctx.get("integration_head") or "")[:12]
    error_codes = [str(c) for c in (ctx.get("error_codes") or []) if str(c).strip()]
    failing_paths = [str(p) for p in (ctx.get("failing_paths") or []) if str(p).strip()]
    delta_paths = [str(p) for p in (ctx.get("delta_paths") or []) if str(p).strip()]
    recheck_error = str(ctx.get("recheck_error") or "").strip()[:4000]
    rejection_error = str(ctx.get("rejection_error") or "").strip()[:1500]

    lines = [
        f"Merge-train rejection repair for worker `{agent_id}`"
        + (f" on branch `{branch}`" if branch else "")
        + (f" (already rebased onto integration head {int_head})" if int_head else "")
        + ".",
        "",
        "After rebasing onto the latest integration head, verification failed with a non-mechanical error.",
        "Fix ONLY the integration/type/signature breakage in the synced worktree so verification passes.",
        "Do NOT revert upstream API changes, do NOT modify unrelated or sealed files, and do NOT run `git commit` or `git push` (the merge train verifies and commits your edits).",
    ]
    if error_codes:
        lines.append(f"Error codes: {', '.join(error_codes)}")
    if failing_paths:
        lines.append(f"Failing paths: {', '.join(failing_paths)}")
    if delta_paths:
        lines.append(f"Worker delta paths: {', '.join(delta_paths)}")
    if recheck_error:
        lines.extend(["", "Post-rebase verification output:", "```", recheck_error, "```"])
    elif rejection_error:
        lines.extend(["", "Rejection error output:", "```", rejection_error, "```"])
    return "\n".join(lines)


def make_claude_rejection_repair_callback(
    *,
    model: str | None = None,
    max_turns: int = 4,
    timeout_s: float = 180.0,
    claude_bin: str = "claude",
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> RejectionRepairCallback:
    """Build a bounded Claude Code OAuth ($0 external API spend) rejection-repair callback."""
    bounded_turns = max(1, int(max_turns))
    bounded_timeout = max(5.0, float(timeout_s))

    def _repair(ctx: dict[str, Any]) -> dict[str, Any]:
        wt = Path(ctx["worktree"]).resolve()
        if not wt.is_dir():
            raise FileNotFoundError(f"Repair worktree does not exist: {wt}")
        clean_env = sanitized_oauth_env()
        if not str(clean_env.get("CLAUDE_CODE_OAUTH_TOKEN") or "").strip():
            raise RuntimeError("CLAUDE_CODE_OAUTH_TOKEN is required for Claude rejection repair pass")
        prompt = _build_claude_rejection_repair_prompt(ctx)
        cmd = [
            claude_bin,
            "-p",
            prompt,
            "--dangerously-skip-permissions",
            "--output-format",
            "json",
            "--max-turns",
            str(bounded_turns),
            "--no-session-persistence",
            "--strict-mcp-config",
        ]
        if model:
            cmd.extend(["--model", str(model)])
        runner = run_cmd or subprocess.run
        proc = runner(
            cmd,
            cwd=str(wt),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=bounded_timeout,
            check=False,
        )
        return {
            "returncode": int(proc.returncode),
            "stdout_tail": (proc.stdout or "")[-400:],
            "stderr_tail": (proc.stderr or "")[-400:],
        }

    return _repair


def build_init_snippets(
    repo_root: Path,
    *,
    db_path: Path | None = None,
    merge_mode: str = "resolver",
) -> dict[str, Any]:
    """Generate drop-in `.mcp.json` and Claude Code / Codex hook snippets for a Git repo."""
    db_args = ["--db", str(db_path)] if db_path else []
    mcp_entry = {
        "mcpServers": {
            "swarm-coordinator": {
                "command": "swarm-coordinator",
                "args": ["mcp-stdio", *db_args],
            }
        }
    }
    def _hook_cmd(event: str) -> str:
        parts = ["swarm-coordinator", "hook", "--event", event, "--merge-mode", merge_mode]
        if db_path:
            parts.extend(["--db", str(db_path)])
        return " ".join(parts)

    claude_hooks = {
        "hooks": {
            "PreToolUse": [{"matcher": "Edit|Write|MultiEdit|Bash", "hooks": [{"type": "command", "command": _hook_cmd("PreToolUse")}]}],
            "PostToolUse": [{"matcher": "Edit|Write|MultiEdit|Read|Grep|Glob|Bash", "hooks": [{"type": "command", "command": _hook_cmd("PostToolUse")}]}],
            "Stop": [{"hooks": [{"type": "command", "command": _hook_cmd("Stop")}]}],
            "SessionEnd": [{"hooks": [{"type": "command", "command": _hook_cmd("SessionEnd")}]}],
        }
    }
    codex_hooks = {
        "hooks": {
            "PreToolUse": [{"hooks": [{"type": "command", "command": _hook_cmd("PreToolUse")}]}],
            "PostToolUse": [{"hooks": [{"type": "command", "command": _hook_cmd("PostToolUse")}]}],
            "Stop": [{"hooks": [{"type": "command", "command": _hook_cmd("Stop")}]}],
        }
    }
    return {
        "repo_root": str(repo_root),
        "shared_db_path": str(db_path) if db_path else "<auto: .git/swarm-coordinator/board.db>",
        "mcp_json": mcp_entry,
        "claude_settings_hooks": claude_hooks,
        "codex_hooks_json": codex_hooks,
    }


_EXISTING_SUBCOMMANDS: frozenset[str] = frozenset({
    "serve",
    "mcp-stdio",
    "hook",
    "init",
    "preflight-merge",
    "merge-plan",
    "train",
    "op",
    "swarm",
    "paprika",
    "sandbox",
    "cloud-board",
    "replay",
    "sidecar",
})


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "run":
        return swarm_run_main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "shadow":
        return swarm_run_main(raw_argv)
    if raw_argv and raw_argv[0] == "sidecar":
        from swarm_coordinator.sidecar import sidecar_cli_main

        return sidecar_cli_main(raw_argv[1:])
    if (
        raw_argv
        and raw_argv[0] not in _EXISTING_SUBCOMMANDS
        and any(tok in ("--list-modes", "--mode") or tok.startswith("--mode=") for tok in raw_argv)
    ):
        return swarm_run_main(raw_argv)

    parser = argparse.ArgumentParser(prog="swarm-coordinator", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="Unified swarm-run entrypoint (`--mode build|research|paprika`, `--list-modes`).")
    sub.add_parser("sidecar", help="Unified Modes 1-3 thin HTTP + MCP sidecar (`serve`, `mcp-stdio`, `hook`, `init`, `read`, `write`, `lease`, `check`).")

    p_serve = sub.add_parser("serve", help="Run the HTTP MCP coordinator and /status page.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--board-id", default="default")
    p_serve.add_argument("--db", type=Path, default=None)
    p_serve.add_argument("--ttl", type=float, default=300.0)
    p_serve.add_argument("--token", default=os.environ.get("SWARM_COORDINATOR_TOKEN"))
    p_serve.add_argument("--trace-path", type=Path, default=None, help="Server-side V1 trace JSONL path (defaults to <db-dir>/session_traces.jsonl).")
    p_serve.add_argument("--no-trace", action="store_true", help="Disable default server-side V1 session_traces.jsonl capture.")
    p_serve.add_argument("--session-git", action="store_true", help="Serve an ephemeral bare Git session remote at /git/session.git behind the same bearer auth.")
    p_serve.add_argument("--session-git-dir", type=Path, default=None, help="Directory holding the ephemeral bare Git session repo (implies --session-git).")
    p_serve.add_argument("--max-agent-usd", type=float, default=None, help="Per-agent LLM spend cap (USD, 0 disables).")
    p_serve.add_argument("--max-swarm-usd", type=float, default=None, help="Swarm-wide LLM spend cap (USD, 0 disables).")
    p_serve.add_argument("--max-turns-per-agent", type=int, default=None, help="Per-agent LLM turn cap (0 disables).")
    p_serve.add_argument("--max-consecutive-failures", type=int, default=None, help="Thrash circuit-breaker consecutive failure cap (default 3).")
    p_serve.add_argument("--oracle-url", default=os.environ.get("SWARM_ORACLE_URL"))
    p_serve.add_argument("--oracle-token", default=os.environ.get("SWARM_ORACLE_TOKEN"))
    p_serve.add_argument("--all-tools", action="store_true", help="Expose all 14 internal MCP tools instead of the 4 minimal s³ tools.")

    p_stdio = sub.add_parser("mcp-stdio", help="Run the MCP coordinator over stdio (auto-shares SQLite WAL board across worktrees).")
    p_stdio.add_argument("--board-id", default="default")
    p_stdio.add_argument("--db", type=Path, default=None)
    p_stdio.add_argument("--ttl", type=float, default=300.0)
    p_stdio.add_argument("--trace-path", type=Path, default=None)
    p_stdio.add_argument("--oracle-url", default=os.environ.get("SWARM_ORACLE_URL"))
    p_stdio.add_argument("--oracle-token", default=os.environ.get("SWARM_ORACLE_TOKEN"))
    p_stdio.add_argument("--all-tools", action="store_true", help="Expose all 14 internal MCP tools instead of the 4 minimal s³ tools.")

    p_hook = sub.add_parser("hook", help="Claude Code / Codex PreToolUse/PostToolUse/Stop/SessionEnd hook adapter.")
    p_hook.add_argument("--event", choices=("PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd"), required=True)
    p_hook.add_argument("--agent", default=None)
    p_hook.add_argument("--db", type=Path, default=None)
    p_hook.add_argument("--ttl", type=float, default=300.0)
    p_hook.add_argument("--url", default=os.environ.get("SWARM_COORDINATOR_URL"))
    p_hook.add_argument("--token", default=os.environ.get("SWARM_COORDINATOR_TOKEN"))
    p_hook.add_argument("--block-high-risk", action="store_true")
    p_hook.add_argument(
        "--block-peer-claimed",
        action="store_true",
        help="Opt-in strict guard: block PreToolUse edits to paths actively claimed or committed on a peer branch.",
    )
    p_hook.add_argument(
        "--merge-mode",
        choices=("worker", "resolver", "train"),
        default=None,
        help="Branch integration mode: 'worker' (manual handoff), 'resolver' (quiet coding + end merge), or 'train' (periodic checkpoint merge train).",
    )
    p_hook.add_argument("--always-footer", action="store_true")
    p_hook.add_argument("--decision-url", default=os.environ.get("SWARM_DECISION_URL"), help=argparse.SUPPRESS)

    p_init = sub.add_parser("init", help="Print ready-to-use .mcp.json and Claude Code/Codex hook snippets for a repo.")
    p_init.add_argument("--repo", type=Path, default=Path.cwd())
    p_init.add_argument("--db", type=Path, default=None)
    p_init.add_argument("--merge-mode", choices=("worker", "resolver", "train"), default="resolver")

    p_merge = sub.add_parser("preflight-merge", help="Run fast ~20ms git merge-tree dry-merge against target branch or peer worktrees.")
    p_merge.add_argument("--repo", type=Path, default=Path.cwd())
    p_merge.add_argument("--agent", default="cli")
    p_merge.add_argument("--target", default=None)
    p_merge.add_argument("--peer-worktree", action="append", default=[])
    p_merge.add_argument("--db", type=Path, default=None)

    p_mplan = sub.add_parser("merge-plan", help="Start a diff3 merge for peer branches and emit a focused resolution brief if conflicted.")
    p_mplan.add_argument("--repo", type=Path, default=Path.cwd())
    p_mplan.add_argument("--base", required=True, help="Base commit/branch shared by peer branches.")
    p_mplan.add_argument("--branches", nargs="+", required=True, help="Committed peer branches to merge sequentially.")
    p_mplan.add_argument("--db", type=Path, default=None)

    p_train = sub.add_parser(
        "train",
        help="Operate the periodic checkpoint merge train (`init`, `enqueue`, `drain`, `watch`, `sync`, `status`, `tombstone`, `hold`, `release`, `triggers`, `lanes`).",
    )
    p_train.add_argument(
        "action",
        choices=("init", "enqueue", "drain", "watch", "sync", "status", "tombstone", "hold", "release", "triggers", "lanes"),
    )
    p_train.add_argument("target", nargs="?", default=None, help="Optional positional argument (e.g. `queue_id` for `tombstone`).")
    p_train.add_argument("--repo", type=Path, default=Path.cwd())
    p_train.add_argument("--worktree", type=Path, default=None, help="Worker worktree path for `enqueue` or `sync`.")
    p_train.add_argument("--agent", default="cli")
    p_train.add_argument("--branch", default="swarm/integration", help="Integration branch name.")
    p_train.add_argument("--base", default="HEAD", help="Base ref for `init`.")
    p_train.add_argument("--remote", default=None, help="Optional Git remote name (e.g. 'origin') for cross-VM fetch/push.")
    p_train.add_argument("--push", action="store_true", help="Push worker branch to `--remote` during `enqueue`.")
    p_train.add_argument("--no-push", action="store_true", help="Skip pushing revert commit to `--remote` during `tombstone`.")
    p_train.add_argument("--queue-id", type=int, default=None, help="Merged checkpoint queue ID for `tombstone`.")
    p_train.add_argument("--invariant-cmd", default="", help="Sticky verification command attached to a `tombstone`.")
    p_train.add_argument("--reason", default="", help="Operator reason for `tombstone` or `hold`.")
    p_train.add_argument("--on-resolver", action="store_true", default=None, help="Arm sync-damper trigger when LLM resolver runs.")
    p_train.add_argument("--no-on-resolver", dest="on_resolver", action="store_false", help="Disarm LLM-resolver sync-damper trigger.")
    p_train.add_argument("--on-path", action="append", default=None, help="Repeatable path glob that trips the sync-damper hold.")
    p_train.add_argument("--on-reject-streak", type=int, default=None, help="Consecutive rejection threshold that trips the sync-damper hold.")
    p_train.add_argument("--batch-size", type=int, default=1, help="Speculative batch size for `drain`/`watch` (default 1; opt-in 2-3 with automatic bisect).")
    p_train.add_argument("--lane", default=None, help="Explicit lane name for `enqueue` or `drain`.")
    p_train.add_argument("--prefix", action="append", default=None, help="Repeatable path prefix for `train lanes` (e.g. --prefix api --prefix ui).")
    p_train.add_argument("--merge-root", action="store_true", help="Promote all green lane heads onto `swarm/integration` (`train lanes --merge-root`).")
    p_train.add_argument("--python", default=sys.executable, help="Python executable for default pytest verification.")
    p_train.add_argument("--test-cmd", default=None, help="Custom verification shell command for `drain`/`watch` (e.g. 'bun test', 'cargo test', 'go test ./...').")
    p_train.add_argument("--no-tests", action="store_true", help="Skip test verification during `drain`/`watch`.")
    p_train.add_argument("--interval", type=float, default=2.0, help="Polling interval in seconds for `train watch`.")
    p_train.add_argument("--max-cycles", type=int, default=None, help="Optional max watch cycles before exiting (useful for tests/cron).")
    p_train.add_argument("--no-auto-sync", action="store_true", help="Disable auto-syncing registered clean local worktrees during `train watch`.")
    p_train.add_argument("--trace-path", type=Path, default=None, help="Server-side V1 trace JSONL path.")
    p_train.add_argument("--resolver-model", default=os.environ.get("SWARM_RESOLVER_MODEL"), help="LLM model for automatic single-pass conflict/semantic repair during `drain` (e.g. 'anthropic/claude-sonnet-5.5').")
    p_train.add_argument("--resolver-effort", choices=("low", "medium", "high"), default="low", help="Initial reasoning effort for `--resolver-model` (escalates low->medium only after a test failure).")
    p_train.add_argument("--resolver-turns", type=int, default=6, help="Max turns for `--resolver-model` per checkpoint.")
    p_train.add_argument("--api-base", default=None, help="Optional OpenAI-compatible chat completions base URL override.")
    p_train.add_argument("--db", type=Path, default=None)

    p_op = sub.add_parser("op", help="Operator control pack (`seal`, `unseal`, `pin-contract`, `datum`, `rules`).")
    p_op.add_argument("action", choices=("seal", "unseal", "pin-contract", "datum", "rules"))
    p_op.add_argument("op_args", nargs="*", help="Positional arguments for the operator action.")
    p_op.add_argument("--repo", type=Path, default=Path.cwd())
    p_op.add_argument("--db", type=Path, default=None)
    p_op.add_argument("--reason", default="", help="Reason attached to `seal` or `pin-contract`.")
    p_op.add_argument("--path", action="append", default=[], help="Repeatable path scope for `op datum`.")
    p_op.add_argument("--evidence", default="", help="Optional provenance evidence for `op datum`.")
    p_op.add_argument("--include-contract", action="store_true", help="Also pin `contract_hash` (in addition to `sig_hash`) in `op pin-contract`.")
    p_op.add_argument("--kind", choices=("seal_test", "pin_contract"), default=None, help="Optional filter for `op rules`.")

    p_swarm = sub.add_parser("swarm", help="Launch and supervise a multi-worker swarm (`run`) with isolated sandboxes + live merge train.")
    p_swarm.add_argument("action", choices=("run",))
    p_swarm.add_argument("--manifest", type=Path, default=None, help="JSON/JSONL manifest of [{agent_id, command, task?, branch?, paths?}].")
    p_swarm.add_argument("--count", type=int, default=0, help="Spawn N homogeneous workers (`worker-1`..`worker-N`) using `--cmd` instead of `--manifest`.")
    p_swarm.add_argument("--cmd", default=None, help="Worker shell command template when using `--count` (receives `$SWARM_AGENT_ID`).")
    p_swarm.add_argument("--claude", action="store_true", help="Run each worker with `claude -p \"$SWARM_TASK\" --dangerously-skip-permissions --output-format json` and auto-install worktree hooks.")
    p_swarm.add_argument("--claude-model", default=None, help="Optional Claude model override when using `--claude`.")
    p_swarm.add_argument("--claude-tools", default=None, help=f"Optional comma-separated Claude Code `--tools` override when using `--claude` (default: `{DEFAULT_CLAUDE_WORKER_TOOLS}`).")
    p_swarm.add_argument("--paprika", action="store_true", help="Attach git-excluded `paprika3d` MCP server per worktree and default `--test-cmd` to fail-closed `paprika3d check --ci`.")
    p_swarm.add_argument("--paprika-bin", default="npx -y paprika3d", help="CLI command for `paprika3d` when using `--paprika`.")
    p_swarm.add_argument("--backend", choices=("local", "modal"), default="local")
    p_swarm.add_argument("--repo", type=Path, default=Path.cwd())
    p_swarm.add_argument("--repo-url", default=None)
    p_swarm.add_argument("--base", default="HEAD")
    p_swarm.add_argument("--branch", default="swarm/integration")
    p_swarm.add_argument("--remote", default=None)
    p_swarm.add_argument("--test-cmd", default=None)
    p_swarm.add_argument("--no-tests", action="store_true")
    p_swarm.add_argument("--resolver-model", default=os.environ.get("SWARM_RESOLVER_MODEL"))
    p_swarm.add_argument("--resolver-effort", choices=("low", "medium", "high"), default="low")
    p_swarm.add_argument("--max-sandboxes", type=int, default=16)
    p_swarm.add_argument("--max-concurrency", type=int, default=None)
    p_swarm.add_argument("--max-lifetime", type=int, default=3600)
    p_swarm.add_argument("--idle-timeout", type=int, default=600)
    p_swarm.add_argument("--max-agent-usd", type=float, default=5.0)
    p_swarm.add_argument("--max-swarm-usd", type=float, default=40.0)
    p_swarm.add_argument("--max-turns-per-agent", type=int, default=40)
    p_swarm.add_argument("--max-consecutive-failures", type=int, default=3)
    p_swarm.add_argument("--allow-insecure-http", action="store_true")
    p_swarm.add_argument("--coordinator-url", default=os.environ.get("SWARM_COORDINATOR_URL"))
    p_swarm.add_argument("--token", default=os.environ.get("SWARM_COORDINATOR_TOKEN"))
    p_swarm.add_argument("--sidecar-profile", choices=("b0-minimal", "legacy-hash"), default="b0-minimal", help="Sidecar runtime profile when running with `--claude` / sidecar enabled (default: b0-minimal).")
    p_swarm.add_argument("--sidecar-url", default=None, help="Optional existing `swarm-sidecar` URL instead of auto-booting one.")
    p_swarm.add_argument("--no-sidecar", action="store_true", help="Disable auto-booting `swarm-sidecar` (useful for uncoordinated A/B baselines).")
    p_swarm.add_argument("--max-rejection-repair-rounds", type=int, default=None, help="Bounded merge-train rejection recovery rounds (defaults to 0 with `--no-sidecar`, 2 otherwise).")
    p_swarm.add_argument("--cleanup", action="store_true", help="Destroy sandboxes automatically after the final merge-train drain.")
    p_swarm.add_argument("--db", type=Path, default=None)
    p_swarm.add_argument("--trace-path", type=Path, default=None)

    p_paprika = sub.add_parser("paprika", help="Paprika Swarm: build 3D three.js games with 8–16 parallel agents (`scaffold`, `run`, `judge`).")
    p_paprika.add_argument("action", choices=("scaffold", "run", "judge"))
    p_paprika.add_argument("--repo", type=Path, default=Path.cwd())
    p_paprika.add_argument("--preset", choices=tuple(sorted(PAPRIKA_GAME_PRESETS)), default=None, help="Optional built-in 3D game brief preset.")
    p_paprika.add_argument("--title", default="", help="Game title for `scaffold`.")
    p_paprika.add_argument("--prompt", default="", help="Game prompt/description for `scaffold`.")
    p_paprika.add_argument("--workers", type=int, default=DEFAULT_PAPRIKA_WORKERS, help="Parallel worker count (1..16, default 8).")
    p_paprika.add_argument("--waves", type=int, default=2, help="Number of parallel build+critic waves for `run`.")
    p_paprika.add_argument("--wave", type=int, default=1, help="Wave number for standalone `judge`.")
    p_paprika.add_argument("--backend", choices=("local", "modal"), default="local")
    p_paprika.add_argument("--repo-url", default=None)
    p_paprika.add_argument("--base", default="HEAD")
    p_paprika.add_argument("--branch", default="swarm/integration")
    p_paprika.add_argument("--paprika-bin", default="npx -y paprika3d")
    p_paprika.add_argument("--test-cmd", default=None)
    p_paprika.add_argument("--no-tests", action="store_true")
    p_paprika.add_argument("--skip-critic", action="store_true")
    p_paprika.add_argument("--claude-model", default=None)
    p_paprika.add_argument("--max-turns", type=int, default=20)
    p_paprika.add_argument("--resolver-model", default=os.environ.get("SWARM_RESOLVER_MODEL"))
    p_paprika.add_argument("--resolver-effort", choices=("low", "medium", "high"), default="low")
    p_paprika.add_argument("--max-agent-usd", type=float, default=3.0)
    p_paprika.add_argument("--max-swarm-usd", type=float, default=25.0)
    p_paprika.add_argument("--max-consecutive-failures", type=int, default=3)
    p_paprika.add_argument("--cleanup", action="store_true")
    p_paprika.add_argument("--db", type=Path, default=None)
    p_paprika.add_argument("--trace-path", type=Path, default=None)

    p_sb = sub.add_parser("sandbox", help="Manage encapsulated worker sandboxes (`up`, `exec`, `list`, `suspend`, `down`).")
    p_sb.add_argument("action", choices=("up", "exec", "list", "suspend", "down"))
    p_sb.add_argument("--backend", choices=("local", "modal"), default="local")
    p_sb.add_argument("--repo", type=Path, default=Path.cwd())
    p_sb.add_argument("--repo-url", default=None, help="Git remote URL to clone inside cloud sandboxes (auto-detected from origin).")
    p_sb.add_argument("--agent", default="worker-1", help="Agent ID for `up`, `exec`, `suspend`, or `down`.")
    p_sb.add_argument("--sandbox-id", default=None, help="Explicit sandbox_id (defaults to `<backend>:<agent>`).")
    p_sb.add_argument("--branch", default=None, help="Feature branch name for `up`.")
    p_sb.add_argument("--base", default="HEAD", help="Base ref for `up`.")
    p_sb.add_argument("--cmd", default=None, help="Shell command for `exec`.")
    p_sb.add_argument("--timeout", type=float, default=120.0, help="Command timeout for `exec`.")
    p_sb.add_argument("--all", action="store_true", help="Destroy all active sandboxes on this backend during `down`.")
    p_sb.add_argument("--max-sandboxes", type=int, default=8)
    p_sb.add_argument("--max-lifetime", type=int, default=3600)
    p_sb.add_argument("--idle-timeout", type=int, default=600)
    p_sb.add_argument("--cpu", type=float, default=0.5)
    p_sb.add_argument("--memory-mb", type=int, default=1024)
    p_sb.add_argument("--image", default="python:3.12-slim", help="Base container image for `--backend modal`.")
    p_sb.add_argument("--modal-app", default=DEFAULT_MODAL_APP, help="Modal app name for `--backend modal`.")
    p_sb.add_argument("--coordinator-url", default=os.environ.get("SWARM_COORDINATOR_URL"))
    p_sb.add_argument("--token", default=os.environ.get("SWARM_COORDINATOR_TOKEN"))
    p_sb.add_argument("--allow-insecure-http", action="store_true", help="Allow plain http:// non-loopback coordinator URL (isolated private VPC only).")

    p_cloud = sub.add_parser("cloud-board", help="Run the single-GPU O(1) neural board oracle server.")
    p_cloud.add_argument("--host", default="127.0.0.1")
    p_cloud.add_argument("--port", type=int, default=8766)
    p_cloud.add_argument("--token", default=os.environ.get("SWARM_ORACLE_TOKEN"))
    p_cloud.add_argument(
        "--hook-token",
        default=os.environ.get("SWARM_DECISION_HOOK_TOKEN"),
        help="Optional read-only bearer token for worker hook routes (/briefing, /decision, /feed, /compile-context).",
    )
    p_cloud.add_argument("--no-torch", action="store_true")
    p_cloud.add_argument("--backend", choices=("neural", "decision"), default="neural")
    p_cloud.add_argument("--delivery", choices=("inline", "inbox"), default="inline")
    p_cloud.add_argument("--shortlister", choices=("bge", "hybrid"), help="Decision retrieval (default: bge).")
    p_cloud.add_argument("--contract-awareness", action="store_true",
                         help="Enable inline peer interface and import-cycle notices (requires Decision hybrid).")
    p_cloud.add_argument("--repo", type=Path, help="Repository containing the commits used for Decision staleness checks.")
    p_cloud.add_argument("--db", type=Path, help="Read the live coordinator SQLite log for the default Decision board.")

    p_replay = sub.add_parser("replay", help="Run the offline 6-worker publish-conflict replay benchmark.")
    p_replay.add_argument("--trace-path", type=Path, default=None)

    args = parser.parse_args(argv)

    if args.command == "serve":
        db_path, repo_root = _resolve_default_db(args.db)
        eff_trace: Path | None = args.trace_path
        if eff_trace is None and not args.no_trace and db_path is not None:
            eff_trace = (db_path.parent / "session_traces.jsonl").resolve()
        mw = CoordinatorMiddleware(
            board_id=args.board_id,
            db_path=db_path,
            ttl_seconds=args.ttl,
            trace_path=eff_trace,
            oracle_url=args.oracle_url,
            oracle_token=args.oracle_token,
            repo_root=repo_root,
        )
        if any(
            v is not None
            for v in (args.max_agent_usd, args.max_swarm_usd, args.max_turns_per_agent, args.max_consecutive_failures)
        ):
            mw.configure_guardrails(
                max_agent_usd=args.max_agent_usd,
                max_swarm_usd=args.max_swarm_usd,
                max_turns_per_agent=args.max_turns_per_agent,
                max_consecutive_failures=args.max_consecutive_failures,
            )
        session_git: SessionGitRemote | None = None
        if args.session_git or args.session_git_dir is not None:
            if repo_root is None:
                raise ValueError("--session-git must be run inside a Git repository.")
            session_git = SessionGitRemote(repo_root, bare_root=args.session_git_dir)
            session_git.ensure_initialized()
        server = create_http_server(
            mw,
            host=args.host,
            port=args.port,
            token=args.token,
            minimal_tools=not args.all_tools,
            session_git=session_git,
        )
        git_note = f", git: /git/{session_git.repo_name}" if session_git is not None else ""
        print(
            f"swarm-coordinator listening on http://{args.host}:{args.port} "
            f"(db: {db_path or ':memory:'}, trace: {eff_trace or 'off'}, status: /status{git_note})",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.shutdown()
        finally:
            mw.close()
        return 0

    if args.command == "mcp-stdio":
        db_path, repo_root = _resolve_default_db(args.db)
        mw = CoordinatorMiddleware(
            board_id=args.board_id,
            db_path=db_path,
            ttl_seconds=args.ttl,
            trace_path=args.trace_path,
            oracle_url=args.oracle_url,
            oracle_token=args.oracle_token,
            repo_root=repo_root,
        )
        try:
            serve_stdio(mw, minimal_tools=not args.all_tools)
        finally:
            mw.close()
        return 0

    if args.command == "hook":
        raw = sys.stdin.read().strip()
        payload = json.loads(raw) if raw else {}
        hook_cwd = Path(str(payload.get("cwd") or Path.cwd()))
        mw: CoordinatorMiddleware | None = None
        snooped_paths = [] if args.decision_url and not args.url else None
        shell_changes = None
        shell_head_changed = False
        if args.decision_url:
            from swarm_coordinator.wave2_hook import apply_decision, decision_hook_token, shell_js_changes

            if snooped_paths is not None and args.event != "PreToolUse":
                shell_changes, shell_head_changed = (
                    shell_js_changes(payload, hook_cwd, args.event, args.agent) or (None, False)
                )
        if not args.url:
            db_path, repo_root = _resolve_default_db(args.db, cwd=hook_cwd)
            mw = CoordinatorMiddleware(db_path=db_path, ttl_seconds=args.ttl, repo_root=repo_root,
                                       snooped_paths=snooped_paths, shell_changes=shell_changes,
                                       shell_head_changed=shell_head_changed)
        try:
            if args.decision_url and args.event == "Stop":
                out = apply_decision(args.decision_url, payload, hook_cwd, args.event, args.agent,
                                     {"continue": True}, token=decision_hook_token(),
                                     snooped_paths=snooped_paths or shell_changes)
                if out.get("decision") != "block":
                    v0_out = handle_hook_payload(
                        payload,
                        event=args.event,
                        agent_id=args.agent,
                        coordinator=mw,
                        url=args.url,
                        token=args.token,
                        block_high_risk=args.block_high_risk,
                        block_peer_claimed=args.block_peer_claimed,
                        silence_on_clean=not args.always_footer,
                        merge_mode=args.merge_mode,
                    )
                    if out.get("additionalContext") and v0_out.get("decision") != "block":
                        v0_out = {**v0_out, "additionalContext": "\n".join(
                            filter(None, (v0_out.get("additionalContext"), out.get("additionalContext")))
                        )}
                    out = v0_out
            else:
                out = handle_hook_payload(
                    payload,
                    event=args.event,
                    agent_id=args.agent,
                    coordinator=mw,
                    url=args.url,
                    token=args.token,
                    block_high_risk=args.block_high_risk,
                    block_peer_claimed=args.block_peer_claimed,
                    silence_on_clean=not args.always_footer,
                    merge_mode=args.merge_mode,
                )
                if args.decision_url:
                    out = apply_decision(args.decision_url, payload, hook_cwd, args.event, args.agent, out,
                                         token=decision_hook_token(), snooped_paths=snooped_paths or shell_changes)
                    if snooped_paths is not None and args.event == "PreToolUse" and out.get("decision") != "block":
                        shell_js_changes(payload, hook_cwd, args.event, args.agent)
            from swarm_coordinator.rcu_hooks import apply_rcu_hook_overlay

            out = apply_rcu_hook_overlay(
                payload,
                result=out,
                event=args.event,
                agent_id=args.agent,
            )
        finally:
            if mw is not None:
                mw.close()
        print(json.dumps(out))
        if out.get("decision") == "block":
            print(out.get("reason", "blocked by swarm-coordinator"), file=sys.stderr)
            return 2
        return 0

    if args.command == "init":
        db_path, repo_root = _resolve_default_db(args.db, cwd=args.repo)
        print(json.dumps(build_init_snippets(repo_root or args.repo.resolve(), db_path=db_path, merge_mode=args.merge_mode), indent=2))
        return 0

    if args.command == "preflight-merge":
        db_path, repo_root = _resolve_default_db(args.db, cwd=args.repo)
        mw = CoordinatorMiddleware(db_path=db_path, repo_root=repo_root)
        try:
            res = mw.on_preflight_merge(
                args.agent,
                args.repo,
                target_ref=args.target,
                peer_worktrees=args.peer_worktree,
            )
        finally:
            mw.close()
        print(json.dumps(res, indent=2))
        return 0 if res.get("clean") else 1

    if args.command == "merge-plan":
        db_path, repo_root = _resolve_default_db(args.db, cwd=args.repo)
        target_repo = repo_root or args.repo.resolve()
        mstate = start_diff3_merge(target_repo, list(args.branches), base_commit=args.base)
        brief = ""
        if not mstate.get("clean") and len(args.branches) >= 2:
            brief = build_merge_resolution_brief(
                target_repo,
                base_commit=args.base,
                branch_a=args.branches[0],
                branch_b=str(mstate.get("conflicted_branch") or args.branches[1]),
                merge_state=mstate,
                db_path=db_path,
            )
        print(json.dumps({"merge_state": mstate, "brief": brief}, indent=2))
        return 0 if mstate.get("clean") else 1

    if args.command == "train":
        db_path, repo_root = _resolve_default_db(args.db, cwd=args.repo)
        target_repo = repo_root or args.repo.resolve()
        train = CheckpointMergeTrain(
            target_repo,
            db_path=db_path,
            integration_branch=args.branch,
            remote=args.remote,
            trace_path=args.trace_path,
        )
        try:
            if args.action == "init":
                wt = train.ensure_worktree(base_ref=args.base)
                print(json.dumps({"integration_worktree": str(wt), **train.status()}, indent=2))
                return 0
            if args.action == "enqueue":
                res = train.enqueue(args.agent, args.worktree or args.repo, push=args.push, lane=args.lane)
                print(json.dumps(res, indent=2))
                return 0 if res.get("queued") or res.get("status") in ("queued", "merged") else 1
            if args.action in ("drain", "watch"):
                resolver_cb = (
                    make_llm_resolver_callback(
                        args.resolver_model,
                        base_url=args.api_base,
                        reasoning_effort=args.resolver_effort,
                        max_turns=args.resolver_turns,
                    )
                    if args.resolver_model
                    else None
                )
                if args.action == "drain":
                    items = train.drain(
                        python_bin=args.python,
                        resolver_fn=resolver_cb,
                        run_tests=not args.no_tests,
                        test_cmd=args.test_cmd,
                        batch_size=args.batch_size,
                        lane=args.lane,
                    )
                    print(json.dumps({"processed": items, "status": train.status()}, indent=2))
                    return 0 if all(i.get("status") != "failed" for i in items) else 1
                try:
                    summary = train.watch(
                        interval_s=args.interval,
                        python_bin=args.python,
                        resolver_fn=resolver_cb,
                        run_tests=not args.no_tests,
                        test_cmd=args.test_cmd,
                        auto_sync_registered=not args.no_auto_sync,
                        max_cycles=args.max_cycles,
                        batch_size=args.batch_size,
                        on_cycle=lambda ev: print(json.dumps(ev), flush=True),
                    )
                except KeyboardInterrupt:
                    summary = {"interrupted": True, "status": train.status()}
                print(json.dumps(summary, indent=2))
                return 0
            if args.action == "tombstone":
                qid = args.queue_id if args.queue_id is not None else (int(args.target) if args.target else None)
                if qid is None:
                    raise ValueError("Provide a merged checkpoint queue_id (`train tombstone <queue_id>` or `--queue-id`).")
                res = train.tombstone(
                    qid,
                    reason=args.reason,
                    invariant_cmd=args.invariant_cmd,
                    push=not args.no_push,
                )
                print(json.dumps(res, indent=2))
                return 0 if res.get("tombstoned") else 1
            if args.action == "hold":
                state, _ = train.board.set_sync_hold(True, reason=args.reason or "operator hold")
                print(json.dumps(state, indent=2))
                return 0
            if args.action == "release":
                state, _ = train.board.set_sync_hold(False)
                print(json.dumps(state, indent=2))
                return 0
            if args.action == "triggers":
                state = train.board.configure_sync_triggers(
                    hold_on_llm_resolver=args.on_resolver,
                    hold_on_paths=args.on_path,
                    hold_on_reject_streak=args.on_reject_streak,
                )
                print(json.dumps(state, indent=2))
                return 0
            if args.action == "lanes":
                out_lanes: dict[str, Any] = {}
                if args.prefix is not None:
                    out_lanes["lane_prefixes"] = train.board.configure_lanes(args.prefix)
                else:
                    out_lanes["lane_prefixes"] = train.board.get_lane_prefixes()
                if args.merge_root:
                    out_lanes["merge_root"] = train.merge_lanes_to_root(
                        python_bin=args.python,
                        run_tests=not args.no_tests,
                        test_cmd=args.test_cmd,
                    )
                out_lanes["lane_heads"] = train.board.get_lane_heads()
                print(json.dumps(out_lanes, indent=2))
                return 0
            if args.action == "sync":
                res = train.sync_worker_worktree(args.agent, args.worktree or args.repo)
                print(json.dumps(res, indent=2))
                return 0 if res.get("synced") else 1
            if args.action == "status":
                print(json.dumps(train.status(), indent=2))
                return 0
        finally:
            train.close()

    if args.command == "op":
        db_path, repo_root = _resolve_default_db(args.db, cwd=args.repo)
        target_repo = repo_root or args.repo.resolve()
        mw = CoordinatorMiddleware(db_path=db_path, repo_root=target_repo)
        try:
            if args.action == "seal":
                if not args.op_args:
                    raise ValueError("Usage: swarm-coordinator op seal <glob> [--reason ...]")
                res = mw.on_add_operator_rule("seal_test", args.op_args[0], reason=args.reason)
                print(json.dumps(res, indent=2))
                return 0
            if args.action == "unseal":
                if not args.op_args:
                    raise ValueError("Usage: swarm-coordinator op unseal <rule_id>")
                res = mw.on_remove_operator_rule(int(args.op_args[0]))
                print(json.dumps(res, indent=2))
                return 0 if res.get("removed") else 1
            if args.action == "pin-contract":
                if not args.op_args:
                    raise ValueError("Usage: swarm-coordinator op pin-contract <path> [symbol] [--include-contract] [--reason ...]")
                rel_path = args.op_args[0].strip().lstrip("./")
                symbol = args.op_args[1].strip() if len(args.op_args) >= 2 else ""
                fp = (target_repo / rel_path).resolve()
                if not fp.is_file():
                    raise ValueError(f"File not found for pin-contract: {fp}")
                surf = extract_file_surface(rel_path, fp.read_text(encoding="utf-8", errors="replace"))
                if symbol:
                    sym_obj = surf.symbol_map().get(symbol)
                    if sym_obj is None:
                        raise ValueError(f"Symbol {symbol!r} not found in {rel_path}")
                    sig_h = sym_obj.sig_hash
                    con_h = sym_obj.contract_hash if args.include_contract else ""
                else:
                    sig_h = surf.api_hash
                    con_h = ""
                res = mw.on_add_operator_rule(
                    "pin_contract",
                    rel_path,
                    symbol=symbol,
                    pinned_sig_hash=sig_h,
                    pinned_contract_hash=con_h,
                    reason=args.reason,
                )
                print(json.dumps(res, indent=2))
                return 0
            if args.action == "datum":
                if len(args.op_args) < 2:
                    raise ValueError("Usage: swarm-coordinator op datum <topic> <claim_text> --path <p> [--evidence ...]")
                topic, claim_text = args.op_args[0], " ".join(args.op_args[1:])
                res = mw.on_pin_datum(topic, claim_text, paths=list(args.path or ()), evidence=args.evidence)
                print(json.dumps(res, indent=2))
                return 0
            if args.action == "rules":
                print(json.dumps(mw.on_list_operator_rules(kind=args.kind), indent=2))
                return 0
        finally:
            mw.close()

    if args.command == "swarm":
        db_path, repo_root = _resolve_default_db(args.db, cwd=args.repo)
        target_repo = repo_root or args.repo.resolve()
        default_cmd = (
            build_claude_worker_command(
                model=args.claude_model,
                max_turns=args.max_turns_per_agent,
                tools=args.claude_tools if args.claude_tools is not None else DEFAULT_CLAUDE_WORKER_TOOLS,
            )
            if args.claude
            else args.cmd
        )
        if args.manifest is not None:
            tasks = load_worker_tasks(args.manifest, default_command=default_cmd)
        elif args.count > 0 and default_cmd:
            tasks = [WorkerTask(agent_id=f"worker-{i}", command=default_cmd) for i in range(1, args.count + 1)]
        else:
            raise ValueError("Provide either `--manifest <file>` or `--count N --cmd '<command>'` (or `--claude`) for `swarm run`.")
        from swarm_coordinator.wave2_hook import decision_sandbox_env_allowlist

        policy = SandboxPolicy(
            env_allowlist=decision_sandbox_env_allowlist(),
            max_sandboxes=args.max_sandboxes,
            max_lifetime_s=args.max_lifetime,
            idle_timeout_s=args.idle_timeout,
            allow_insecure_http=args.allow_insecure_http,
            max_agent_usd=args.max_agent_usd,
            max_swarm_usd=args.max_swarm_usd,
            max_turns_per_agent=args.max_turns_per_agent,
            max_consecutive_failures=args.max_consecutive_failures,
        )
        backend_inst: Any = (
            ModalSandboxBackend(target_repo, repo_url=args.repo_url, policy=policy)
            if args.backend == "modal"
            else LocalWorktreeSandbox(target_repo, policy=policy)
        )
        resolver_cb = (
            make_llm_resolver_callback(args.resolver_model, reasoning_effort=args.resolver_effort)
            if args.resolver_model
            else None
        )
        s_extra: dict[str, str] = {}
        if args.coordinator_url:
            s_extra["SWARM_COORDINATOR_URL"] = args.coordinator_url
        if args.token:
            s_extra["SWARM_COORDINATOR_TOKEN"] = args.token
        eff_test_cmd = args.test_cmd
        if args.paprika and not eff_test_cmd and not args.no_tests:
            eff_test_cmd = build_paprika_test_cmd(paprika_bin=args.paprika_bin)
        eff_max_rejection_repair_rounds = (
            max(0, int(args.max_rejection_repair_rounds))
            if args.max_rejection_repair_rounds is not None
            else (0 if args.no_sidecar else 2)
        )
        repair_cb = (
            make_claude_rejection_repair_callback(model=args.claude_model)
            if (args.claude and args.backend == "local" and not args.no_sidecar and eff_max_rejection_repair_rounds > 0)
            else None
        )
        summary = run_swarm(
            target_repo,
            tasks,
            backend=backend_inst,
            base_ref=args.base,
            integration_branch=args.branch,
            remote=args.remote,
            db_path=db_path,
            trace_path=args.trace_path,
            test_cmd=eff_test_cmd,
            run_tests=not args.no_tests,
            resolver_fn=resolver_cb,
            repair_fn=repair_cb,
            max_rejection_repair_rounds=eff_max_rejection_repair_rounds,
            max_concurrency=args.max_concurrency,
            install_claude_hooks=(args.claude and (not args.no_sidecar or bool(args.coordinator_url))),
            install_paprika_mcp=args.paprika,
            cleanup=args.cleanup,
            extra_env=s_extra,
            use_sidecar=(False if args.no_sidecar else None),
            sidecar_profile=args.sidecar_profile,
            sidecar_url=args.sidecar_url,
        )
        print(json.dumps(summary, indent=2))
        return _swarm_run_exit_code(summary)

    if args.command == "paprika":
        if args.action == "scaffold":
            title = args.title or (PAPRIKA_GAME_PRESETS[args.preset]["title"] if args.preset else "Paprika Swarm Game")
            prompt = args.prompt or (PAPRIKA_GAME_PRESETS[args.preset]["prompt"] if args.preset else title)
            out = scaffold_paprika_game(
                args.repo,
                title=title,
                prompt=prompt,
                workers=args.workers,
                preset=args.preset,
            )
            print(json.dumps(out, indent=2))
            return 0
        db_path, repo_root = _resolve_default_db(args.db, cwd=args.repo)
        target_repo = repo_root or args.repo.resolve()
        if args.action == "judge":
            train = CheckpointMergeTrain(target_repo, db_path=db_path, integration_branch=args.branch, enable_trace=False)
            try:
                int_wt = train.ensure_worktree(base_ref=args.branch)
                install_paprika_worktree_mcp(int_wt, train.git_common_dir)
                res = run_visual_critic(
                    target_repo,
                    integration_worktree=int_wt,
                    wave=args.wave,
                    claude_model=args.claude_model,
                )
            finally:
                train.close()
            print(json.dumps(res, indent=2))
            return 0 if res.get("returncode", 1) == 0 else 1
        from swarm_coordinator.wave2_hook import decision_sandbox_env_allowlist

        policy = SandboxPolicy(
            env_allowlist=decision_sandbox_env_allowlist(),
            max_sandboxes=max(args.workers, DEFAULT_PAPRIKA_WORKERS),
            max_agent_usd=args.max_agent_usd,
            max_swarm_usd=args.max_swarm_usd,
            max_turns_per_agent=args.max_turns,
            max_consecutive_failures=args.max_consecutive_failures,
        )
        p_backend: Any = (
            ModalSandboxBackend(target_repo, repo_url=args.repo_url, policy=policy)
            if args.backend == "modal"
            else LocalWorktreeSandbox(target_repo, policy=policy)
        )
        resolver_cb = (
            make_llm_resolver_callback(args.resolver_model, reasoning_effort=args.resolver_effort)
            if args.resolver_model
            else None
        )
        out = run_paprika_swarm(
            target_repo,
            workers=args.workers,
            waves=args.waves,
            backend=p_backend,
            base_ref=args.base,
            integration_branch=args.branch,
            db_path=db_path,
            trace_path=args.trace_path,
            paprika_bin=args.paprika_bin,
            test_cmd=args.test_cmd,
            run_tests=not args.no_tests,
            claude_model=args.claude_model,
            max_turns=args.max_turns,
            resolver_fn=resolver_cb,
            skip_critic=args.skip_critic,
            max_agent_usd=args.max_agent_usd,
            max_swarm_usd=args.max_swarm_usd,
            max_consecutive_failures=args.max_consecutive_failures,
            cleanup=args.cleanup,
        )
        print(json.dumps(out, indent=2))
        return 0 if all(w["swarm"].get("workers_failed", 0) == 0 for w in out.get("waves", [])) else 1

    if args.command == "sandbox":
        from swarm_coordinator.wave2_hook import decision_sandbox_env_allowlist

        policy = SandboxPolicy(
            env_allowlist=decision_sandbox_env_allowlist(),
            max_sandboxes=args.max_sandboxes,
            max_lifetime_s=args.max_lifetime,
            idle_timeout_s=args.idle_timeout,
            cpu=args.cpu,
            memory_mb=args.memory_mb,
            allow_insecure_http=args.allow_insecure_http,
        )
        backend: Any
        if args.backend == "modal":
            backend = ModalSandboxBackend(
                args.repo,
                repo_url=args.repo_url,
                app_name=args.modal_app,
                base_image=args.image,
                policy=policy,
            )
        else:
            backend = LocalWorktreeSandbox(args.repo, policy=policy)

        extra_env: dict[str, str] = {}
        if args.coordinator_url:
            extra_env["SWARM_COORDINATOR_URL"] = args.coordinator_url
        if args.token:
            extra_env["SWARM_COORDINATOR_TOKEN"] = args.token

        if args.action == "list":
            print(json.dumps([h.to_dict() for h in backend.list_active()], indent=2))
            return 0
        if args.action == "up":
            h = backend.spawn(args.agent, branch=args.branch, base_ref=args.base, extra_env=extra_env)
            print(json.dumps(h.to_dict(), indent=2))
            return 0

        active = backend.list_active()

        def _find_handle() -> Any:
            for item in active:
                if args.sandbox_id and item.sandbox_id == args.sandbox_id:
                    return item
                if not args.sandbox_id and item.agent_id == args.agent:
                    return item
            raise ValueError(f"Sandbox not found for agent={args.agent!r} sandbox_id={args.sandbox_id!r}")

        if args.action == "exec":
            if not args.cmd:
                raise ValueError("--cmd is required for `sandbox exec`")
            h = _find_handle()
            res = backend.exec(h, args.cmd, timeout=args.timeout, extra_env=extra_env)
            print(json.dumps({"returncode": res.returncode, "stdout": res.stdout, "stderr": res.stderr, "timed_out": res.timed_out}, indent=2))
            return res.returncode
        if args.action == "suspend":
            h = _find_handle()
            print(json.dumps(backend.suspend(h), indent=2))
            return 0
        if args.action == "down":
            if args.all:
                out = [backend.destroy(h) for h in active]
                print(json.dumps({"destroyed": out}, indent=2))
                return 0
            h = _find_handle()
            print(json.dumps(backend.destroy(h), indent=2))
            return 0

    if args.command == "cloud-board":
        decision_factory = None
        if args.contract_awareness and (
            args.backend != "decision" or args.shortlister != "hybrid" or args.delivery != "inline" or not args.repo
        ):
            p_cloud.error("--contract-awareness requires --backend decision --shortlister hybrid --delivery inline --repo")
        if args.backend == "decision":
            from swarm_coordinator.decision_board import make_decision_slot_factory

            decision_factory = make_decision_slot_factory(repo=args.repo, db_path=args.db, delivery=args.delivery,
                                                          shortlister=args.shortlister or "bge",
                                                          contract_awareness=args.contract_awareness,
                                                          import_contract_awareness=args.contract_awareness,
                                                          post_merge_ast_repair=False)
        elif args.db or args.repo or args.delivery != "inline" or args.shortlister:
            p_cloud.error("--db, --repo, --shortlister, and inbox delivery require --backend decision")
        pool = CloudBoardPool(use_torch=not args.no_torch, decision_factory=decision_factory)
        server = create_cloud_board_server(
            pool, host=args.host, port=args.port, token=args.token, hook_token=args.hook_token
        )
        print(f"swarm-cloud-board listening on http://{args.host}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.shutdown()
        return 0

    if args.command == "replay":
        print(json.dumps(run_six_worker_replay(trace_path=args.trace_path), indent=2))
        return 0

    return 1


# ---------------------------------------------------------------------------
# Unified Product CLI: `swarm-run --mode build|research|paprika`
# ---------------------------------------------------------------------------

SWARM_RUN_MODES: dict[str, dict[str, Any]] = {
    "build": {
        "name": "build",
        "title": "Mode 1 — Fitted General Software Build Swarm",
        "module": "swarm_coordinator.modes.build_mode",
        "runner": "scripts/run_build_swarm.py",
        "arms": ["build-swarm", "v0", "ab"],
        "shared_state": (
            "Pillars 1-4 on shared CoW HTTP server: Cross-Stack TS/Python RCU overlay, "
            "early-cutoff ABI + contract sync, O(1) symbol leases + dead-end repulsion"
        ),
        "best_for": (
            "Multi-file cross-stack software builds, API/schema upgrades, and parallel "
            "feature work across TS/Python/Go/Rust worktrees (bun/bunx + pytest)"
        ),
    },
    "research": {
        "name": "research",
        "title": "Mode 2 — Fitted Parallel Research Swarm",
        "module": "swarm_coordinator.modes.research_mode",
        "runner": "scripts/run_research_swarm.py",
        "arms": ["research-swarm", "v0", "ab"],
        "shared_state": (
            "64-way sharded CoW ResearchBoard (/research/*, 0 DecisionBoardSlot.lock acq): "
            "source leases, verified claims, contradiction flagging, ruled-out hypotheses, handoffs"
        ),
        "best_for": (
            "Parallel codebase audits, architecture investigations, and hypothesis elimination "
            "with zero duplicate source reads"
        ),
    },
    "paprika": {
        "name": "paprika",
        "title": "Mode 3 — Fitted Paprika3D Game Swarm",
        "module": "swarm_coordinator.modes.paprika_mode",
        "runner": "scripts/run_paprika_swarm.py",
        "arms": ["paprika-swarm", "v0", "ab"],
        "shared_state": (
            "64-way sharded CoW PaprikaSceneBoard (/paprika/*, 0 DecisionBoardSlot.lock acq): "
            "AABB spatial leases, asset/event contracts, scene invariants, dead-end repulsion"
        ),
        "best_for": (
            "Multi-agent 3D Three.js / WebGL vertical slices with shared world geometry, "
            "entity/asset manifests, and event-bus contracts (bun test)"
        ),
    },
}

_FORBIDDEN_PAID_ENV_KEYS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
)


def _strip_paid_api_env_keys() -> None:
    for key in _FORBIDDEN_PAID_ENV_KEYS:
        os.environ.pop(key, None)


def _swarm_coordinator_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _load_mode_script_module(module_name: str) -> Any:
    sc_root = _swarm_coordinator_root()
    scripts_dir = sc_root / "scripts"
    embedding_line_dir = sc_root.parent / "embedding-line"
    for candidate in (scripts_dir, embedding_line_dir):
        if candidate.is_dir():
            cand_str = str(candidate)
            if cand_str not in sys.path:
                sys.path.insert(0, cand_str)
    return importlib.import_module(module_name)


def format_modes_catalog(*, as_json: bool = False) -> str:
    if as_json:
        return json.dumps({"modes": list(SWARM_RUN_MODES.values())}, indent=2)
    lines = ["Available swarm-run modes (Pillars 1-4 shared lock-free HTTP server, $0 Claude Code OAuth):", ""]
    for key in ("build", "research", "paprika"):
        info = SWARM_RUN_MODES[key]
        lines.append(f"  {key:<10} {info['title']}")
        lines.append(f"             Shared state : {info['shared_state']}")
        lines.append(f"             Best for     : {info['best_for']}")
        lines.append(f"             Arms         : {', '.join(info['arms'])}")
        lines.append("")
    return "\n".join(lines).rstrip()


def format_swarm_run_summary(summary: Mapping[str, Any]) -> str:
    """Render concise live telemetry summary for any `swarm-run` mode."""
    mode = str(summary.get("mode") or "unknown")
    arm = str(summary.get("arm") or "—")
    workers = str(summary.get("workers") or "—")
    status = str(summary.get("status") or "UNKNOWN")
    leases_acq = int(summary.get("leases_acquired") or 0)
    collisions_prev = int(summary.get("lease_collisions_prevented") or 0)
    rcu_overlays = int(summary.get("rcu_overlays") or 0)
    handoffs = int(summary.get("handoffs_resolved") or 0)
    http_p95 = float(summary.get("http_p95_ms") or 0.0)
    http_max = float(summary.get("http_max_ms") or 0.0)
    lock_p95 = float(summary.get("lock_wait_p95_ms") or 0.0)
    degraded = int(summary.get("degraded_policy_timeouts") or 0)
    notif_toks = int(summary.get("notification_tokens") or 0)
    barrel_merges = int(summary.get("barrel_merges_resolved") or 0)
    spend = float(summary.get("external_api_spend_usd") or 0.0)
    lines = [
        f"=== swarm-run telemetry summary ({mode}) ===",
        f"  Mode / Arm             : {mode} / {arm}",
        f"  Workers                : {workers}",
        f"  Status (Pass/Fail)     : {status}",
        f"  Leases / Collisions    : {leases_acq} acquired / {collisions_prev} prevented",
        f"  RCU Overlays / Handoffs: {rcu_overlays} overlays / {handoffs} handoffs",
        f"  HTTP p95 / Max         : {http_p95:.2f} ms / {http_max:.2f} ms (degraded timeouts: {degraded})",
        f"  Slot Lock Wait p95     : {lock_p95:.4f} ms",
        f"  Barrel Merges / Notif  : {barrel_merges} resolved / {notif_toks} notif tokens",
        f"  External API Spend     : ${spend:.2f}",
    ]
    if summary.get("output_dir"):
        lines.append(f"  Diagnostic Output      : {summary['output_dir']}")
    return "\n".join(lines)


def _summarize_build_diagnostic(payload: Mapping[str, Any], *, output_dir: Path | None) -> tuple[int, dict[str, Any]]:
    pooled = payload.get("pooled") or {}
    bs = pooled.get("build-swarm") or {}
    rungs = payload.get("rungs") or []
    rung_label = ",".join(str(r.get("n_workers")) for r in rungs) if rungs else "—"
    passed = int(bs.get("composed_passed") or 0)
    total = int(bs.get("rungs_total") or len(rungs))
    status = f"{'PASS' if total > 0 and passed == total else 'FAIL'} ({passed}/{total} build-swarm rungs composed pass)"
    summary = {
        "mode": "build",
        "arm": "ab (v0 vs build-swarm)",
        "workers": f"N={rung_label}",
        "status": status,
        "passed": total > 0 and passed == total,
        "leases_acquired": int(bs.get("leases_acquired") or 0),
        "lease_collisions_prevented": int(bs.get("lease_collisions_prevented") or 0),
        "rcu_overlays": int(bs.get("rcu_read_hits") or 0) + int(bs.get("rcu_check_overlays") or 0),
        "handoffs_resolved": int(bs.get("contracts_published") or 0),
        "http_p95_ms": float(bs.get("max_http_p95_ms") or 0.0),
        "lock_wait_p95_ms": float(bs.get("max_lock_wait_p95_ms") or 0.0),
        "external_api_spend_usd": float(bs.get("external_api_spend_usd") or 0.0),
        "output_dir": str(output_dir) if output_dir else "",
    }
    return (0 if summary["passed"] else 1), summary


def _summarize_build_result(result: Any) -> tuple[int, dict[str, Any]]:
    data = result.to_dict() if hasattr(result, "to_dict") else dict(result)
    tel = data.get("telemetry") or {}
    csm = data.get("cross_stack_match") or {}
    checks = list(data.get("integration_checks") or ())
    worker_results = list(data.get("worker_results") or ())
    merge_results = list(data.get("merge_results") or ())
    passed = bool(data.get("composed_passed"))
    worker_errors = [w for w in worker_results if w.get("error")]
    merge_failures = [m for m in merge_results if not m.get("merged")]
    if csm:
        bun_ok = "PASS" if csm.get("ts_bun_test_passed") else "FAIL"
        py_ok = "PASS" if csm.get("py_pytest_passed") else "FAIL"
        detail = f"bun test {bun_ok}, pytest {py_ok}"
    elif checks:
        n_ok = sum(1 for c in checks if c.get("passed"))
        detail = f"{n_ok}/{len(checks)} integration checks passed"
    else:
        detail = "all worker checks passed" if passed else "worker checks failed"
    if not passed:
        reasons: list[str] = []
        if worker_errors:
            reasons.append(f"{len(worker_errors)}/{len(worker_results)} workers errored")
        if merge_failures:
            reasons.append(f"{len(merge_failures)}/{len(merge_results)} merges failed")
        if reasons:
            detail = f"{detail}; {'; '.join(reasons)}"
    sanitized_workers = [
        {
            "unit_id": str(w.get("unit_id") or ""),
            "agent_id": str(w.get("agent_id") or ""),
            "layer": str(w.get("layer") or ""),
            "role": str(w.get("role") or ""),
            "turns": int(w.get("turns") or 0),
            "edited_paths": list(w.get("edited_paths") or ()),
            "rcu_read_hits": int(w.get("rcu_read_hits") or 0),
            "rcu_check_overlays": int(w.get("rcu_check_overlays") or 0),
            "rcu_publishes": int(w.get("rcu_publishes") or 0),
            "last_check_passed": w.get("last_check_passed"),
            "error": str(w.get("error") or ""),
        }
        for w in worker_results
    ]
    sanitized_checks = [
        {
            "command": list(c.get("command") or ()),
            "returncode": int(c.get("returncode") if c.get("returncode") is not None else (0 if c.get("passed") else 1)),
            "passed": bool(c.get("passed")),
            "elapsed_s": float(c.get("elapsed_s") or 0.0),
        }
        for c in checks
    ]
    summary: dict[str, Any] = {
        "mode": "build",
        "arm": str(data.get("arm") or "build-swarm"),
        "workers": f"N={data.get('n_workers', 0)}",
        "status": f"{'PASS' if passed else 'FAIL'} ({detail})",
        "passed": passed,
        "leases_acquired": int(tel.get("leases_acquired") or 0),
        "lease_collisions_prevented": int(tel.get("lease_collisions_prevented") or 0),
        "rcu_overlays": int(tel.get("rcu_read_hits") or 0) + int(tel.get("rcu_check_overlays") or 0),
        "handoffs_resolved": int(tel.get("contracts_published") or 0),
        "barrel_merges_resolved": int(tel.get("barrel_merges_resolved") or 0),
        "http_p95_ms": float(tel.get("http_p95_ms") or 0.0),
        "http_max_ms": float(tel.get("http_max_ms") or 0.0),
        "degraded_policy_timeouts": int(tel.get("degraded_policy_timeouts") or 0),
        "notification_tokens": int(tel.get("notification_tokens") or 0),
        "lock_wait_p95_ms": float(tel.get("lock_wait_p95_ms") or 0.0),
        "wall_time_s": round(float(data.get("wall_time_s") or 0.0), 2),
        "external_api_spend_usd": float(tel.get("external_api_spend_usd") or 0.0),
        "worker_results": sanitized_workers,
        "merge_results": merge_results,
        "integration_checks": sanitized_checks,
    }
    if tel.get("coordinator_url"):
        summary["coordinator_url"] = str(tel.get("coordinator_url") or "")
        summary["board_id"] = str(tel.get("board_id") or "")
        summary["scoped_tokens_minted"] = int(tel.get("scoped_tokens_minted") or 0)
        summary["scoped_tokens_revoked"] = bool(tel.get("scoped_tokens_revoked"))
        summary["scoped_tokens_revoked_count"] = int(tel.get("scoped_tokens_revoked_count") or 0)
        summary["remote_rcu_telemetry"] = dict(tel.get("remote_rcu_telemetry") or {})
    return (0 if passed else 1), summary


def _summarize_research_report(report: Mapping[str, Any], *, arm: str, output_dir: Path | None) -> tuple[int, dict[str, Any]]:
    pooled = report.get("pooled") or {}
    primary_arm = "research-swarm" if "research-swarm" in pooled else arm
    rs = pooled.get(primary_arm) or {}
    rungs = report.get("rungs") or []
    rung_label = ",".join(str(r.get("n_workers")) for r in rungs) if rungs else "—"
    dup_rate = float(rs.get("duplicate_source_read_rate") or 0.0) * 100.0
    claims = int(rs.get("unique_verified_claims") or 0)
    handoffs = int(rs.get("cross_agent_handoffs_resolved") or 0)
    dup_prev = int(rs.get("duplicate_reads_prevented") or 0)

    total_workers = 0
    errored_workers = 0
    for rung in rungs:
        arms_map = rung.get("arms") or {}
        arm_data = arms_map.get(primary_arm) or {}
        workers_list = arm_data.get("workers") or []
        for w in workers_list:
            total_workers += 1
            if w.get("errors"):
                errored_workers += 1

    all_workers_failed = total_workers > 0 and errored_workers >= total_workers
    no_output_with_errors = errored_workers > 0 and claims == 0
    passed = not all_workers_failed and not no_output_with_errors
    status_detail = (
        f"{dup_rate:.1f}% dup source reads, {claims} unique verified claims"
        if passed
        else f"{errored_workers}/{total_workers} workers errored, {claims} unique verified claims"
    )
    summary = {
        "mode": "research",
        "arm": "ab (v0 vs research-swarm)" if arm == "ab" else arm,
        "workers": f"N={rung_label}",
        "status": f"{'PASS' if passed else 'FAIL'} ({status_detail})",
        "passed": passed,
        "leases_acquired": dup_prev,
        "lease_collisions_prevented": dup_prev,
        "rcu_overlays": 0,
        "handoffs_resolved": handoffs,
        "http_p95_ms": float(rs.get("max_http_p95_ms") or 0.0),
        "lock_wait_p95_ms": float(rs.get("max_lock_wait_p95_ms") or 0.0),
        "external_api_spend_usd": float(rs.get("external_api_spend_usd") or 0.0),
        "output_dir": str(output_dir) if output_dir else "",
    }
    return (0 if passed else 1), summary


def _summarize_paprika_report(report: Mapping[str, Any], *, arm: str, output_dir: Path | None) -> tuple[int, dict[str, Any]]:
    arms = report.get("arms") or {}
    ps = arms.get("paprika-swarm") or arms.get(arm) or {}
    bun_passed = int(ps.get("bun_passed") or 0)
    bun_total = int(ps.get("bun_total") or 0)
    inv_ok = bool(ps.get("scene_invariants_ok"))
    mismatches = int(ps.get("total_mismatches") or 0)
    passed = bun_total > 0 and bun_passed == bun_total and inv_ok and mismatches == 0
    summary = {
        "mode": "paprika",
        "arm": "ab (v0 vs paprika-swarm)" if arm == "ab" else arm,
        "workers": f"N={ps.get('n_workers', 4)}",
        "status": (
            f"{'PASS' if passed else 'FAIL'} "
            f"({bun_passed}/{bun_total} bun test, {mismatches} invariant violations)"
        ),
        "passed": passed,
        "leases_acquired": int(ps.get("leases_acquired") or ps.get("lease_collisions_prevented") or 0),
        "lease_collisions_prevented": int(ps.get("lease_collisions_prevented") or 0),
        "rcu_overlays": 0,
        "handoffs_resolved": int(ps.get("deadends_avoided") or 0),
        "http_p95_ms": float(ps.get("local_http_p95_ms") or 0.0),
        "lock_wait_p95_ms": float(ps.get("lock_wait_p95_ms") or 0.0),
        "external_api_spend_usd": float(report.get("external_api_spend_usd") or 0.0),
        "output_dir": str(output_dir) if output_dir else "",
    }
    return (0 if passed else 1), summary


def _dispatch_build_mode(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    max_turns = args.max_turns if args.max_turns is not None else 10
    model = args.model or "claude-code/sonnet"
    run_diag = (
        bool(args.diagnostic)
        or args.arm == "ab"
        or (
            args.repo is None
            and args.plan_file is None
            and args.plan is None
            and (args.rungs is not None or args.workers is not None)
        )
    )
    if run_diag:
        unsupported = [
            flag
            for flag, value in (
                ("--repo", args.repo),
                ("--plan-file", args.plan_file),
                ("--plan", args.plan),
                ("--visual-url", args.visual_url),
            )
            if value is not None
        ]
        if unsupported:
            if args.diagnostic:
                trigger = "--diagnostic"
            elif args.arm == "ab":
                trigger = "--arm ab"
            else:
                trigger = "diagnostic mode"
            raise ValueError(
                f"build mode {trigger} runs the generated cross-stack fixture and does not support "
                f"{', '.join(unsupported)}; use --arm build-swarm or --arm v0 with --repo and --plan/--plan-file."
            )
        mod = _load_mode_script_module("run_build_swarm")
        rungs_str = str(args.workers) if args.workers is not None else (args.rungs or "4,8")
        rungs = [int(x.strip()) for x in rungs_str.split(",") if x.strip()]
        out_dir = Path(args.output_dir) if args.output_dir else Path(mod.DEFAULT_DIAGNOSTIC_DIR)
        payload = mod.run_ab_diagnostic(
            rungs=rungs,
            output_dir=out_dir,
            model=model,
            max_turns=max_turns,
        )
        return _summarize_build_diagnostic(payload, output_dir=out_dir)

    if not args.repo:
        raise ValueError("build mode requires --repo <path> (with --plan or --plan-file) or --diagnostic")
    if not args.plan_file and not args.plan:
        raise ValueError("build mode requires --plan-file <path> or --plan <text> when --repo is provided")

    mod = _load_mode_script_module("run_build_swarm")

    from swarm_coordinator.modes.build_mode import (
        BuildPlan,
        VisualVerificationConfig,
        decompose_build_plan,
        run_build_swarm,
    )

    mod.require_claude_subscription()
    repo_path = Path(args.repo).resolve()
    raw_plan: str | Mapping[str, Any] = (
        Path(args.plan_file).read_text(encoding="utf-8") if args.plan_file else str(args.plan)
    )
    plan = decompose_build_plan(raw_plan, repo_root=repo_path)
    if args.visual_url:
        plan = BuildPlan(
            plan_id=plan.plan_id,
            title=plan.title,
            summary=plan.summary,
            units=plan.units,
            shared_contract_files=plan.shared_contract_files,
            integration_commands=plan.integration_commands,
            visual_check=VisualVerificationConfig(enabled=True, url=args.visual_url),
            metadata=plan.metadata,
        )
    max_conc = args.workers if args.workers is not None else args.max_concurrency
    result = run_build_swarm(
        repo_path,
        plan,
        arm=args.arm or "build-swarm",
        request_transport=mod.claude_request,
        model=model,
        python_bin=mod._detect_python_bin(),
        max_concurrency=max_conc,
        max_turns=max_turns,
        keep_integration_branch=True,
        coordinator_url=str(getattr(args, "coordinator_url", "") or ""),
        board_id=str(getattr(args, "board_id", "") or ""),
        admin_token=str(getattr(args, "admin_token", "") or ""),
        hook_token=str(getattr(args, "hook_token", "") or ""),
        token_ttl_s=int(getattr(args, "token_ttl_s", 3600) or 3600),
    )
    return _summarize_build_result(result)


def _dispatch_research_mode(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    if getattr(args, "offline_ab", False):
        from swarm_coordinator.modes.research_eval import run_offline_ab_evaluation

        rungs_str = str(args.workers) if args.workers is not None else (args.rungs or "4,8,16,32")
        rungs = tuple(int(tok.strip()) for tok in rungs_str.split(",") if tok.strip())
        report = run_offline_ab_evaluation(rungs=rungs)
        last_key = f"N={rungs[-1]}"
        last_b0 = report["results"][last_key]["arms"]["b0-minimal"]
        summary: dict[str, Any] = {
            "mode": "research",
            "arm": "offline-ab",
            "workers": ",".join(f"N={n}" for n in rungs),
            "status": "PASS" if report["ok"] else "FAIL",
            "passed": bool(report["ok"]),
            "http_p95_ms": float(last_b0["local_http_p95_ms"]),
            "lock_wait_p95_ms": float(last_b0["lock_wait_p95_ms"]),
            "external_api_spend_usd": 0.0,
            "report": report,
        }
        return (0 if report["ok"] else 1), summary

    mod = _load_mode_script_module("run_research_swarm")
    arm = args.arm or "ab"
    rungs_str = str(args.workers) if args.workers is not None else (args.rungs or "4,8")
    out_dir = Path(args.output_dir) if args.output_dir else Path(mod.DEFAULT_OUTPUT_DIR)
    forwarded: list[str] = [
        "--mode",
        arm,
        "--rungs",
        rungs_str,
        "--output-dir",
        str(out_dir),
        "--turn-timeout-s",
        str(args.turn_timeout_s),
    ]
    if args.max_turns is not None:
        forwarded.extend(["--max-turns", str(args.max_turns)])
    if args.repo:
        repo_path = Path(args.repo).resolve()
        direct_ok = (repo_path / "cli.py").is_file() and (repo_path / "modes" / "research_mode.py").is_file()
        nested_pkg = repo_path / "swarm-coordinator" / "src" / "swarm_coordinator"
        nested_ok = (nested_pkg / "cli.py").is_file() and (nested_pkg / "modes" / "research_mode.py").is_file()
        if direct_ok:
            forwarded.extend(["--repo-root", str(repo_path)])
        elif nested_ok:
            forwarded.extend(["--repo-root", str(nested_pkg)])
        else:
            raise ValueError(
                "research mode's built-in audit brief targets swarm-coordinator/src/swarm_coordinator; "
                f"custom --repo '{args.repo}' is not supported without a custom research brief."
            )
    rc = int(mod.main(forwarded))
    diag_json = out_dir / "DIAGNOSTIC.json"
    if diag_json.is_file():
        report = json.loads(diag_json.read_text(encoding="utf-8"))
        summary_rc, summary = _summarize_research_report(report, arm=arm, output_dir=out_dir)
        final_rc = rc if rc != 0 else summary_rc
        if final_rc != 0 and summary.get("passed"):
            summary["passed"] = False
            summary["status"] = f"FAIL (runner exited {final_rc})"
        return final_rc, summary
    return rc, {
        "mode": "research",
        "arm": arm,
        "workers": f"N={rungs_str}",
        "status": "PASS" if rc == 0 else "FAIL",
        "passed": rc == 0,
        "leases_acquired": 0,
        "lease_collisions_prevented": 0,
        "rcu_overlays": 0,
        "handoffs_resolved": 0,
        "http_p95_ms": 0.0,
        "lock_wait_p95_ms": 0.0,
        "external_api_spend_usd": 0.0,
        "output_dir": str(out_dir),
    }


def _dispatch_paprika_mode(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    if bool(getattr(args, "offline_ab", False)):
        from swarm_coordinator.modes.paprika_eval import run_paprika3d_b0_eval

        rungs_str = str(args.workers) if args.workers is not None else (args.rungs or "4,8,16")
        rungs = [int(x.strip()) for x in rungs_str.split(",") if x.strip()]
        repo_path = Path(args.repo).resolve() if args.repo else None
        report = run_paprika3d_b0_eval(
            rungs=rungs,
            repo_path=repo_path,
            live=False,
        )
        b0 = report["pooled"]["b0-minimal"]
        summary = {
            "mode": "paprika3d",
            "arm": "ab (v0 vs b0-minimal vs full-text)",
            "workers": f"N={rungs_str}",
            "status": (
                f"{'PASS' if report['ok'] else 'FAIL'} "
                f"(coord_acc={b0['cross_package_accuracy']:.2f}, "
                f"clean_fps={b0['clean_control_fps']}, "
                f"tok={b0['coordination_tokens']})"
            ),
            "passed": bool(report["ok"]),
            "leases_acquired": 0,
            "lease_collisions_prevented": 0,
            "rcu_overlays": 0,
            "handoffs_resolved": int(b0.get("contracts_synced", 0)),
            "http_p95_ms": float(b0.get("local_http_p95_ms", 0.0)),
            "lock_wait_p95_ms": float(b0.get("lock_wait_p95_ms", 0.0)),
            "external_api_spend_usd": 0.0,
            "report": report,
        }
        return (0 if report["ok"] else 1), summary

    if args.repo is not None:
        from swarm_coordinator.modes.paprika_eval import run_paprika3d_b0_eval

        rungs_str = str(args.workers) if args.workers is not None else (args.rungs or "4,8,16")
        rungs = [int(x.strip()) for x in rungs_str.split(",") if x.strip()]
        model = args.model or "claude-sonnet-4-6"
        if model.startswith("claude-code/"):
            model = model.split("/", 1)[1]
        report = run_paprika3d_b0_eval(
            rungs=rungs,
            repo_path=Path(args.repo).resolve(),
            live=True,
            model=model,
            max_turns=int(args.max_turns if args.max_turns is not None else 4),
            output_dir=Path(args.output_dir) if args.output_dir else None,
        )
        b0 = report["pooled"]["b0-minimal"]
        summary = {
            "mode": "paprika3d",
            "arm": "ab (v0 vs b0-minimal vs full-text)",
            "workers": f"N={rungs_str}",
            "status": (
                f"{'PASS' if report['ok'] else 'FAIL'} "
                f"(tsc+bun={b0['composed_pass_rate']:.2f}, "
                f"coord_acc={b0['cross_package_accuracy']:.2f}, "
                f"clean_fps={b0['clean_control_fps']})"
            ),
            "passed": bool(report["ok"]),
            "leases_acquired": 0,
            "lease_collisions_prevented": 0,
            "rcu_overlays": 0,
            "handoffs_resolved": int(b0.get("contracts_synced", 0)),
            "http_p95_ms": float(b0.get("local_http_p95_ms", 0.0)),
            "lock_wait_p95_ms": float(b0.get("lock_wait_p95_ms", 0.0)),
            "external_api_spend_usd": 0.0,
            "output_dir": str(args.output_dir) if args.output_dir else "",
            "report": report,
        }
        return (0 if report["ok"] else 1), summary

    if args.workers is not None and args.workers != 4:
        raise ValueError(
            f"paprika mode runs a fixed 4-role fixture (N=4); --workers {args.workers} is not supported "
            "(omit --workers or pass --workers 4)."
        )
    if args.rungs is not None:
        parsed_rungs = [x.strip() for x in str(args.rungs).split(",") if x.strip()]
        if parsed_rungs != ["4"]:
            raise ValueError(
                f"paprika mode runs a fixed 4-role fixture (N=4); --rungs {args.rungs!r} is not supported "
                "(omit --rungs or pass --rungs 4)."
            )
    mod = _load_mode_script_module("run_paprika_swarm")
    arm = args.arm or "ab"
    model = args.model or "sonnet"
    if model.startswith("claude-code/"):
        model = model.split("/", 1)[1]
    out_dir = Path(args.output_dir) if args.output_dir else Path(mod.DEFAULT_OUTPUT_DIR)
    forwarded: list[str] = [
        "--mode",
        arm,
        "--model",
        model,
        "--max-turns",
        str(args.max_turns if args.max_turns is not None else 12),
        "--output-dir",
        str(out_dir),
    ]
    rc = int(mod.main(forwarded))
    diag_json = out_dir / "DIAGNOSTIC.json"
    if diag_json.is_file():
        report = json.loads(diag_json.read_text(encoding="utf-8"))
        res_rc, summary = _summarize_paprika_report(report, arm=arm, output_dir=out_dir)
        return (rc if rc != 0 else res_rc), summary
    return rc, {
        "mode": "paprika",
        "arm": arm,
        "workers": "N=4",
        "status": "PASS" if rc == 0 else "FAIL",
        "passed": rc == 0,
        "leases_acquired": 0,
        "lease_collisions_prevented": 0,
        "rcu_overlays": 0,
        "handoffs_resolved": 0,
        "http_p95_ms": 0.0,
        "lock_wait_p95_ms": 0.0,
        "external_api_spend_usd": 0.0,
        "output_dir": str(out_dir),
    }


def build_swarm_run_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="swarm-run",
        description=(
            "Unified Swarm Coordinator product CLI for Modes 1-3 "
            "(build | research | paprika) on the shared Pillar 1-4 lock-free HTTP server."
        ),
    )
    parser.add_argument(
        "--list-modes",
        action="store_true",
        help="List all fitted swarm modes, shared-state mechanisms, and best-fit workloads.",
    )
    parser.add_argument(
        "--mode",
        choices=("build", "research", "paprika", "paprika3d"),
        default=None,
        help="Swarm mode to execute: build (Mode 1), research (Mode 2), or paprika / paprika3d (Mode 3).",
    )
    parser.add_argument(
        "--arm",
        choices=("ab", "v0", "build-swarm", "research-swarm", "paprika-swarm"),
        default=None,
        help="Execution arm (`ab` for A/B diagnostic, or single arm for the selected mode).",
    )
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Run the mode's live $0 Claude Code OAuth A/B diagnostic.",
    )
    parser.add_argument(
        "--offline-ab",
        action="store_true",
        help="Run the $0 offline matched 3-arm A/B evaluation (v0 vs b0-minimal vs full-text, research or paprika3d mode).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Shorthand worker count N (sets single rung N and max concurrency).",
    )
    parser.add_argument(
        "--rungs",
        default=None,
        help="Comma-separated worker rungs for diagnostic runs (e.g. 4 or 4,8).",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="Target git repository path (build mode repo or research mode audit root).",
    )
    parser.add_argument("--plan-file", default=None, help="Path to JSON or Markdown build plan (build mode).")
    parser.add_argument("--plan", default=None, help="Inline natural-language or JSON build plan (build mode).")
    parser.add_argument("--visual-url", default=None, help="Optional URL for visual/browser HTTP 200 + DOM check (build mode).")
    parser.add_argument(
        "--coordinator-url",
        default=os.environ.get("SWARM_COORDINATOR_URL", ""),
        help="Optional remote coordinator base URL (e.g. https://swarm.keeno.dev).",
    )
    parser.add_argument(
        "--board-id",
        default=os.environ.get("SWARM_COORDINATOR_BOARD", ""),
        help="Optional remote board ID (defaults to SWARM_COORDINATOR_BOARD or generated build-<nonce>).",
    )
    parser.add_argument("--admin-token", default="", help="Optional admin token for minting/revoking ephemeral swb1 tokens.")
    parser.add_argument("--hook-token", default="", help="Optional pre-minted board-scoped swb1 hook token.")
    parser.add_argument("--token-ttl-s", type=int, default=3600, help="TTL in seconds for auto-minted swb1 tokens (default: 3600).")
    parser.add_argument("--model", default=None, help="Claude Code model identifier (e.g. claude-code/sonnet or sonnet).")
    parser.add_argument("--max-concurrency", type=int, default=8, help="Max concurrent workers (build mode).")
    parser.add_argument("--max-turns", type=int, default=None, help="Max turns per worker.")
    parser.add_argument("--turn-timeout-s", type=float, default=90.0, help="Per-turn timeout in seconds (research mode).")
    parser.add_argument("--output-dir", type=Path, default=None, help="Directory for DIAGNOSTIC.md/json output.")
    parser.add_argument("--output-json", type=Path, default=None, help="Optional path to write unified telemetry summary JSON.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def swarm_run_main(argv: Sequence[str] | None = None) -> int:
    tokens = list(argv) if argv is not None else list(sys.argv[1:])
    if tokens and tokens[0] == "shadow":
        from swarm_coordinator.shadow_sidecar import shadow_sidecar_main

        return shadow_sidecar_main(tokens[1:], prog="swarm-run shadow")

    parser = build_swarm_run_parser()
    args = parser.parse_args(tokens)

    if args.list_modes:
        print(format_modes_catalog(as_json=bool(args.json)))
        return 0

    if not args.mode:
        parser.error("Provide --mode {build,research,paprika,paprika3d} or --list-modes")

    canonical_mode = "paprika" if args.mode == "paprika3d" else args.mode

    if args.offline_ab and canonical_mode not in ("research", "paprika"):
        parser.error(f"--offline-ab is only supported with --mode research or --mode paprika3d, not --mode {args.mode!r}")

    valid_arms = SWARM_RUN_MODES[canonical_mode]["arms"]
    if args.arm and args.arm not in valid_arms:
        parser.error(f"--arm {args.arm!r} is not valid for --mode {args.mode!r}; choose from {', '.join(valid_arms)}")

    _strip_paid_api_env_keys()

    try:
        if canonical_mode == "build":
            rc, summary = _dispatch_build_mode(args)
        elif canonical_mode == "research":
            rc, summary = _dispatch_research_mode(args)
        elif canonical_mode == "paprika":
            rc, summary = _dispatch_paprika_mode(args)
        else:  # pragma: no cover
            parser.error(f"Unknown mode: {args.mode}")
    except ValueError as exc:
        parser.error(str(exc))

    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(format_swarm_run_summary(summary), flush=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
