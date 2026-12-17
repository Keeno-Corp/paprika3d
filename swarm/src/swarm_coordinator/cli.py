"""CLI entrypoint for Swarm Coordinator (`serve`, `mcp-stdio`, `hook`, `init`, `preflight-merge`, `cloud-board`, `replay`)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

from swarm_coordinator.cloud_board_server import CloudBoardPool, create_cloud_board_server
from swarm_coordinator.git_http import SessionGitRemote
from swarm_coordinator.git_snoop import resolve_repo_context
from swarm_coordinator.hooks import handle_hook_payload
from swarm_coordinator.mcp_server import create_http_server, serve_stdio
from swarm_coordinator.merge_resolver import build_merge_resolution_brief, start_diff3_merge
from swarm_coordinator.merge_train import CheckpointMergeTrain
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
from swarm_coordinator.swarm_runner import WorkerTask, build_claude_worker_command, load_worker_tasks, run_swarm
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="swarm-coordinator", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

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
            build_claude_worker_command(model=args.claude_model, max_turns=args.max_turns_per_agent)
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
            max_concurrency=args.max_concurrency,
            install_claude_hooks=args.claude,
            install_paprika_mcp=args.paprika,
            cleanup=args.cleanup,
            extra_env=s_extra,
        )
        print(json.dumps(summary, indent=2))
        return 0 if summary.get("workers_failed", 0) == 0 else 1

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
                                                          import_contract_awareness=args.contract_awareness)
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


if __name__ == "__main__":
    raise SystemExit(main())
