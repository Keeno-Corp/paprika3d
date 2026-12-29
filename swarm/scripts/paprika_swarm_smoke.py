"""End-to-end live runner for Paprika Swarm 3D game builds on a Devin VM or Mac Studio.

Scaffolds a modular three.js game preset (`tilt-shift-train`, `papercraft-rts`, `diablo-rpg`),
installs `three` once (symlinked cleanly into worktrees so every isolated worktree resolves
`./node_modules/three` with zero duplicate installs), runs `run_paprika_swarm` with 8 (up to 16)
parallel Claude Code workers + fail-closed `paprika3d check --ci` merge-train gating + serialized
visual critic, and writes a durable JSON report.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import sqlite3
import sys
import subprocess
import time
from typing import Any

from swarm_coordinator.paprika_checkpoint import merge_spend_log, restore_wave, sum_spend_events
from swarm_coordinator.paprika_swarm import (
    DEFAULT_PAPRIKA_WORKERS,
    PAPRIKA_GAME_PRESETS,
    build_paprika_test_cmd,
    is_cancelled,
    reset_cancellation,
    run_paprika_swarm,
    scaffold_paprika_game,
    terminate_active_processes,
)


# A git project holding nothing else has no game yet, so it is scaffolded like an empty folder.
_PREPROD_ENTRIES = {
    ".git", ".gitignore", ".DS_Store", "BRIEF.md", "LOOK.md", "CHARACTERS.md", "DESIGN.md",
    "refs", "assets", "paprika3d", "paprika-loop", "paprika-swarm",
}


def _has_game(game_dir: Path) -> bool:
    return any(entry.name not in _PREPROD_ENTRIES for entry in game_dir.iterdir())


def _checkout_final(game_dir: Path, ref: str) -> bool:
    """Switches to paprika-final. An edit of BRIEF.md the swarm never read stays in the working tree."""
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=str(game_dir), capture_output=True, text=True, check=False)

    brief = game_dir / "BRIEF.md"
    edited = brief.read_bytes() if brief.is_file() and git("status", "--porcelain", "--", "BRIEF.md").stdout.strip() else None
    if edited is not None:
        git("checkout", "--", "BRIEF.md")
    ok = git("checkout", "-B", "paprika-final", ref).returncode == 0
    if edited is not None and (not brief.is_file() or brief.read_bytes() != edited):
        brief.write_bytes(edited)
    return ok


def _ensure_three_installed(game_dir: Path) -> None:
    if not (game_dir / "package.json").is_file():
        # The page loads three itself, from a CDN or its own copy. Worktrees still link this folder.
        (game_dir / "node_modules").mkdir(exist_ok=True)
        return
    if (game_dir / "node_modules" / "three" / "build" / "three.module.js").is_file():
        return
    if shutil.which("bun"):
        cmd = ["bun", "install", "--no-save"]
    else:
        cmd = ["npm", "install", "--no-audit", "--no-fund", "--no-package-lock"]
    res = subprocess.run(cmd, cwd=str(game_dir), capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to install three in {game_dir}: {(res.stderr or res.stdout).strip()[:400]}")


def _build_symlinked_test_cmd(
    shared_node_modules: Path, paprika_bin: str, external_contract: Path | None = None, require_checks: bool = True,
) -> str:
    """Ensure `integration-wt` has a symlink to shared `node_modules` before running fail-closed paprika3d check."""
    base_cmd = build_paprika_test_cmd(paprika_bin=paprika_bin, url="index.html", syntax_check=True, external_contract=external_contract, require_checks=require_checks)
    nm = shlex.quote(str(shared_node_modules.resolve()))
    return f"(test -e node_modules || ln -s {nm} node_modules) && {base_cmd}"


def _read_board_telemetry(db_path: Path) -> dict[str, Any]:
    if not db_path.is_file():
        return {}
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        total_events = int(cur.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        total_claims = int(cur.execute("SELECT COUNT(*) FROM claims").fetchone()[0])
        js_bus_claims = int(cur.execute("SELECT COUNT(*) FROM claims WHERE topic = 'js_bus'").fetchone()[0])
        mq_merged = int(cur.execute("SELECT COUNT(*) FROM merge_queue WHERE status = 'merged'").fetchone()[0])
        mq_failed = int(cur.execute("SELECT COUNT(*) FROM merge_queue WHERE status = 'failed'").fetchone()[0])
        alert_rows = int(cur.execute("SELECT COUNT(*) FROM delivered_alerts WHERE alert_key LIKE 'js_bus%'").fetchone()[0])
        return {
            "total_events": total_events,
            "total_claims": total_claims,
            "js_bus_claims": js_bus_claims,
            "js_bus_alerts_fired": alert_rows,
            "merge_queue_merged": mq_merged,
            "merge_queue_failed": mq_failed,
        }
    except Exception as exc:
        return {"error": str(exc)}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=tuple(sorted(PAPRIKA_GAME_PRESETS)), default=None)
    parser.add_argument("--title", default="")
    parser.add_argument("--prompt", default="")
    parser.add_argument("--prompt-file", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=None,
        help="Optional existing paprika-make project folder (preserves BRIEF/LOOK/CHARACTERS/DESIGN/refs/assets in place).",
    )
    parser.add_argument("--bundle-out", type=Path, default=None, help="Optional git bundle path exporting `paprika-final`.")
    parser.add_argument("--mode", choices=("swarm", "solo"), default="swarm")
    parser.add_argument("--harness", choices=("claude", "codex", "agy"), default="claude")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--plateau-recovery", action="store_true")
    parser.add_argument("--blind-ab", action="store_true")
    parser.add_argument("--repeat-finding-threshold", type=int, default=2)
    parser.add_argument("--failed-fix-threshold", type=int, default=2)
    parser.add_argument("--reassess-threshold", type=int, default=3)
    parser.add_argument("--max-reassessments", type=int, default=1)
    parser.add_argument("--workers", type=int, default=DEFAULT_PAPRIKA_WORKERS)
    parser.add_argument("--waves", type=int, default=2)
    parser.add_argument("--structural-recheck", action="store_true",
                        help="Repair new structural caller mismatches after landing; reject promotion if unresolved.")
    parser.add_argument("--start-wave", type=int)
    parser.add_argument("--wave-checkpoint-dir", type=Path)
    parser.add_argument("--resume-bundle", type=Path)
    parser.add_argument("--resume-board-db", type=Path)
    parser.add_argument("--resume-state", type=Path)
    parser.add_argument("--resume-spend-log", type=Path, help="Optional spend-events.jsonl from an interrupted run to merge into --out-dir.")
    parser.add_argument("--minutes", type=float, default=None, help="Optional autonomous loop wall-clock budget in minutes (paprika-loop style).")
    parser.add_argument("--max-waves", type=int, default=None, help="Optional max waves cap when running in autonomous loop mode.")
    parser.add_argument("--target-score", type=float, default=None, help="Optional target score for clean early exit.")
    parser.add_argument("--plateau-waves", type=int, default=2, help="Consecutive non-improving waves before stopping in loop mode.")
    parser.add_argument("--claude-model", default="opus")
    parser.add_argument("--max-turns", type=int, default=18)
    parser.add_argument("--max-agent-usd", type=float)
    parser.add_argument("--max-swarm-usd", type=float, default=25.0)
    parser.add_argument("--flat-wave1", action="store_true", help="Disable staged Stage-1A spine and run flat Wave 1.")
    parser.add_argument("--wave2-mode", choices=("split", "micro", "surgeon", "parallel"), default="split")
    parser.add_argument("--max-wave2-lanes", type=int, default=3)
    parser.add_argument("--worker-timeout-s", type=float, default=480.0)
    parser.add_argument("--heavy-worker-timeout-s", type=float, default=600.0)
    parser.add_argument("--idle-timeout-s", type=float, default=150.0)
    parser.add_argument("--preprod", action="store_true", help="Run Stage 0 headless paprika-make pre-production when sheets are absent.")
    parser.add_argument("--paprika-root", type=Path, default=None, help="Path to local paprika3d checkout (for skills/ and critic.md).")
    parser.add_argument("--style-skills", default="", help="Comma-separated paprika3d style/asset skills matched via route-skills-lib.")
    parser.add_argument("--builder-mcp", action="store_true", help="Enable paprika3d MCP inside Stage-1B/Wave-2 builders.")
    parser.add_argument("--paprika-bin", default="npx -y paprika3d")
    parser.add_argument("--skip-critic", action="store_true")
    parser.add_argument("--disable-critic-promotion", action="store_true")
    parser.add_argument("--worker-command-override")
    parser.add_argument("--critic-command-override")
    parser.add_argument("--gate-command")
    parser.add_argument("--external-contract", type=Path)
    parser.add_argument("--max-429-retries", type=int, default=0)
    parser.add_argument("--min-workers", type=int, default=1)
    parser.add_argument("--no-tests", action="store_true")
    args = parser.parse_args(argv)

    if any((args.resume_bundle, args.resume_board_db, args.resume_state)) and not (
        args.project_dir and args.resume_bundle and args.resume_state
    ):
        parser.error("Resume requires --project-dir, --resume-bundle, and --resume-state")
    if args.external_contract is not None and (args.no_tests or not args.external_contract.is_file()):
        parser.error("--external-contract requires an existing contract file and enabled tests")
    if args.resume_spend_log is not None and not args.resume_spend_log.is_file():
        parser.error(f"--resume-spend-log does not exist: {args.resume_spend_log}")

    # Scrub SWARM_DECISION_ADMIN_TOKEN immediately so dependency installs and child processes never inherit it.
    decision_admin_token = os.environ.pop("SWARM_DECISION_ADMIN_TOKEN", None)

    t0 = time.monotonic()
    out_dir = args.out_dir.resolve()
    eff_workers = 1 if args.mode == "solo" else args.workers
    slug = args.preset or (args.project_dir.resolve().name if args.project_dir is not None else "custom")
    run_tag = f"{slug}-{args.mode}"
    game_dir = args.project_dir.resolve() if args.project_dir is not None else (out_dir / run_tag)
    db_path = out_dir / f"{run_tag}-board.db"
    spend_log_path = out_dir / "spend-events.jsonl"
    requirements_path = out_dir / "requirements.json"
    scratchpad_path = out_dir / "SCRATCHPAD.md"
    state = {}
    if args.resume_bundle:
        if out_dir.is_relative_to(game_dir):
            parser.error("--out-dir for a resumed swarm must be outside --project-dir")
        try:
            state = restore_wave(
                game_dir,
                args.resume_bundle,
                args.resume_state,
                args.resume_board_db,
                db_path,
                args.start_wave,
                requirements_dest=requirements_path,
                scratchpad_dest=scratchpad_path,
                spend_log_dest=spend_log_path,
                experiments_dest=game_dir / "paprika-swarm" / "EXPERIMENTS.json",
            )
        except (ValueError, OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
            parser.error(f"Could not restore swarm checkpoint: {exc}")
    if args.resume_spend_log is not None:
        merge_spend_log(args.resume_spend_log, spend_log_path)
    start_wave = args.start_wave if args.start_wave is not None else (state["wave"] + 1 if state else 1)
    has_git = args.project_dir is not None and (game_dir / ".git").exists()
    existing_project = has_git and _has_game(game_dir)

    prompt_text = args.prompt.strip()
    if args.prompt_file is not None:
        prompt_text = args.prompt_file.read_text(encoding="utf-8").strip()
    if not prompt_text and args.project_dir is not None and (args.project_dir.resolve() / "BRIEF.md").is_file():
        prompt_text = (args.project_dir.resolve() / "BRIEF.md").read_text(encoding="utf-8").strip()
    if not args.preset and not prompt_text and not existing_project:
        parser.error("Provide --preset, --prompt / --prompt-file, or --project-dir containing BRIEF.md.")

    out_dir.mkdir(parents=True, exist_ok=True)
    style_skills = [s.strip() for s in args.style_skills.split(",") if s.strip()]

    title = args.title.strip() or (game_dir.name if args.project_dir is not None else ("Custom Paprika Game" if not args.preset else ""))
    if not existing_project:
        title = scaffold_paprika_game(
            game_dir, title=title, prompt=prompt_text, preset=args.preset,
            workers=DEFAULT_PAPRIKA_WORKERS if args.mode == "solo" else eff_workers,
            preserve_existing_sheets=True, paprika_root=args.paprika_root,
        )["title"]
    if not (args.no_tests and args.worker_command_override and (args.skip_critic or args.critic_command_override)
            and not args.builder_mcp and not args.preprod):
        _ensure_three_installed(game_dir)

    test_cmd = _build_symlinked_test_cmd(game_dir / "node_modules", args.paprika_bin, args.external_contract,
        require_checks=not existing_project or any((game_dir / name).is_file() for name in ("game-tests.json", "game-contract.json")),
    )
    reset_cancellation()
    received_signal: list[int] = []
    prev_handlers: dict[int, Any] = {}

    def _on_signal(signum: int, _frame: Any) -> None:
        if not received_signal:
            received_signal.append(signum)
        # Mark cancellation immediately without taking blocking locks in signal context;
        # active workers wake from cancel_event.wait() and reap their process groups.
        from swarm_coordinator import paprika_swarm as _ps
        _ps._CANCEL_EVENT.set()

    for _sig in (signal.SIGTERM, signal.SIGINT):
        try:
            prev_handlers[_sig] = signal.getsignal(_sig)
            signal.signal(_sig, _on_signal)
        except (ValueError, OSError):
            pass

    try:
        result = run_paprika_swarm(
            game_dir,
            workers=eff_workers,
            waves=args.waves,
            structural_recheck=args.structural_recheck,
            start_wave=start_wave,
            base_ref="HEAD" if has_git else "main",
            db_path=db_path,
            trace_path=out_dir / f"{run_tag}-traces.jsonl",
            paprika_bin=args.paprika_bin,
            test_cmd=test_cmd,
            run_tests=not args.no_tests,
            claude_model=args.claude_model,
            max_turns=args.max_turns,
            skip_critic=args.skip_critic,
            gate_command=args.gate_command,
            critic_promotes_best=not args.disable_critic_promotion and os.environ.get("PAPRIKA_SWARM_CRITIC_PROMOTES_BEST") == "1",
            worker_command_override=args.worker_command_override,
            critic_command_override=args.critic_command_override,
            max_429_retries=args.max_429_retries,
            min_workers=args.min_workers,
            wave_checkpoint_dir=args.wave_checkpoint_dir,
            control_dir=out_dir,
            existing_project=existing_project and args.mode == "swarm",
            check_contract=args.external_contract,
            stock_check=True,
            harness=args.harness,
            run_id=args.run_id or state.get("run_id"),
            plateau_recovery=args.plateau_recovery,
            blind_ab=args.blind_ab,
            repeat_finding_threshold=args.repeat_finding_threshold,
            failed_fix_threshold=args.failed_fix_threshold,
            reassess_threshold=args.reassess_threshold,
            max_reassessments=args.max_reassessments,
            resumed_critique=state.get("critique"),
            resumed_legacy_best=state.get("legacy_best"),
            resumed_merged=int(state.get("merged", 0)) if args.resume_board_db else 0,
            resumed_state=state or None,
            spend_log_path=spend_log_path,
            requirements_path=requirements_path,
            scratchpad_path=scratchpad_path,
            staged_wave1=not args.flat_wave1,
            builder_paprika_mcp=args.builder_mcp,
            wave2_mode=args.wave2_mode,
            max_wave2_lanes=args.max_wave2_lanes,
            worker_timeout_s=args.worker_timeout_s,
            heavy_worker_timeout_s=args.heavy_worker_timeout_s,
            idle_timeout_s=args.idle_timeout_s,
            run_preproduction=args.preprod,
            paprika_root=args.paprika_root,
            style_skills=style_skills,
            minutes=args.minutes,
            max_waves=args.max_waves,
            target_score=args.target_score,
            plateau_waves=args.plateau_waves,
            max_agent_usd=4.0 if args.max_agent_usd is None else args.max_agent_usd,
            review_agent_usd=args.max_agent_usd or 0.0,
            max_swarm_usd=args.max_swarm_usd,
            cleanup=True,
            decision_admin_token=decision_admin_token,
        )
    finally:
        if received_signal or is_cancelled():
            terminate_active_processes(grace_s=2.0)
        for _sig, _prev in prev_handlers.items():
            try:
                signal.signal(_sig, _prev)
            except (ValueError, OSError):
                pass
    if received_signal or is_cancelled():
        return 128 + (received_signal[0] if received_signal else signal.SIGTERM)

    # Materialize final green ref onto `paprika-final` (fail-closed in external_gate mode)
    promotion_mode = str(result.get("promotion_mode") or "coach_only")
    is_gated = promotion_mode == "external_gate"
    best_sha = str(result.get("best_sha") or "")
    gate_approved = (not is_gated) or (bool(best_sha) and result.get("stop_reason") != "rollback_failed")
    pending_sha = None
    if promotion_mode == "legacy_critic" and best_sha:
        live = subprocess.run(["git", "rev-parse", "--verify", "refs/heads/swarm/integration"],
                              cwd=game_dir, capture_output=True, text=True)
        if live.returncode == 0 and live.stdout.strip() != best_sha:
            pending_sha = live.stdout.strip()
    export_ok = False
    if result.get("starting_blocker"):
        gate_approved = False
    if gate_approved:
        final_ref = best_sha or "swarm/integration"
        export_ok = _checkout_final(game_dir, str(final_ref))
        if export_ok and args.bundle_out is not None:
            bundle_path = args.bundle_out.resolve()
            bundle_path.parent.mkdir(parents=True, exist_ok=True)
            bd = subprocess.run(
                ["git", "bundle", "create", str(bundle_path), "paprika-final", *(["refs/heads/swarm/integration"] if pending_sha else [])],
                cwd=str(game_dir),
                capture_output=True,
                text=True,
                check=False,
            )
            export_ok = bd.returncode == 0

    mod_lines: dict[str, int] = {}
    mod_dir = game_dir / "src" / "modules"
    if mod_dir.is_dir():
        for p in sorted(mod_dir.glob("*.js")):
            mod_lines[p.stem] = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
    keypoints_count = 0
    gt_file = game_dir / "game-tests.json"
    if gt_file.is_file():
        try:
            keypoints_count = len(json.loads(gt_file.read_text(encoding="utf-8")).get("keypoints") or ())
        except Exception:
            pass

    critic_usd = sum(
        float(((w.get("critique") or {}).get("usage") or {}).get("cost_usd") or 0.0)
        + float(((w.get("critique") or {}).get("decision_grade") or {}).get("est_usd") or 0.0)
        for w in result["waves"]
    )
    prior_usd = float(state.get("worker_spend_usd", 0)) if args.resume_board_db else 0.0

    def worker_usd_for(wave: dict[str, Any]) -> float:
        return max(0.0, float((wave["swarm"].get("guardrails") or {}).get("swarm_spent_usd") or 0.0) - prior_usd)

    worker_usd = worker_usd_for(result["waves"][-1]) if result["waves"] else 0.0
    net_worker_s = round(sum(float(w["swarm"].get("net_worker_s") or 0.0) for w in result["waves"]), 2)

    report: dict[str, Any] = {
        "preset": args.preset,
        "mode": args.mode,
        "model": args.claude_model,
        "staged_wave1": result.get("staged_wave1"),
        "wave2_mode": result.get("wave2_mode"),
        "title": title,
        "game_dir": str(game_dir),
        "wall_s": round(time.monotonic() - t0, 2),
        "net_worker_s": net_worker_s,
        "worker_usd": round(worker_usd, 4),
        "critic_usd": round(critic_usd, 4),
        "total_usd": round(worker_usd + critic_usd, 4),
        "spend_log_path": str(spend_log_path),
        "spend_summary": sum_spend_events(spend_log_path),
        "run_id": result.get("run_id"),
        "experiments_path": result.get("experiments_path"),
        "metrics": result.get("metrics"),
        "requirements_path": result.get("requirements_path"),
        "scratchpad_path": result.get("scratchpad_path"),
        "requirements_summary": result.get("requirements_summary"),
        "workers": eff_workers,
        "waves_completed": result["waves_completed"],
        "loop_mode": result.get("loop_mode"),
        "promotion_mode": promotion_mode,
        "board_backend": result.get("board_backend"),
        "gate_approved": gate_approved,
        "pending_requests": result.get("pending_requests", 0),
        "starting_check": result.get("starting_check"),
        "starting_blocker": result.get("starting_blocker"),
        "export_ok": export_ok,
        "pending_sha": pending_sha,
        "stop_reason": result.get("stop_reason"),
        "report_md_path": result.get("report_md_path"),
        "best_score": result["best_score"],
        "best_sha": best_sha,
        "promoted_wave": result.get("promoted_wave"),
        "board_db_bytes": result.get("board_db_bytes"),
        "keypoints_count": keypoints_count,
        "total_module_lines": sum(mod_lines.values()),
        "module_lines": mod_lines,
        "board_telemetry": _read_board_telemetry(db_path),
        "waves": [
            {
                "wave": w["wave"],
                "strategy": w.get("strategy"),
                "contributions": w.get("contributions", []),
                "workers_ok": w["swarm"]["workers_ok"],
                "workers_failed": w["swarm"]["workers_failed"],
                "workers_paused": w["swarm"]["workers_paused"],
                "merged": w["merged"],
                "train_failed": w["swarm"]["train_status"].get("failed"),
                "swarm_spent_usd": worker_usd_for(w),
                "rate_limit": w.get("rate_limit"),
                "critic_usage": (w["critique"] or {}).get("usage"),
                "promotion": w.get("promotion"),
                "rolled_back": w.get("rolled_back"),
                **({"structural_mismatches": w["structural_mismatches"]}
                   if "structural_mismatches" in w else {}),
                "decision_telemetry": w.get("decision_telemetry"),
                "board_db_bytes": w.get("board_db_bytes"),
                "wall_s": w["swarm"]["wall_s"],
                "net_worker_s": w["swarm"].get("net_worker_s"),
                "stages": w["swarm"].get("stages"),
                "critic_score": (w["critique"] or {}).get("score") if w.get("critique") else None,
                "opus_score": (w["critique"] or {}).get("opus_score") if w.get("critique") else None,
                "decision_score": ((w["critique"] or {}).get("decision_grade") or {}).get("calibrated_score") if w.get("critique") else None,
                "decision_latency_ms": ((w["critique"] or {}).get("decision_grade") or {}).get("latency_ms") if w.get("critique") else None,
                "decision_checks": (
                    f"{((w['critique'] or {}).get('decision_grade') or {}).get('passed_count')}/{((w['critique'] or {}).get('decision_grade') or {}).get('total_checks')}"
                    if (w.get("critique") or {}).get("decision_grade")
                    else None
                ),
                "decision_improved_over_prev": (((w["critique"] or {}).get("decision_grade") or {}).get("improved_over_prev") or {}).get("prob") if w.get("critique") else None,
                "rob_rollback_to": (w["critique"] or {}).get("rob_rollback_to") if w.get("critique") else None,
                "gate_rollback_to": (w.get("promotion") or {}).get("gate_rollback_to") if w.get("promotion") else None,
                "critic_summary": (w["critique"] or {}).get("summary") if w.get("critique") else None,
                "critic_glitches": (w["critique"] or {}).get("glitches") if w.get("critique") else None,
            }
            for w in result["waves"]
        ],
    }
    report_path = out_dir / f"{run_tag}-report.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if result.get("starting_blocker"):
        print("paprika3d swarm: " + result["starting_blocker"], file=sys.stderr)
        return 1
    if is_gated:
        return 0 if (gate_approved and export_ok) else 1
    return 0 if (export_ok and report["waves"] and all((w["merged"] or 0) > 0 for w in report["waves"])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
