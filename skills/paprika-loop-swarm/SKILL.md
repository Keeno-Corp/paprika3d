---
name: paprika-loop-swarm
description: Run a timed, unattended multi-agent paprika3d swarm loop (parallel git worktrees, Chrome merge gate, polish waves). Initializes new projects via paprika-make's brief phase (or iterates on an existing repo). Burns tokens faster than paprika-loop; confirm first.
---

# Build a three.js game in a multi-agent swarm loop

If you loaded this skill from a natural-language request, confirm the time budget, worker count, spend cap (for Claude Code; wall-clock and wave limits for Codex and Antigravity), and that the person wants to start paid multi-agent sessions before beginning the brief or starting the driver. An explicit `/paprika3d:paprika-loop-swarm` or `$paprika-loop-swarm` is already approval to proceed.

**Token-burn warning:** Running parallel workers (8 by default) consumes tokens and plan/API quota much faster than single-agent `paprika-loop`. Lower `--workers` (for example `--workers 4`), cap `--max-swarm-usd` (Claude Code) or `--minutes` / `--max-waves`, or start with `paprika-loop` when quota is tight.

The swarm driver runs locally on macOS and Linux using Python 3's standard library (Python 3.10+, no `pip` installs, no GPU server, and no System 1 model or Gemini API key required). Each worker runs in its own git worktree, lands through a serialized merge train gated by headless Chrome `paprika3d check --ci`, gives rejected work one more try on the updated game, repairs calls and event names that do not match between workers after each wave (pass `--no-structural-recheck` to disable these repairs), and repeats sighted Chrome polish waves until `--minutes`, `--max-waves`, `--target-score`, or `--plateau-waves` stops cleanly. The highest-scoring verified commit is tagged `paprika-swarm/best` and materialized onto branch `paprika-final`.

- **Supported harnesses:** Claude Code (default), Codex (`--agent codex`, auto-selected for `gpt-*` / `astra*` models; supports `--reasoning-effort low|medium|high|xhigh`), and Antigravity (`--agent agy`, auto-selected for `gemini-*` models). Pass `--billing api` to require a provider API key instead of cached CLI sign-in.
- **Cost bounds:** Claude Code reports authoritative per-session USD spend, so `--max-swarm-usd` (default `25`) and `--max-agent-usd` (default `4`) are enforced automatically. Codex and Antigravity do not report authoritative USD costs; bound them with `--minutes` and `--max-waves` (if you pass `--max-*-usd` with Codex or Antigravity, you must also pass `--allow-unmetered` to acknowledge unmetered execution).
- **System 1 models are strictly optional and OFF by default:** Coordination defaults to local deterministic SQLite (`deterministic-sqlite`) and the sighted Chrome agent critic alone, even if `GEMINI_API_KEY` is in the shell. Pass `--system1` to opt into multimodal checklist grading when `GEMINI_API_KEY` is configured (falling back cleanly to the agent critic if unavailable), or `--decision-url http://127.0.0.1:<port>/decision` to connect an external local decision server.
- **Enterprise lockdown:** Locked-down enterprise builds, Paprika Studio's agents included, disable the public `swarm` command. In Paprika Studio, write `BRIEF.md`, then ask the person to start the swarm from the **Swarms** screen, which also shows each wave.

Outside Claude Code (an `npx skills add` install or Antigravity, where `${CLAUDE_PLUGIN_ROOT}` is not set), `${CLAUDE_PLUGIN_ROOT}/skills/` is `../`, the folder this skill's folder is in (and Antigravity plugins set `PLUGIN_ROOT`).

1. **Initialize with `paprika-make` first (unless iterating on an existing project):**
   - **New game or 3D page (no existing project in the folder):** Always preface `paprika-loop-swarm` with the brief phase of `paprika-make` (`${CLAUDE_PLUGIN_ROOT}/skills/paprika-make/SKILL.md`, "The brief", read whole) in a fresh empty folder before starting the swarm: run its questions, references, study/asset subagents, sheets (`LOOK.md`, `CHARACTERS.md`, `DESIGN.md`, `refs/sheets/LOOK.png`), picking round, and write `BRIEF.md`. Do not hand-write a monolithic `index.html` first: the swarm preserves your `paprika-make` sheets while generating its modular multi-lane scaffold so parallel workers do not collide. Only for fully headless runs with no person present may you skip interactive `paprika-make` answers and pass `--preprod` so the swarm runs headless pre-production first.
   - **Existing game or 3D page (making iterations):** Do not re-initialize from scratch with `paprika-make`. Ensure the existing git repository has a clean working tree (commit existing project files first so the swarm iterates on `HEAD` and never scaffolds over them), keep existing sheets intact, and update `BRIEF.md` only with the requested iteration changes, or pass a one-off request with `--request "<what to change>"`.
2. **Start the driver in the background**, from the project's folder:
   - an installed plugin: `node ${CLAUDE_PLUGIN_ROOT:-$PLUGIN_ROOT}/src/cli.js swarm --project-dir . --minutes 45 --max-waves 6 --target-score 8.5 --workers 8 --max-swarm-usd 25`
   - an `npx skills add` / npm install: `npx -y paprika3d swarm --project-dir . --minutes 45 --max-waves 6 --target-score 8.5 --workers 8 --max-swarm-usd 25`
   - a clone of the repo (`${CLAUDE_PLUGIN_ROOT:-$PLUGIN_ROOT}/src/cli.ts` exists): `bun run ${CLAUDE_PLUGIN_ROOT:-$PLUGIN_ROOT}/src/cli.ts swarm --project-dir . --minutes 45 --max-waves 6 --target-score 8.5 --workers 8 --max-swarm-usd 25`

   Omit `--max-swarm-usd` when using `--agent codex` or `--agent agy`. Add `--model <id>` when the person names a model, `--dry-run` to inspect the plan with zero spend, or `--no-structural-recheck` to disable post-wave caller repair.
3. **Tell the person where to watch, then stop**:
   - `BRIEF.md` is theirs to edit while the loop runs; before each wave, the swarm diffs `BRIEF.md`, commits the update, resets the plateau counter, and pivots the next wave.
   - `paprika-swarm/PROGRESS.md` holds every wave and critic summary, `paprika-swarm/LATEST.md` holds the active handoff, and `paprika-swarm/REPORT.md` appears when the loop finishes.
   - Full reviews use the regular 3D loop's criteria. The judge checks the integrated build against the brief and cites earlier observations only when they still apply. Between full reviews, a quick visual check can suggest fixes. Report it as unscored. Only full reviews can change the score or trigger a score-based rollback. A changed request, the last scheduled wave, or a run with `--target-score` calls for a full review.
   - Paprika Studio's **Swarms** screen on the same machine shows the run as a tile, with each wave's picture and score, and can message it, change its limits or stop it. Its files are in `~/.paprika3d/swarms/<id>/`.
   - The best verified commit is tagged `paprika-swarm/best` and checked out on branch `paprika-final`.
   - Do not wait for the swarm, poll it, or edit the game yourself in this session: the swarm's workers own the project until it ends.
