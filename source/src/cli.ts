#!/usr/bin/env bun
// paprika3d command line. One case per subcommand on process.argv; plain text out, errors to stderr with exit 1.
// `serve` is the MCP server (src/server.ts). `check` is what the after-edit hook runs: it asks the running server over
// its control socket when state.json names one that answers, so Chrome keeps a single owner, and otherwise opens its
// own Chrome, checks and closes it. `contract-lint` checks contract files' format for the benchmark and the fixtures; it and
// `bench` run from the repo only: the published builds define PAPRIKA3D_CHANNEL and leave both out.
// A plugin copy in Claude Code's cache has no node_modules, so puppeteer-core is imported only after selfInstall().
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { checkTarget, contractViewport, loadContract, loadExternalContract, onPage, pageOf, replayOpen, validateContract, type Contract, type ResolvedViewport } from "./contract.ts";
import { askServer, type CheckReply } from "./control.ts";
import { isEnterprise } from "./enterprise.ts";
import { readState } from "./state.ts";
import type { LoopOptions } from "./loop.ts";

// Enable Node's on-disk V8 compile cache when invoked directly as `bin.paprika3d` (`npx` / global install, bypassing hooks/start.js).
if (!import.meta.filename.endsWith(".ts")) {
  try { (await import("node:module")).enableCompileCache(); } catch {}
}

// Fast path for statusline polling (runs every 1-3 s in Claude Code, Antigravity and Codex): skip selfInstall and browser imports.
if (process.argv[2] === "statusline") {
  const { statuslineCommand } = await import("./statusline.ts");
  try { await statuslineCommand(process.argv.slice(3)); }
  catch (e) { console.error((e as Error).message); process.exitCode = 1; }
  process.exit(process.exitCode ?? 0);
}

/** Installs the locked dependencies and builds runtime/dist, geo/dist, fx/dist and state/dist once, when this copy lacks them (a cached plugin copy).
    Their output goes to stderr: stdout may be the MCP channel. */
function selfInstall() {
  const root = join(import.meta.dirname, "..");
  const enterprise = isEnterprise();
  const run = (cmd: string[]) => {
    if (spawnSync(cmd[0]!, cmd.slice(1), { cwd: root, stdio: ["ignore", 2, 2] }).status !== 0) { console.error(`paprika3d: ${cmd.join(" ")} failed in ${root}`); process.exit(1); }
  };
  if (!existsSync(join(root, "node_modules", "puppeteer-core"))) {
    if (enterprise) {
      console.error(`paprika3d: enterprise mode refuses network self-install (missing node_modules/puppeteer-core in ${root}). Pre-install dependencies in the image or use a bundled build.`);
      process.exit(1);
    }
    run([process.execPath, "install", "--frozen-lockfile"]);
  }
  if (!existsSync(join(root, "runtime", "dist", "index.js"))) run([process.execPath, "runtime/build.ts"]);
  if (!existsSync(join(root, "geo", "dist", "studio.js"))) run([process.execPath, "geo/build.ts"]); // writes geo.js too
  if (["fx.js", "fx.d.ts", "navmesh.js"].some(f => !existsSync(join(root, "fx", "dist", f)))) run([process.execPath, "fx/build.ts"]);
  if (!existsSync(join(root, "state", "dist", "physics-worker.js"))) run([process.execPath, "state/build.ts"]);
  if (["paprika-mp.js", "paprika-mp.d.ts"].some(f => !existsSync(join(root, "mp", "dist", f)))) run([process.execPath, "mp/build.ts"]);
}
// the Node build (src/cli.js) is bundled with its dependencies and ships the built runtime, geo, fx and store
if (import.meta.filename.endsWith(".ts")) selfInstall();

const REPO = !process.env.PAPRIKA3D_CHANNEL;
const usageText = async () => {
  const { rollout } = await import("./usage-consent.ts");
  return `usage: paprika3d <command>
${isEnterprise() ? "" : `  reproduce --check ID [--fixture FILE] [--page /] [--seeds 2,3] | --promote ID --as NAME | --purge ID
  diagnose --case ID --base REF [--control ID]
  perf-play --scenario ID --base REF [--pairs 3] [--frame-ms 16.7]
  feedback sync | triage | bind --id GROUP --check ID [--severity blocker] | retest --id ID [--result confirmed|reopened] | inspect --id ID | delete --id ID
  memory list|context|add|update|enable|disable|forget|export|import [--user] [--topic NAME --preference TEXT] [--id ID] [--file PATH --confirm]
`}  serve                      the MCP server on stdin/stdout
  statusline [--segment | --json | --codex-mcp] [--cwd DIR] [--session ID] [--plain]
                             render live paprika3d activity for Claude Code, Antigravity or Codex status lines
${rollout ? "  usage status|preview|enable|basic|disable   manage daily usage summaries and opt-in diagnostics\n" : ""}  check [--cwd DIR] [--url URL | --command CMD] [--tests] [--contract ABS_PATH] [--strict] [--edit-ref ID --edit-file PATH --edit-time ISO --session ID] [--ci] [--json]
                             rerun the project's saved checks, game-tests.json (its game-contract.json instead, when it has
                             one, unless --tests asks for the saved checks), and exit 1 on failures; a saved visual check
                             replays in a Chrome opened at the size it was saved at; --contract <abs-path> (or PAPRIKA3D_CONTRACT_PATH) and --strict
                             load an external contract strictly in a fresh browser matching its viewport/device, never reuse
                             an open server, and exit 1 unless every keypoint executes and passes; --json adds whether the failing
                             keypoints changed since the check before, for the after-edit hook;
                             PAPRIKA3D_TESTED_WITH=1 ends the plain report with a "Tested with paprika3d" line (never with --json)
${REPO ? `  contract-lint <files...>   check game contract files against the format (no hash check)
  bench --tasks a,b [--runs 1] [--models opus] [--conditions with,without,contract] [--parallel 1] [--run-id ID] [--demand TEXT]
                             run the benchmark grid in /tmp/paprika3d-bench and write bench/out/results-<run-id>.md;
                             --demand adds TEXT to the plugin arms' prompt (with, contract), for models that never pick the plugin up by themselves
` : ""}  swarm (--preset NAME | --prompt TEXT | --prompt-file PATH | --project-dir DIR) [--cwd DIR] [--workers 8] [--waves 2]
        [--minutes N] [--max-waves N] [--target-score N] [--plateau-waves 2] [--agent claude|codex|agy] [--model ID]
        [--billing api] [--reasoning-effort low|medium|high|xhigh] [--max-swarm-usd 25] [--max-agent-usd 4] [--allow-unmetered]
        [--preprod] [--system1] [--decision-url URL] [--no-structural-recheck] [--no-critic-promotion] [--allow-dirty] [--dry-run]
        [--plateau-recovery] [--blind-ab] [--repeat-finding-threshold 2] [--failed-fix-threshold 2] [--reassess-threshold 3] [--max-reassessments 1]
        [--request TEXT]   what this swarm should do to the project, beside its BRIEF.md: every worker of the first wave gets it
        [--prepare-git]    commit an edited BRIEF.md first, and give a game with no git of its own a repository
        [--wave-checkpoint-dir DIR] [--live-dir DIR]   full wave checkpoints; live worker status and wave pictures (default: the run's folder)
                             A swarm on a project writes its run to ~/.paprika3d/swarms/<id>/ unless --cwd names a folder, and
                             Paprika Studio's Swarms screen shows it.
                             run a multi-agent Paprika Swarm locally (macOS/Linux, Python 3.10+ stdlib only; parallel
                             workers burn tokens much faster than single-agent loop; System 1 models are optional and
                             off by default; disabled in locked-down enterprise builds).
  loop --minutes N (--prompt TEXT | --prompt-file PATH) [--cwd DIR] [--model ID] [--agent claude|agy|codex] [--billing api] [--builder-turns 150] [--judge-turns 20]
       [--2d] [--reasoning-effort low|medium|high|xhigh] [--builder-prompt FILE] [--judge-prompt FILE] [--idle-stop] [--builder-no-plugin] [--claude CMD] [--builder-claude CMD]
                             build the request over N minutes in fresh agent sessions, judged and
                             committed; the agents' notes land in paprika-loop/PROGRESS.md (the paprika-loop skill).
                             --agent agy (auto-selected for gemini-* models) runs Antigravity CLI sessions instead of Claude Code.
                             For Google AI Ultra, sign in with the plan's Google Account in agy first; the loop uses that sign-in.
                             For ChatGPT, run codex login first and choose --agent codex.
                             --billing api requires a provider API key instead of relying on a saved login.
                             The request is kept as paprika-loop/PROMPT.md: edited while the loop runs, the running session
                             gets the changed lines at its next tool call, or rereads the brief between improvements in Codex.
                             --agent codex (auto-selected for gpt-*, astra* and o1/o3/o4 models) uses the wall-clock budget
                             in place of turn caps and Claude command overrides. Astra models and --reasoning-effort xhigh
                             hold back more of the budget for the judge and its verdict.
                             Score drops trigger blind comparison within the budget. --blind-ab also checks close scores.\n                             --plateau-recovery and --blind-ab require Python for 3D review.\n                             --2d uses the paprika-loop-2d builder and judge for 2D games.
                             --builder-prompt and --judge-prompt replace the built-in prompts
                             (builder-scene.md and judge-scene.md rebuild the scene in the pictures in refs/); --idle-stop
                             stops after two sessions in a row that change nothing; by default the loop runs to its time
                             limit; --builder-no-plugin runs the builder without paprika3d (the judge keeps it), the no-plugin arm of an A/B; --claude runs each session through
                             a command ("bun bench/pool.ts claude --" for the bench account pool), and --builder-claude the builder's sessions
                             alone (a sandboxed one, the judge outside it). A session over 40 turns compacts at 30%
                             of its window (CLAUDE_AUTOCOMPACT_PCT_OVERRIDE, unless set).
`;
};

const [cmd, ...args] = process.argv.slice(2);
const flag = (name: string) => args.includes(name);
const value = (name: string) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };

switch (REPO || !["contract-lint", "bench"].includes(cmd!) ? cmd : undefined) {
  case "reproduce":
  case "diagnose":
  case "perf-play":
  case "feedback":
  case "memory": {
    try {
      if (isEnterprise()) throw Error("unavailable in enterprise mode");
      const fields: Record<string, string[]> = {
        reproduce: ["--check", "--fixture", "--page", "--seeds", "--promote", "--as", "--purge"],
        diagnose: ["--case", "--base", "--control"],
        "perf-play": ["--scenario", "--base", "--pairs", "--frame-ms"],
        feedback: ["--id", "--result", "--check", "--severity"],
        memory: ["--user", "--confirm", "--file", "--id", "--topic", "--preference"],
      };
      if (flag("--help")) {
        console.log((await usageText()).split("\n").find(line => line.startsWith("  " + cmd + " ")));
        break;
      }
      const seen = new Set<string>();
      for (let i = cmd === "feedback" || cmd === "memory" ? 1 : 0; i < args.length; i++) {
        const key = args[i];
        if (seen.has(key) || ![...fields[cmd], "--cwd", "--json"].includes(key)) throw Error("unknown or repeated option");
        seen.add(key);
        if (!["--user", "--confirm", "--json"].includes(key) && (!args[++i] || args[i].startsWith("--"))) throw Error(key + " needs a value");
      }
      const dir = resolve(value("--cwd") ?? ".");
      const result = cmd === "reproduce" ? await (await import("./reproduce.ts")).reproductionCommand(dir, value)
        : cmd === "diagnose" ? await (await import("./diagnose.ts")).diagnose(dir, value("--case") ?? "", value("--base") ?? "", value("--control"))
        : cmd === "perf-play" ? await (await import("./perf-scenario.ts")).batch(dir, value("--scenario") ?? "", value("--base") ?? "", Number(value("--pairs") ?? 3), Number(value("--frame-ms") ?? 16.7))
        : cmd === "feedback" ? await (await import("./playtest-inbox.ts")).feedbackCommand(dir, args[0], value)
        : await (await import("./design-memory.ts")).memory(dir, args[0], args);
      console.log(JSON.stringify(result));
      if (!["reproduced", "deleted", "bound", "promoted", "diagnosed", "measured", "synced", "private", "triaged", "ok", "preview"].includes(result.status)) process.exitCode = 1;
    } catch (e) {
      console.error(JSON.stringify({ status: "error", message: (e as Error).message }));
      process.exitCode = 2;
    }
    break;
  }
  case "usage": {
    const { usageCommand } = await import("./usage-consent.ts");
    try { await usageCommand(args); }
    catch (e) { console.error((e as Error).message); process.exitCode = 1; }
    break;
  }
  case "serve": {
    const { serve } = await import("./mcp-serve.ts");
    await serve();
    break;
  }
  case "check": {
    const { allKeypointsExecuted, check } = await import("./check.ts");
    const { drewOn, guarded, openGame, runCheck } = await import("./server.ts");
    const dir = resolve(value("--cwd") ?? "."), url = value("--url"), command = value("--command"), ci = flag("--ci"), json = flag("--json");
    const hasContractFlag = flag("--contract");
    const rawContract = value("--contract");
    const envContract = process.env.PAPRIKA3D_CONTRACT_PATH?.trim() || undefined;
    const strict = flag("--strict") || hasContractFlag || Boolean(envContract);
    const ref = value("--edit-ref");
    const edit = ref ? { ref, file: value("--edit-file") ?? "", time: value("--edit-time") ?? new Date().toISOString(), session: value("--session") ?? "" } : undefined;
    try {
      // the opt-in "Tested with paprika3d" footer (src/tested-with.ts), loaded only when the switch is set
      const footer = process.env.PAPRIKA3D_TESTED_WITH ? (await import("./tested-with.ts")).testedWith(process.env, json) : "";
      const print = (r: CheckReply) => console.log(json ? JSON.stringify({ passed: r.passed, failed: r.failed, changed: r.changed, text: r.text }) : r.text + (r.drew ? `\n${r.drew}` : "") + footer);
      if (strict) {
        if (hasContractFlag && (!rawContract || rawContract.startsWith("--"))) {
          throw new Error("--contract requires an absolute path to a contract JSON file");
        }
        const contractPath = hasContractFlag ? rawContract! : (envContract ?? join(dir, "game-contract.json"));
        const contract = loadExternalContract(contractPath);
        const vp = contractViewport(contract);
        const runsDir = process.env.PAPRIKA3D_RUNS_DIR?.trim() ? resolve(process.env.PAPRIKA3D_RUNS_DIR.trim()) : undefined;
        // Always open a fresh browser at the contract's exact viewport/device (never reuse a mismatched open server).
        const game = await openGame({
          url,
          command,
          cwd: dir,
          engine: "chromium",
          viewport: { width: vp.width, height: vp.height, deviceScaleFactor: vp.deviceScaleFactor },
          ...(vp.device ? { device: vp.device } : {}),
        });
        try {
          const own = await guarded(
            check(game, contract, { cwd: dir, strict: true, runsDir }),
            "check",
            () => game,
          );
          const ok = allKeypointsExecuted(contract, own);
          print({
            passed: own.passed,
            failed: ok ? 0 : Math.max(1, own.failed),
            changed: false,
            text: own.text,
            drew: drewOn(game).line,
          });
          await game.close().catch(() => {});
          process.exit(ok ? 0 : 1);
        } catch (e) {
          await game.close().catch(() => {});
          throw e;
        }
      }
      const s = readState(dir);
      // nothing saved to rerun: say so, with no Chrome opened (the contract the plugin never lists is asked for only in its arm)
      if (process.env.PAPRIKA3D_LOOP !== "contract" && !existsSync(join(dir, "game-tests.json")) && !existsSync(join(dir, "game-contract.json"))) {
        print({ passed: 0, failed: 0, changed: false, text: `No saved checks in ${dir}: no game-tests.json to rerun. \`interact\` with \`expect\` and \`save\` keeps a play as a check that this reruns.` });
        process.exit(0);
      }
      // --tests: the saved checks even beside a contract, the same file whether the server answers or this process
      // checks (the after-edit hook asks the server for them by name, and its fallback ran the contract instead);
      // left out, a contract comes first, as before
      const tests = flag("--tests") || undefined;
      // a recorded game is this check's game unless the command line names another: the newest `open` recorded, under
      // any name (the list the after-edit hook asks, contract.ts recordedGames, through checkTarget). Read from the main game's fields alone,
      // a project whose only game was opened under a name was checked on its root page, where none of its checks ran
      // the page this process opens when no server answers is chosen here, before one is asked, as the game was recorded
      // (contract.ts checkTarget): chosen after, a check named by its command alone lost the recorded url's query.
      // Only that page's own servers are asked: when its server is gone, no other recorded game's answers for it
      // --edit-ref with --session beside a page is the after-edit hook's call alone: it chose one of its session's games
      // and asked that game's servers before this ran, so the page opens as named, a command with no url on its root, and
      // no server is asked. Chosen again here from every session's games, a newer game on the same command gave its
      // url, or its socket, to a session that never opened it. `mine` is then only where the saved size is first read
      const hook = flag("--edit-ref") && flag("--session") && !!(url || command);
      const { mine, target } = checkTarget(s, url, command, hook);
      if (!hook) for (const g of mine) {
        if (!g.server) continue;
        const r = await askServer(dir, { game: g.name, edit, ci, ...tests && { tests } }, g.server);
        switch (r.kind) {
          case "ok": print(r.reply); process.exit(r.reply.failed ? 1 : 0);
          case "cancelled": process.exit(0);
          case "gone":
          case "refused": continue;
          case "timeout":
          case "error": throw new Error(r.message ?? (r.kind === "timeout" ? "control socket timed out" : `control socket error${r.status ? ` (${r.status})` : ""}`));
        }
      }
      // the saved checks, when they are what runs. A file that cannot be read is runCheck's to say
      let saved: Contract | undefined;
      if (tests ?? (!existsSync(join(dir, "game-contract.json")) && existsSync(join(dir, "game-tests.json")))) try { saved = loadContract(dir, { ci: true, file: "game-tests.json" }); } catch {}
      // asked for by name with no page to run them on: the project's root would open, every check saved on another page
      // be left out, and the run end as a success of nothing
      if (tests && !target.url && !target.command && saved?.keypoints.some(k => k.expectVisual))
        throw new Error("--tests has saved visual checks to rerun and no page to rerun them on: no `open` is recorded for this project; name the page with --url or --command");
      // a saved visual check replays only at the viewport, pixel ratio and device it was saved at, so this Chrome opens at
      // those of the first one saved on the page it opens, never another page's; check() refuses any saved at another in
      // words. Checks of the state alone open as before
      const viewOn = (page?: string) => saved && page !== undefined ? replayOpen(onPage(saved, page).contract) : undefined;
      // Chrome only, never the fallback engine: a hook's check downloads nothing, and the exit below ends only Chrome
      const open = (at?: ResolvedViewport) => openGame({ ...target, cwd: dir, engine: "chromium",
        ...at && { viewport: { width: at.width, height: at.height, deviceScaleFactor: at.deviceScaleFactor }, ...at.device && { device: at.device } } });
      // the page is the recorded game's when that is what opens; any other is known only once open, and a Chrome that
      // opened at another size than its page's checks were saved at is closed and opened again at theirs
      const first = viewOn(mine.find(g => (g.url ?? undefined) === target.url && (g.command ?? undefined) === target.command)?.page);
      let game = await open(first);
      const at = viewOn(pageOf(game.url));
      if (JSON.stringify(at) !== JSON.stringify(first)) { await game.close().catch(() => {}); game = await open(at); }
      const own = await guarded(runCheck(game, dir, { edit, ci, tests, reload: false }), "check", () => game).catch(async e => { await game.close(); throw e; });
      print(own);
      // no reload or close: puppeteer's exit hook kills Chrome and removes its profile, the static server and a dev
      // command's watcher die with this process
      process.exit(own.failed ? 1 : 0);
    } catch (e) {
      // hooks/after-batch.ts matches "paprika3d check: game not ready" (browser.ts's message) to stay silent
      console.error(`paprika3d check: ${(e as Error).message}`);
      process.exit(1);
    }
    break;
  }
  case "contract-lint": {
    if (!args.length) { console.error(await usageText()); process.exit(1); }
    let bad = 0;
    for (const f of args) {
      let errs: string[];
      try { errs = validateContract(JSON.parse(readFileSync(f, "utf8"))); } catch (e) { errs = [(e as Error).message]; }
      if (errs.length) { bad++; console.error(`${f}:\n  ${errs.join("\n  ")}`); } else console.log(`ok ${f}`);
    }
    process.exit(bad ? 1 : 0);
  }
  case "bench": {
    const list = (name: string, fallback = "") => (value(name) ?? fallback).split(",").filter(Boolean);
    try {
      const { bench } = await import("../bench/run.ts"); // only the benchmark loads the runner
      const path = await bench({ tasks: list("--tasks"), runs: Number(value("--runs") ?? 1), models: list("--models", "opus"),
        conditions: list("--conditions", "with,without"), parallel: Number(value("--parallel") ?? 1), runId: value("--run-id"), demand: value("--demand") });
      console.log(`results: ${path}`);
    } catch (e) {
      console.error(`paprika3d bench: ${(e as Error).message}`);
      process.exit(1);
    }
    break;
  }
  case "swarm": {
    try {
      const { runPublicAdapterExec, runSwarmCli } = await import("./swarm.ts");
      if (flag("--adapter-exec")) {
        process.exit(await runPublicAdapterExec(args));
      }
      const num = (name: string) => { const v = value(name); return v !== undefined ? Number(v) : undefined; };
      const agent = value("--agent");
      if (agent !== undefined && agent !== "claude" && agent !== "codex" && agent !== "agy") {
        throw new Error(`--agent must be claude, codex or agy, not ${agent}`);
      }
      const billing = value("--billing");
      if (flag("--billing") && billing !== "api") {
        throw new Error("--billing must be api; omit it to use the agent CLI's authentication");
      }
      const effort = value("--reasoning-effort");
      if (flag("--reasoning-effort") && effort !== "low" && effort !== "medium" && effort !== "high" && effort !== "xhigh") {
        throw new Error("--reasoning-effort must be low, medium, high or xhigh");
      }
      const r = await runSwarmCli({
        preset: value("--preset"),
        title: value("--title"),
        prompt: value("--prompt"),
        promptFile: value("--prompt-file"),
        request: value("--request"),
        cwd: value("--cwd"),
        projectDir: value("--project-dir"),
        workers: num("--workers"),
        waves: num("--waves"),
        minutes: num("--minutes"),
        maxWaves: num("--max-waves"),
        targetScore: num("--target-score"),
        plateauWaves: num("--plateau-waves"),
        plateauRecovery: flag("--plateau-recovery"),
        blindAb: flag("--blind-ab"),
        repeatFindingThreshold: num("--repeat-finding-threshold"),
        failedFixThreshold: num("--failed-fix-threshold"),
        reassessThreshold: num("--reassess-threshold"),
        maxReassessments: num("--max-reassessments"),
        agent,
        model: value("--model"),
        billing: billing === "api" ? "api" : undefined,
        reasoningEffort: effort as "low" | "medium" | "high" | "xhigh" | undefined,
        maxTurns: num("--max-turns"),
        maxAgentUsd: num("--max-agent-usd"),
        maxSwarmUsd: num("--max-swarm-usd"),
        allowUnmetered: flag("--allow-unmetered"),
        allowDirty: flag("--allow-dirty"),
        workerTimeoutS: num("--worker-timeout-s"),
        heavyWorkerTimeoutS: num("--heavy-worker-timeout-s"),
        idleTimeoutS: num("--idle-timeout-s"),
        preprod: flag("--preprod"),
        styleSkills: value("--style-skills")?.split(",").map(s => s.trim()).filter(Boolean),
        wave2Mode: value("--wave2-mode") as "split" | "micro" | "surgeon" | "parallel" | undefined,
        maxWave2Lanes: num("--max-wave2-lanes"),
        coordinatorDir: value("--coordinator-dir"),
        paprikaBin: value("--paprika-bin"),
        structuralRecheck: !flag("--no-structural-recheck"),
        criticPromotion: !flag("--no-critic-promotion"),
        system1: flag("--system1"),
        decisionUrl: value("--decision-url"),
        decisionToken: value("--decision-token"),
        allowRemoteDecisionUrl: flag("--allow-remote-decision-url"),
        prepareGit: flag("--prepare-git"),
        waveCheckpointDir: value("--wave-checkpoint-dir"),
        liveDir: value("--live-dir"),
        dryRun: flag("--dry-run"),
      });
      console.log(r.text);
      process.exit(r.ok ? 0 : 1);
    } catch (e) {
      console.error(`paprika3d swarm: ${(e as Error).message}`);
      process.exit(1);
    }
    break;
  }
  case "loop": {
    const file = value("--prompt-file"), prompt = value("--prompt") ?? (file ? readFileSync(file, "utf8") : undefined), minutes = Number(value("--minutes"));
    if (!prompt || !(minutes > 0)) { console.error(await usageText()); process.exit(1); }
    const agent = value("--agent");
    if (agent !== undefined && agent !== "claude" && agent !== "agy" && agent !== "codex") {
      console.error(`paprika3d loop: --agent must be claude, agy or codex, not ${agent}`); process.exit(1);
    }
    const billing = value("--billing");
    if (flag("--billing") && billing !== "api") {
      console.error("paprika3d loop: --billing must be api; omit it to use the agent CLI's authentication"); process.exit(1);
    }
    let reasoningEffort: LoopOptions["reasoningEffort"];
    if (flag("--reasoning-effort")) {
      const effort = value("--reasoning-effort");
      if (effort !== "low" && effort !== "medium" && effort !== "high" && effort !== "xhigh") {
        console.error("paprika3d loop: --reasoning-effort must be low, medium, high or xhigh"); process.exit(1);
      }
      reasoningEffort = effort;
    }
    const { loop, resolveAgent } = await import("./loop.ts");
    const model = value("--model"), claude = value("--claude");
    const resolvedAgent = resolveAgent({ agent, model, claude });
    if (resolvedAgent === "codex" && ["--builder-turns", "--judge-turns", "--claude", "--builder-claude"].some(name => flag(name))) {
      console.error("paprika3d loop: turn caps and Claude command overrides are unavailable with Codex"); process.exit(1);
    }
    if (reasoningEffort && resolvedAgent !== "codex") {
      console.error("paprika3d loop: --reasoning-effort is only available with Codex"); process.exit(1);
    }
    const path = (name: string) => { const v = value(name); return v ? resolve(v) : undefined; };
    // a flag left out is a key left out: loop() spreads these over its defaults, and an undefined value would replace one
    const threshold = (name:string) => flag(name) ? Number(value(name)) : undefined;
    const opts: LoopOptions = { repeatFindingThreshold:threshold("--repeat-finding-threshold"), failedFixThreshold:threshold("--failed-fix-threshold"),
      reassessThreshold:threshold("--reassess-threshold"),maxReassessments:threshold("--max-reassessments"), cwd: resolve(value("--cwd") ?? "."), prompt, minutes, model, agent: resolvedAgent, billing: billing === "api" ? billing : undefined, reasoningEffort, builderTurns: Number(value("--builder-turns") ?? 150), judgeTurns: Number(value("--judge-turns") ?? 20), twoD: flag("--2d"), plateauRecovery: flag("--plateau-recovery"), blindAb: flag("--blind-ab"),
      builderPrompt: path("--builder-prompt"), judgePrompt: path("--judge-prompt"), idleStop: flag("--idle-stop") || undefined, builderPlugin: !flag("--builder-no-plugin"), claude, builderClaude: value("--builder-claude") };
    for (const k of Object.keys(opts) as (keyof LoopOptions)[]) if (opts[k] === undefined) delete opts[k];
    try { console.log((await loop(opts)).text); }
    catch (e) { console.error(`paprika3d loop: ${(e as Error).message}`); process.exit(1); }
    break;
  }
  default:
    console.error(await usageText());
    process.exit(1);
}
