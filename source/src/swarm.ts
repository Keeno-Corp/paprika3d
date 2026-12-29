// Public, multi-harness Paprika Swarm CLI runner and adapter wrapper.
// Node APIs only: published builds bundle src/ for Node (never Bun.* or import.meta.dir).
import { spawn, spawnSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  CODEX_MCP_ENV_VARS,
  resolveAdapter,
  runAdapterCommand,
  type AgentKind,
  type AgentRequest,
  type AgentResult,
} from "./agent.ts";
import { isEnterprise } from "./enterprise.ts";
import { codexBudgets, resolveAgent } from "./loop.ts";
import { combineReviews, partialGrade, partialRequest, reviewCopy, reviewPlan, type Criterion } from "./swarm-review.ts";
import { MAX_REQUEST_CHARS, newRunId, realish, startRun, swarmsDir } from "./swarm-run.ts";
import { matchSkills } from "../hooks/route-skills-lib.ts";

export interface SwarmCliArgs {
  preset?: string;
  title?: string;
  prompt?: string;
  promptFile?: string;
  request?: string;
  cwd?: string;
  projectDir?: string;
  workers?: number;
  waves?: number;
  minutes?: number;
  maxWaves?: number;
  targetScore?: number;
  plateauWaves?: number;
  plateauRecovery?: boolean;
  blindAb?: boolean;
  repeatFindingThreshold?: number;
  failedFixThreshold?: number;
  reassessThreshold?: number;
  maxReassessments?: number;
  agent?: "claude" | "codex" | "agy";
  model?: string;
  billing?: "api";
  reasoningEffort?: "low" | "medium" | "high" | "xhigh";
  maxTurns?: number;
  maxAgentUsd?: number;
  maxSwarmUsd?: number;
  allowUnmetered?: boolean;
  allowDirty?: boolean;
  workerTimeoutS?: number;
  heavyWorkerTimeoutS?: number;
  idleTimeoutS?: number;
  preprod?: boolean;
  styleSkills?: string[];
  wave2Mode?: "split" | "micro" | "surgeon" | "parallel";
  maxWave2Lanes?: number;
  coordinatorDir?: string;
  paprikaBin?: string;
  structuralRecheck?: boolean;
  criticPromotion?: boolean;
  system1?: boolean;
  decisionUrl?: string;
  decisionToken?: string;
  allowRemoteDecisionUrl?: boolean;
  prepareGit?: boolean;
  waveCheckpointDir?: string;
  liveDir?: string;
  dryRun?: boolean;
}

export interface SwarmLocalResult {
  runner: "local";
  ok: boolean;
  dryRun?: boolean;
  outDir: string;
  reportPath: string;
  summary: string;
  plan?: {
    coordinatorRoot: string;
    pythonBin: string;
    pythonPrefixArgs: string[];
    paprikaBin: string;
    paprikaRoot: string;
    agent: "claude" | "codex" | "agy";
    model: string | undefined;
    metered: boolean;
    system1: boolean;
    boardBackend: "deterministic-sqlite" | "decision-http";
    decisionUrl: string | null;
    structuralRecheck: boolean;
    typescriptJs: string | null;
    criticPromotion: boolean;
    plateauRecovery: boolean;
    blindAb: boolean;
    matchedSkills: string[];
    command: string[];
    env: Record<string, string>;
    outDir: string;
  };
}

export interface AdapterExecOptions {
  role: "worker" | "critic";
  agent: "claude" | "codex" | "agy";
  model?: string;
  maxTurns?: number;
  billing?: "api";
  reasoningEffort?: "low" | "medium" | "high" | "xhigh";
  allowUnmetered?: boolean;
  pluginDir?: string;
  liveDir?: string;
}

const THIS_FILE = fileURLToPath(import.meta.url);
const THIS_DIR = dirname(THIS_FILE);
export const REPO_ROOT = resolve(THIS_DIR, "..");

/** Env vars that could silently enable a System 1 model, Decision HTTP server, or sidecar/remote board if inherited. */
export const SCRUBBED_SYSTEM1_ENV = [
  "SWARM_DECISION_URL",
  "SWARM_DECISION_HOOK_TOKEN",
  "SWARM_DECISION_ADMIN_TOKEN",
  "SWARM_ORACLE_TOKEN",
  "SWARM_BOARD_BACKEND",
  "PAPRIKA_ENABLE_DECISION_CRITIC",
  "PAPRIKA_DISABLE_DECISION_CRITIC",
  "PAPRIKA_SWARM_CRITIC_PROMOTES_BEST",
  "SWARM_SIDECAR_URL",
  "SWARM_SIDECAR_HOOK_TOKEN",
  "SWARM_SIDECAR_SESSION_TOKEN",
  "SWARM_SIDECAR_MODE",
  "SWARM_SIDECAR_PROFILE",
  "SWARM_BOARD_ID",
  "SWARM_COORDINATOR_URL",
  "SWARM_COORDINATOR_TOKEN",
  "SWARM_COORDINATOR_ADMIN_TOKEN",
] as const;

/** Files/folders safe to coexist in a non-git projectDir before initial swarm scaffolding. */
const SAFE_PREPROD_ENTRIES = new Set([
  "BRIEF.md",
  "LOOK.md",
  "CHARACTERS.md",
  "DESIGN.md",
  "refs",
  "assets",
  "paprika3d",
  "paprika-loop",
  "paprika-swarm",
  ".DS_Store",
]);

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
const AGY_JUDGE_BLOCK =
  "write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content|sed_file|notebook_edit|run_command";

export function shellQuote(arg: string): string {
  if (/^[A-Za-z0-9_./:=+-]+$/.test(arg)) return arg;
  return `'${arg.replace(/'/g, `'\\''`)}'`;
}

export function isBuiltPlugin(root = REPO_ROOT): boolean {
  return existsSync(join(root, "src", "cli.js"));
}

export function resolvePaprikaBin(explicit?: string, root = REPO_ROOT): string {
  if (explicit?.trim()) return explicit.trim();
  if (isBuiltPlugin(root)) {
    return `${shellQuote(process.execPath)} ${shellQuote(join(root, "src", "cli.js"))}`;
  }
  return `bun run ${shellQuote(join(root, "src", "cli.ts"))}`;
}

export function resolveCoordinatorRoot(explicit?: string, root = REPO_ROOT, env: NodeJS.ProcessEnv = process.env): string {
  const repoOnly = !env.PAPRIKA3D_CHANNEL;
  const candidates = [
    explicit?.trim(),
    env.PAPRIKA_SWARM_COORDINATOR?.trim(),
    join(root, "swarm"),
    ...(repoOnly ? [resolve(root, "../rea/swarm-coordinator"), join(homedir(), "Projects", "rea", "swarm-coordinator")] : []),
  ].filter(Boolean) as string[];
  for (const c of candidates) {
    if (existsSync(join(c, "scripts", "paprika_swarm_smoke.py"))) return resolve(c);
  }
  return resolve(candidates[0] ?? join(root, "swarm"));
}

export function resolvePythonBinary(): { bin: string; prefixArgs: string[] } | null {
  const candidates: Array<{ bin: string; prefixArgs: string[] }> =
    process.platform === "win32"
      ? [{ bin: "py", prefixArgs: ["-3"] }, { bin: "python3", prefixArgs: [] }, { bin: "python", prefixArgs: [] }]
      : [{ bin: "python3", prefixArgs: [] }, { bin: "python", prefixArgs: [] }];
  for (const cand of candidates) {
    const res = spawnSync(cand.bin, [...cand.prefixArgs, "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"], {
      encoding: "utf8",
      timeout: 5000,
    });
    if (res.status !== 0) continue;
    const match = (res.stdout ?? "").trim().match(/^(\d+)\.(\d+)$/);
    if (!match) continue;
    const major = Number(match[1]), minor = Number(match[2]);
    if (major > 3 || (major === 3 && minor >= 10)) return cand;
  }
  return null;
}

/** Finds a classic TypeScript 5.x `lib/typescript.js` (not TS7 `version.cjs` stub) for zero-LLM JS/TS AST repair. */
export function resolveTypescript5Js(projectDir?: string, env: NodeJS.ProcessEnv = process.env): string | null {
  const isTs5Module = (p: string) => {
    if (!existsSync(p)) return false;
    try {
      const head = readFileSync(p, "utf8").slice(0, 4096);
      return head.length > 512 && !head.includes("getExePath");
    } catch {
      return false;
    }
  };
  const fromEnv = env.SWARM_TYPESCRIPT_JS?.trim();
  if (fromEnv && isTs5Module(resolve(fromEnv))) return resolve(fromEnv);
  if (projectDir) {
    const local = join(resolve(projectDir), "node_modules", "typescript", "lib", "typescript.js");
    if (isTs5Module(local)) return local;
  }
  const whichCmd = process.platform === "win32" ? "where" : "which";
  const which = spawnSync(whichCmd, ["tsc"], { encoding: "utf8", timeout: 3000 });
  if (which.status === 0) {
    const tscPath = (which.stdout ?? "").trim().split(/\r?\n/)[0]?.trim();
    if (tscPath) {
      const candidate = resolve(dirname(tscPath), "..", "lib", "typescript.js");
      if (isTs5Module(candidate)) return candidate;
    }
  }
  return null;
}

export function validateDecisionUrl(raw: string, allowRemote = false): string {
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error(`paprika3d swarm: invalid --decision-url "${raw}"`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`paprika3d swarm: --decision-url must use http:// or https://, got "${raw}"`);
  }
  const isLoopback = LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase());
  if (!isLoopback && !allowRemote) {
    throw new Error(
      `paprika3d swarm: refusing non-loopback --decision-url "${raw}" without --allow-remote-decision-url`,
    );
  }
  if (isLoopback && parsed.protocol !== "http:") {
    throw new Error(`paprika3d swarm: loopback --decision-url must use http://, got "${raw}"`);
  }
  return raw;
}

/**
 * `--prepare-git`: workers build from commits in the project's own git repository, and Paprika Studio has neither
 * ready. It saves the brief right before it starts a swarm, so a changed `BRIEF.md` is committed, that one file only.
 * Its games also sit in a folder of a larger repository, so a game with no git of its own gets one with every file in
 * it. A folder with only a brief and sheets is left for the swarm to scaffold.
 */
export function prepareProjectGit(projectDir: string): void {
  const dir = resolve(projectDir);
  if (!existsSync(dir)) return;
  const git = (...args: string[]) => {
    const r = spawnSync("git", ["-c", "user.name=Paprika Swarm", "-c", "user.email=paprika-swarm@local", ...args], { cwd: dir, encoding: "utf8" });
    if (r.status !== 0) throw new Error(`paprika3d swarm: git ${args[0]} failed in "${dir}": ${(r.stderr || r.stdout || String(r.error ?? "")).trim()}`);
    return r.stdout.trim();
  };
  if (!existsSync(join(dir, ".git"))) {
    if (readdirSync(dir).every(name => SAFE_PREPROD_ENTRIES.has(name))) return;
    git("init", "-b", "main");
    if (!existsSync(join(dir, ".gitignore"))) writeFileSync(join(dir, ".gitignore"), "node_modules/\npaprika3d/runs/\npaprika3d/state.json\npaprika3d/*.png\npaprika-loop/\npaprika-swarm/\n.mcp.json\n.env*\ngeo.js\nfx.js\nfx.d.ts\nnavmesh.js\n");
    git("add", "-A");
    git("commit", "-m", "chore: the game before its first swarm");
    return;
  }
  if (!git("status", "--porcelain", "--", "BRIEF.md")) return;
  git("add", "--", "BRIEF.md");
  git("commit", "-m", "chore(brief): update BRIEF.md", "--", "BRIEF.md");
}

export function preflightProjectDir(projectDir: string, opts: { allowDirty?: boolean } = {}): void {
  const dir = resolve(projectDir);
  if (!existsSync(dir)) return;
  const hasGit = existsSync(join(dir, ".git"));
  if (!hasGit) {
    const entries = readdirSync(dir);
    const unsafe = entries.filter(name => !SAFE_PREPROD_ENTRIES.has(name));
    if (unsafe.length > 0) {
      throw new Error(
        `paprika3d swarm: refusing to scaffold into non-git --project-dir "${dir}" containing existing files (${unsafe.slice(0, 5).join(", ")}). Initialize git and commit your existing project first (git init && git add ... && git commit) so nothing is overwritten.`,
      );
    }
    return;
  }
  if (!opts.allowDirty) {
    const st = spawnSync("git", ["status", "--porcelain"], { cwd: dir, encoding: "utf8" });
    if (st.status === 0) {
      const dirty = (st.stdout ?? "")
        .split(/\r?\n/)
        .map(l => l.trim())
        .filter(l => l && !/^[?AMDURB ]+\s+paprika-swarm(?:\/|$)/.test(l));
      if (dirty.length > 0) {
        throw new Error(
          `paprika3d swarm: refusing to run in dirty git --project-dir "${dir}" (${dirty.length} uncommitted change${dirty.length === 1 ? "" : "s"}). Commit or stash your changes first, or pass --allow-dirty.`,
        );
      }
    }
  }
}

export function buildAdapterOverrideCommand(
  opts: AdapterExecOptions,
  paprikaBin: string,
): string {
  const parts = [
    paprikaBin,
    "swarm",
    "--adapter-exec",
    "--role",
    opts.role,
    "--agent",
    opts.agent,
  ];
  if (opts.model) parts.push("--model", shellQuote(opts.model));
  if (opts.maxTurns !== undefined && opts.maxTurns > 0) parts.push("--max-turns", String(Math.floor(opts.maxTurns)));
  if (opts.billing) parts.push("--billing", opts.billing);
  if (opts.reasoningEffort) parts.push("--reasoning-effort", opts.reasoningEffort);
  if (opts.allowUnmetered) parts.push("--allow-unmetered");
  if (opts.pluginDir) parts.push("--plugin-dir", shellQuote(opts.pluginDir));
  if (opts.liveDir) parts.push("--live-dir", shellQuote(opts.liveDir));
  return parts.join(" ");
}

export function buildSwarmEnv(
  baseEnv: NodeJS.ProcessEnv,
  opts: {
    coordRoot: string;
    system1: boolean;
    decisionUrl: string | null;
    decisionToken?: string;
    typescriptJs: string | null;
    criticPromotion: boolean;
  },
): Record<string, string> {
  const clean: Record<string, string> = {};
  const scrubbed = new Set<string>(SCRUBBED_SYSTEM1_ENV);
  for (const [k, v] of Object.entries(baseEnv)) {
    if (v === undefined) continue;
    if (/^PYTHON/i.test(k) || scrubbed.has(k)) continue;
    clean[k] = v;
  }
  clean.PYTHONPATH = join(opts.coordRoot, "src");
  clean.PYTHONDONTWRITEBYTECODE = "1";
  clean.SWARM_BOARD_BACKEND = opts.decisionUrl ? "decision-http" : "deterministic-sqlite";
  if (opts.decisionUrl) {
    clean.SWARM_DECISION_URL = opts.decisionUrl;
    if (opts.decisionToken) clean.SWARM_DECISION_HOOK_TOKEN = opts.decisionToken;
  }
  if (opts.system1) {
    clean.PAPRIKA_ENABLE_DECISION_CRITIC = "1";
  } else {
    clean.PAPRIKA_DISABLE_DECISION_CRITIC = "1";
  }
  if (opts.criticPromotion) {
    clean.PAPRIKA_SWARM_CRITIC_PROMOTES_BEST = "1";
  }
  if (opts.typescriptJs) {
    clean.SWARM_TYPESCRIPT_JS = opts.typescriptJs;
  }
  return clean;
}

export function buildPublicAdapterRequest(
  opts: AdapterExecOptions,
  prompt: string,
  cwd: string,
  root = REPO_ROOT,
): AgentRequest {
  const readOnly = opts.role === "critic";
  const pluginDir = opts.pluginDir ?? root;
  const bundled = isBuiltPlugin(pluginDir);
  const codexMcpCommand = bundled ? process.execPath : "bun";
  const codexMcpArgs = bundled ? [join(pluginDir, "src", "cli.js"), "serve"] : ["run", join(pluginDir, "src", "cli.ts"), "serve"];
  const extraArgs: string[] = [];
  if (opts.agent === "codex" && opts.reasoningEffort) {
    extraArgs.push("-c", `model_reasoning_effort="${opts.reasoningEffort}"`);
  }
  if (opts.agent === "codex" && opts.role === "critic" && process.env.PAPRIKA_REVIEW_KIND === "blind-ab") {
    extraArgs.push("--skip-git-repo-check");
  }
  if (opts.agent === "claude" && opts.role === "worker") {
    const recUsd = Number(process.env.PAPRIKA_RECOVERY_MAX_USD);
    if (Number.isFinite(recUsd) && recUsd > 0) {
      extraArgs.push("--max-budget-usd", String(Math.max(0.01, Math.floor(recUsd * 100) / 100)));
    }
  }
  const env: Record<string, string | undefined> = {};
  if (readOnly) env.PAPRIKA3D_REVIEW_ONLY = "1";
  if (opts.billing === "api") {
    if (opts.agent === "claude" && !process.env.ANTHROPIC_API_KEY) {
      throw new Error("paprika3d swarm: --billing api with Claude requires ANTHROPIC_API_KEY");
    }
    if (opts.agent === "codex" && !process.env.CODEX_API_KEY && !process.env.OPENAI_API_KEY) {
      throw new Error("paprika3d swarm: --billing api with Codex requires CODEX_API_KEY or OPENAI_API_KEY");
    }
    if (opts.agent === "agy" && !process.env.GEMINI_API_KEY) {
      throw new Error("paprika3d swarm: --billing api with Antigravity requires GEMINI_API_KEY");
    }
    if (opts.agent === "codex" && !process.env.CODEX_API_KEY && process.env.OPENAI_API_KEY) {
      env.CODEX_API_KEY = process.env.OPENAI_API_KEY;
    }
  }
  return {
    cwd,
    prompt,
    model: opts.model,
    turns: opts.maxTurns,
    readOnly,
    allowWeb: false,
    plugin: true,
    pluginDir,
    codexMcpCommand,
    codexMcpArgs,
    codexEnvVars: CODEX_MCP_ENV_VARS,
    extraArgs,
    ...(Object.keys(env).length ? { env } : {}),
  };
}

function stageAgySwarmGuards(cwd: string, readOnly: boolean): () => void {
  const agentsDir = join(cwd, ".agents");
  const pluginsDir = join(agentsDir, "plugins");
  const hadAgents = existsSync(agentsDir);
  const hadPlugins = existsSync(pluginsDir);
  const hookDir = join(pluginsDir, "paprika-swarm-hooks");
  mkdirSync(hookDir, { recursive: true });
  const noPublish = `node -e 'const d=JSON.parse(require("fs").readFileSync(0,"utf8"));const t=d?.toolCall?.args?.ToolName;console.log(JSON.stringify(t==="publish"?{decision:"deny",reason:"unattended swarm sessions never publish"}:{decision:"allow"}))'`;
  const preToolUse: object[] = [{ matcher: "call_mcp_tool", hooks: [{ type: "command", command: noPublish, timeout: 5 }] }];
  if (readOnly) {
    preToolUse.push({
      matcher: AGY_JUDGE_BLOCK,
      hooks: [{ type: "command", command: `printf '{"decision":"deny","reason":"critic sessions are read-only"}'`, timeout: 5 }],
    });
  }
  writeFileSync(join(hookDir, "plugin.json"), JSON.stringify({ name: "paprika-swarm-hooks", version: "0.0.1" }, null, 2) + "\n");
  writeFileSync(join(hookDir, "hooks.json"), JSON.stringify({ "paprika-swarm": { PreToolUse: preToolUse } }, null, 2) + "\n");
  return () => {
    rmSync(hookDir, { recursive: true, force: true });
    if (!hadPlugins && existsSync(pluginsDir) && !readdirSync(pluginsDir).length) rmSync(pluginsDir, { recursive: true, force: true });
    if (!hadAgents && existsSync(agentsDir) && !readdirSync(agentsDir).length) rmSync(agentsDir, { recursive: true, force: true });
  };
}

/** Newest whole-frame `look` picture under `cwd` since `sinceMs`: the one the critic just judged. */
function newestLookShot(cwd: string, sinceMs: number): string | null {
  const runs = join(cwd, "paprika3d", "runs");
  if (!existsSync(runs)) return null;
  let best: { path: string; at: number } | null = null;
  for (const rel of readdirSync(runs, { recursive: true, encoding: "utf8" })) {
    if (!/(?:^|[\\/])look-[^\\/]*\.png$/.test(rel) || /-(?:ids|zoom|diff)\.png$/.test(rel)) continue;
    const path = join(runs, rel);
    const at = statSync(path).mtimeMs;
    if (at >= sinceMs && (!best || at > best.at)) best = { path, at };
  }
  return best?.path ?? null;
}

/**
 * `--live-dir`: what a viewer needs while the swarm runs. Each agent writes only its own
 * `live-workers/<agentId>.json`, so parallel agents never share a file, and a critic leaves the picture it judged at
 * `screenshots/wave-<n>.png`. Best effort: a failed write never fails the agent.
 */
export function trackLiveAgent(liveDir: string, agentId: string, role: "worker" | "critic", cwd: string) {
  const wave = Number(/^(?:w|critic-|blind-ab-w)(\d+)/.exec(agentId)?.[1] ?? 0);
  const name = agentId.replace(/[^A-Za-z0-9_.-]+/g, "-");
  const startedMs = Date.now();
  const startedAt = new Date(startedMs).toISOString();
  const write = (status: "running" | "ok" | "failed", extra: { costUsd?: number; tokens?: number; error?: string | null } = {}) => {
    try {
      const dir = join(liveDir, "live-workers");
      mkdirSync(dir, { recursive: true });
      const now = new Date().toISOString();
      const tmp = join(dir, `.${name}.${process.pid}.tmp`);
      writeFileSync(tmp, JSON.stringify({
        agentId, role, wave, status, startedAt, updatedAt: now, finishedAt: status === "running" ? null : now,
        retries: 0, costUsd: extra.costUsd ?? 0, tokens: extra.tokens ?? 0, error: extra.error ?? null,
      }) + "\n");
      renameSync(tmp, join(dir, `${name}.json`));
    } catch {}
  };
  write("running");
  return {
    end(ok: boolean, extra: { costUsd?: number; tokens?: number; error?: string | null } = {}) {
      if (role === "critic" && wave > 0) {
        try {
          const shot = newestLookShot(cwd, startedMs);
          if (shot) {
            mkdirSync(join(liveDir, "screenshots"), { recursive: true });
            copyFileSync(shot, join(liveDir, "screenshots", `wave-${wave}.png`));
          }
        } catch {}
      }
      write(ok ? "ok" : "failed", extra);
    },
  };
}

function hasVerdict(text: string, blindAb = false): boolean {
  try {
    const grade = JSON.parse(text.trim().replace(/^```(?:json)?\s*|\s*```$/g, ""));
    if (blindAb) {
      const w = typeof grade.winner === "string" ? grade.winner.trim().toUpperCase() : "";
      if (typeof grade.summary !== "string" || !grade.summary.trim()) return false;
      if (w === "TIE") return true;
      const pair = grade.regression ?? grade;
      return (w === "A" || w === "B") && (grade.split || grade.retest ||
        ["inputs", "a", "b"].every(key => typeof pair[key] === "string" && pair[key].trim()));
    }
    return typeof grade.score === "number" && grade.score >= 1 && grade.score <= 10 &&
      typeof grade.summary === "string" && grade.summary.trim() !== "";
  } catch { return false; }
}

function createAdapterHeartbeat(intervalMs?: number): () => void {
  const raw = intervalMs ?? Number(process.env.PAPRIKA_ADAPTER_HEARTBEAT_MS ?? 15_000);
  const stepMs = Number.isFinite(raw) ? Math.max(0, raw) : 15_000;
  let lastEmitAt = Date.now();
  return () => {
    if (stepMs <= 0) return;
    const now = Date.now();
    if (now - lastEmitAt < stepMs) return;
    lastEmitAt = now;
    process.stderr.write("[heartbeat] active\n");
  };
}

// Only inspection needs the game tools. A wrap-up may use the same session's
// evidence once, within the original time, turn and dollar limits.
function wrapUp(group?: Criterion[], blindAb = false) {
  return blindAb
    ? 'Stop investigating. Do not use tools. Return only the requested JSON blind A/B verdict from evidence already collected. ' +
      'Include winner ("A", "B", or "TIE"), confidence, summary, criteria_winners, glitches, and lane_tasks. ' +
      'Report matched inputs, a and b. For a reproduced failure include regression with side, inputs, a and b. Include split or retest if supported. Genuine ties are allowed.'
    : group
      ? "Stop investigating. Do not use tools. Return the assigned JSON only, including summary, glitches, lane_tasks " +
        "and criteria with id, score and evidence for precisely these IDs: " + group.map(c => c.id).join(", ") +
        ". Use only collected evidence. Mark missing scores null."
      : "Stop investigating. Do not use tools. Return only the requested JSON verdict from evidence already collected. " +
        "Include score, summary with criterion ratings and evidence, glitches and lane_tasks. Mark unknowns unverified. " +
        "If there is insufficient evidence to grade, return a null score.";
}

function combinedUsage(first: AgentResult, verdict: AgentResult): AgentResult {
  const costUsd = typeof first.costUsd === "number" && typeof verdict.costUsd === "number"
    ? first.costUsd + verdict.costUsd : "unknown";
  const tokens = first.tokens + verdict.tokens;
  return {
    ...verdict, costUsd, tokens, turns: first.turns + verdict.turns,
    usage: {
      costUsd, tokens,
      inputTokens: (first.usage.inputTokens ?? 0) + (verdict.usage.inputTokens ?? 0),
      outputTokens: (first.usage.outputTokens ?? 0) + (verdict.usage.outputTokens ?? 0),
    },
  };
}

async function codexReview(req: AgentRequest, opts: AdapterExecOptions, deadline: number, group?: Criterion[], blindAb = false, onActivity?: () => void): Promise<AgentResult> {
  const adapter = resolveAdapter({ agent: "codex" });
  const remaining = deadline - Date.now();
  if (remaining <= 0) throw new Error("Review deadline expired");
  const reserve = Math.min(codexBudgets(opts).verdictMs, Math.floor(remaining / 3));
  const margin = Math.min(5_000, Math.floor(remaining / 10));
  const inspectUntil = deadline - reserve - margin;
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), Math.max(1, inspectUntil - Date.now()));
  let first: AgentResult;
  try {
    first = await runAdapterCommand(adapter, {
      ...req,
      prompt: req.prompt + `\nFinish by ${new Date(inspectUntil).toISOString()}. Prioritize changed systems. Stop testing early enough to return the JSON verdict, marking any unsupported findings unverified.`,
    }, { signal: stop.signal, onActivity });
  } finally { clearTimeout(timer); }
  if (!first.sessionId || first.rateLimited || (!first.ok && !stop.signal.aborted) ||
      (first.ok && (group ? partialGrade(first.text, group) : hasVerdict(first.text, blindAb)))) return first;
  const timeoutMs = Math.min(reserve, deadline - Date.now() - Math.min(1_500, margin));
  if (timeoutMs <= 0) return first;
  const resumePrompt = wrapUp(group, blindAb);
  const verdict = await runAdapterCommand(adapter, {
    ...req, resumeSessionId: first.sessionId, plugin: false, readOnly: true, allowWeb: false, timeoutMs,
    prompt: resumePrompt,
  }, { onActivity });
  return combinedUsage(first, verdict);
}

function reviewAllowance(pool: number, count: number, perAgent: number) {
  const share = Math.min(pool / count, perAgent > 0 ? perAgent : Infinity);
  return Math.floor(share * 100) / 100;
}

type FinishReview = (available: number) => Promise<AgentResult>;

async function claudeReview(req: AgentRequest, deadline: number, allowance: number,
  group: Criterion[] | undefined, blind: boolean, onActivity?: () => void,
  defer?: (finish: FinishReview) => void): Promise<AgentResult> {
  const adapter = resolveAdapter({ agent: "claude" });
  const valid = (text: string) => group ? !!partialGrade(text, group) : hasVerdict(text, blind);
  const remaining = deadline - Date.now();
  if (remaining <= 0) throw new Error("Review deadline expired");
  if (Number.isFinite(allowance) && allowance < 0.01) throw new Error("Review budget exhausted");
  const reserve = Math.min(90_000, Math.floor(remaining / 3));
  const finish = deadline - reserve;
  const args = (amount: number) => [...(req.extraArgs ?? []),
    ...(Number.isFinite(amount) ? ["--max-budget-usd", String(amount)] : [])];
  const prompt = req.prompt + `\nCheck the assigned items first. Finish testing by ${new Date(finish).toISOString()}.` +
    (req.turns ? ` Return the JSON by turn ${Math.max(1, req.turns - 2)} of ${req.turns}.` : "") +
    " Give the verdict as soon as you have evidence. Mark untested items unverified.";
  // Once wrap-up begins, deny more inspections without terminating the process.
  const deny = 'if(Date.now()>=' + finish + '){console.error("Time to finish. Stop using tools and return the JSON verdict from your observations now.");process.exit(2)}';
  const settingsJson = JSON.stringify({ hooks: { PreToolUse: [{ matcher: ".*", hooks: [
    { type: "command", command: "node -e " + shellQuote(deny), timeout: 4 },
  ] }] } });
  let limit = "";
  async function run(request: AgentRequest) {
    let terminal = "";
    const result = await runAdapterCommand(adapter, request, { onActivity, onStdoutLine(line) {
      // The terminal JSON can follow a progress note in the assistant stream.
      try {
        const event = JSON.parse(line);
        if (event.type !== "result") return;
        limit = event.subtype === "error_max_turns" || event.subtype === "error_max_budget_usd" ? event.subtype : "";
        terminal = !event.is_error && typeof event.result === "string" ? event.result : "";
      } catch { /* stream diagnostics */ }
    } });
    return result.ok && valid(terminal) ? { ...result, text: terminal } : result;
  }
  const first = await run({
    ...req, prompt, env: { ...req.env, SWARM_TASK: prompt }, settingsJson, timeoutMs: remaining,
    turns: req.turns && req.turns > 1 ? req.turns - 1 : req.turns, extraArgs: args(allowance),
  });
  if (first.ok && valid(first.text)) return first;
  if (!first.sessionId || first.rateLimited || (!first.ok && !limit) || typeof first.costUsd !== "number" ||
      (req.turns && first.turns >= req.turns)) return first;
  const finishReview: FinishReview = async available => {
    const timeoutMs = Math.min(reserve, deadline - Date.now());
    if (!Number.isFinite(available) || available < 0.01 || timeoutMs < 250) return first;
    const verdictPrompt = wrapUp(group, blind);
    const verdict = await run({
      ...req, resumeSessionId: first.sessionId, plugin: false, readOnly: true, allowWeb: false,
      prompt: verdictPrompt, env: { ...req.env, SWARM_TASK: verdictPrompt }, turns: 1, timeoutMs,
      extraArgs: [...args(available), "--strict-mcp-config", "--tools", ""],
    });
    return combinedUsage(first, verdict);
  };
  if (defer && limit === "error_max_budget_usd") {
    defer(finishReview);
    return first;
  }
  return finishReview(reviewAllowance(allowance - first.costUsd, 1, 0));
}

async function fullReview(req: AgentRequest, opts: AdapterExecOptions, deadline: number, cleanups: (() => void)[], onActivity?: () => void) {
  const adapter = resolveAdapter({ agent: opts.agent });
  const blindAb = process.env.PAPRIKA_REVIEW_KIND === "blind-ab";
  const budget = Number(process.env.PAPRIKA_REVIEW_USD);
  const perAgent = Number(process.env.PAPRIKA_REVIEW_AGENT_USD);
  const time = deadline - Date.now();
  if (time <= 0) throw new Error("Review deadline expired");
  // Leave the coordinator time to validate the revision, save usage and emit JSON.
  const end = deadline - Math.min(5_000, Math.floor(time / 12));
  const pending = new Map<number, FinishReview>();
  function inspect(request: AgentRequest, count: number, group?: Criterion[], index?: number) {
    const timeoutMs = end - Date.now();
    if (timeoutMs <= 0) throw new Error("Review deadline expired");
    if (opts.agent === "codex") return codexReview(request, opts, end, group, blindAb, onActivity);
    if (opts.agent === "claude") return claudeReview(request, end, reviewAllowance(budget, count, perAgent),
      group, blindAb, onActivity, index === undefined ? undefined : finish => pending.set(index, finish));
    return runAdapterCommand(adapter, { ...request, timeoutMs }, { onActivity });
  }
  const single = () => inspect(req, 1);
  if (blindAb) return single();
  const builders = Number(process.env.PAPRIKA_REVIEW_BUILDERS);
  if (!(builders >= 4) || (opts.agent === "claude" && !(budget > 0))) return single();
  const dirs = [req.cwd];
  let plan: ReturnType<typeof reviewPlan>;
  try {
    plan = reviewPlan(req.cwd, builders, process.env.PAPRIKA_REVIEW_BASE ?? "");
    if (!plan.groups.length || (opts.agent === "claude" && budget < plan.groups.length * 0.01)) return single();
    for (let i = 1; i < plan.groups.length; i++) {
      const dir = reviewCopy(req.cwd, plan.sha);
      cleanups.push(() => rmSync(dir, { recursive: true, force: true }));
      if (opts.agent === "agy") cleanups.push(stageAgySwarmGuards(dir, true));
      dirs.push(dir);
    }
  } catch {
    // Repositories without a checked-in brief or an isolatable snapshot still get the regular judge.
    return single();
  }
  const { sha, groups } = plan;
  const wave = /^critic-(\d+)$/.exec(process.env.SWARM_AGENT_ID ?? "")?.[1];
  const startedAt = Date.now();
  const saved: (AgentResult | undefined)[] = groups.map(() => undefined);
  function save(unchanged?: boolean) {
    if (!opts.liveDir || !wave) return;
    try {
      const folder = join(opts.liveDir, "reviews");
      mkdirSync(folder, { recursive: true });
      const reviewers = saved.map((part, i) => {
        const marks = part?.ok ? partialGrade(part.text, groups[i]) : null;
        return { criteria: groups[i].map(item => item.id), tokens: part?.tokens, costUsd: part?.costUsd,
          complete: !!marks, marks, status: !part ? "pending" : marks ? "complete" : part.rateLimited
            ? "rate limited" : part.ok ? "unusable verdict" : "session failed" };
      });
      const path = join(folder, `wave-${wave}.json`);
      const temp = path + "." + process.pid + ".tmp";
      writeFileSync(temp, JSON.stringify({ sha, unchanged, elapsedMs: Date.now() - startedAt, reviewers }));
      renameSync(temp, path);
    } catch { /* Only the combined verdict can promote a revision. */ }
  }
  const settled = await Promise.allSettled(groups.map(async (group, i) => {
    const part = partialRequest(req, dirs[i], group, i, groups.length);
    const id = i === 0 ? process.env.SWARM_AGENT_ID : `review-${wave ?? 0}-${i + 1}`;
    part.env = { ...part.env, SWARM_AGENT_ID: id, SWARM_TASK: part.prompt };
    const started = Date.now();
    const result = await inspect(part, groups.length, group, i);
    saved[i] = result;
    save();
    if (i && opts.liveDir && wave) {
      try {
        const shot = newestLookShot(dirs[i], started);
        if (shot) {
          mkdirSync(join(opts.liveDir, "screenshots"), { recursive: true });
          copyFileSync(shot, join(opts.liveDir, "screenshots", `${id}.png`));
        }
      } catch { /* A missing screenshot cannot change the grade. */ }
    }
    return result;
  }));
  // Do not tear down any browser's directory until all of the children are done.
  const parts = settled.map((part): AgentResult => part.status === "fulfilled" ? part.value : {
    kind: opts.agent, ok: false, text: "", turns: 0, tokens: 0, costUsd: "unknown", usage: { tokens: 0, costUsd: "unknown" },
    rateLimited: false, rateLimitMessage: null, exitCode: 1,
  });
  const sameRevision = () => dirs.every(cwd => {
    const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd, encoding: "utf8" });
    return head.status === 0 && head.stdout.trim() === sha &&
      spawnSync("git", ["diff", "--quiet", "HEAD", "--"], { cwd }).status === 0;
  });
  // Once all receipts are in, an exhausted share may borrow unused capacity for
  // a verdict only. Never guess at the cost of an interrupted session.
  if (pending.size && sameRevision()) {
    const spent = parts.reduce((sum, p) => sum + (typeof p.costUsd === "number" ? p.costUsd : Infinity), 0);
    const share = reviewAllowance(budget - spent, pending.size, 0);
    if (share >= 0.01) await Promise.all([...pending].map(async ([i, finish]) => {
      const cap = perAgent > 0 ? perAgent - Number(parts[i].costUsd) : Infinity;
      const available = reviewAllowance(Math.min(share, cap), 1, 0);
      parts[i] = await finish(available);
      saved[i] = parts[i];
      save();
    }));
  }
  const unchanged = sameRevision();
  parts.forEach((part, i) => { saved[i] = part; });
  save(unchanged);
  return combineReviews(groups, parts, unchanged);
}

export async function runPublicAdapterExec(argv: string[]): Promise<number> {
  if (isEnterprise()) {
    process.stderr.write(
      "paprika3d swarm --adapter-exec: refused in enterprise builds; run swarms through the supervised enterprise workflow.\n",
    );
    return 2;
  }
  const val = (name: string) => {
    const i = argv.indexOf(name);
    return i >= 0 ? argv[i + 1] : undefined;
  };
  const role: "worker" | "critic" = val("--role") === "critic" ? "critic" : "worker";
  const agentRaw = val("--agent") ?? "claude";
  if (agentRaw !== "claude" && agentRaw !== "codex" && agentRaw !== "agy") {
    process.stderr.write(`paprika3d swarm --adapter-exec: unsupported --agent "${agentRaw}"\n`);
    return 2;
  }
  const prompt = (process.env.SWARM_TASK ?? "").trim();
  if (!prompt) {
    process.stderr.write("paprika3d swarm --adapter-exec: SWARM_TASK env var is required\n");
    return 2;
  }
  const maxTurnsRaw = val("--max-turns");
  const billingRaw = val("--billing");
  const effortRaw = val("--reasoning-effort");
  const opts: AdapterExecOptions = {
    role,
    agent: agentRaw,
    model: val("--model"),
    maxTurns: maxTurnsRaw ? Number(maxTurnsRaw) : undefined,
    billing: billingRaw === "api" ? "api" : undefined,
    reasoningEffort:
      effortRaw === "low" || effortRaw === "medium" || effortRaw === "high" || effortRaw === "xhigh"
        ? effortRaw
        : undefined,
    allowUnmetered: argv.includes("--allow-unmetered"),
    pluginDir: val("--plugin-dir"),
    liveDir: val("--live-dir"),
  };

  const cwd = process.cwd();
  const memoryRoot = process.env.PAPRIKA3D_DESIGN_ROOT;
  const guidance = role === "worker" && memoryRoot && process.env.PAPRIKA3D_DESIGN_MEMORY === "1"
    ? await (await import("./design-memory.ts")).builderDefaults(memoryRoot, true) : undefined;
  const req = buildPublicAdapterRequest(opts, prompt + (guidance?.hint ?? ""), cwd);
  const adapter = resolveAdapter({ agent: opts.agent as AgentKind });
  const cleanups = opts.agent === "agy" ? [stageAgySwarmGuards(cwd, role === "critic")] : [];
  const cleanup = () => { for (const fn of cleanups.splice(0).reverse()) fn(); };
  const agentId = process.env.SWARM_AGENT_ID;
  const live = opts.liveDir && agentId ? trackLiveAgent(opts.liveDir, agentId, role, cwd) : null;
  // The coordinator stops an agent by signalling its whole process group, so the agent CLI gets this too.
  const onTerm = () => {
    live?.end(false, { error: "stopped or timed out" });
    cleanup();
    process.exit(143);
  };
  if (live || role === "critic") process.once("SIGTERM", onTerm);
  try {
    const onActivity = createAdapterHeartbeat();
    const deadline = Number(process.env.PAPRIKA_REVIEW_DEADLINE_MS);
    const res = role === "critic" && Number.isFinite(deadline)
      ? await fullReview(req, opts, deadline, cleanups, onActivity)
      : await runAdapterCommand(adapter, req, { onActivity });
    if (guidance) { res.text = guidance.redact(res.text); if (res.stderr) res.stderr = guidance.redact(res.stderr); }
    live?.end(res.ok, {
      costUsd: typeof res.costUsd === "number" ? res.costUsd : undefined,
      tokens: typeof res.tokens === "number" ? res.tokens : undefined,
      error: res.ok ? null : (res.stderr || res.text || "agent failed").trim().slice(0, 240),
    });
    // Emit one Claude-compatible JSON summary line for paprika_swarm.py's parser.
    // Never coerce "unknown" cost to 0: omit total_cost_usd when unmetered.
    const payload: Record<string, unknown> = {
      type: "result",
      is_error: !res.ok,
      result: res.text,
      num_turns: res.turns,
      usage: {
        input_tokens: res.usage.inputTokens ?? 0,
        output_tokens: res.usage.outputTokens ?? 0,
      },
      cost_status: typeof res.costUsd === "number" ? "metered" : "unknown",
      ...(typeof res.costUsd === "number" ? { total_cost_usd: res.costUsd } : {}),
    };
    process.stdout.write(JSON.stringify(payload) + "\n");
    if (res.stderr) process.stderr.write(res.stderr);
    return res.ok ? 0 : (res.exitCode ?? 1);
  } catch (e) {
    live?.end(false, { error: (e as Error).message.slice(0, 240) });
    throw e;
  } finally {
    process.off("SIGTERM", onTerm);
    guidance?.close();
    cleanup();
  }
}

export async function runSwarmCli(cli: SwarmCliArgs): Promise<{ ok: boolean; text: string; result: SwarmLocalResult }> {
  if (isEnterprise()) {
    throw new Error(
      "paprika3d swarm is disabled in enterprise builds. In Paprika Studio, start one from the Swarms screen.",
    );
  }

  const resolvedAgent = resolveAgent({ agent: cli.agent, model: cli.model });
  if (resolvedAgent !== "claude" && resolvedAgent !== "codex" && resolvedAgent !== "agy") {
    throw new Error(`paprika3d swarm: --agent must be claude, codex, or agy, not ${resolvedAgent}`);
  }
  if (cli.reasoningEffort && resolvedAgent !== "codex") {
    throw new Error("paprika3d swarm: --reasoning-effort is only available with Codex");
  }

  const metered = resolvedAgent === "claude";
  if (!metered && (cli.maxSwarmUsd !== undefined || cli.maxAgentUsd !== undefined) && !cli.allowUnmetered) {
    throw new Error(
      `paprika3d swarm: --max-swarm-usd / --max-agent-usd cannot be enforced for ${resolvedAgent} because ${resolvedAgent} does not report authoritative USD cost. Omit USD caps (bound with --minutes and --max-waves) or pass --allow-unmetered to acknowledge unmetered execution.`,
    );
  }

  const request = cli.request?.trim();
  if (request && request.length > MAX_REQUEST_CHARS) {
    throw new Error(`paprika3d swarm: --request is at most ${MAX_REQUEST_CHARS} characters. Put the rest in BRIEF.md.`);
  }

  const projectDir = cli.projectDir ? realish(cli.projectDir) : undefined;
  const briefPath = projectDir ? join(projectDir, "BRIEF.md") : undefined;
  const lookPath = projectDir ? join(projectDir, "LOOK.md") : undefined;
  const prompt =
    cli.prompt ??
    (cli.promptFile ? readFileSync(resolve(cli.promptFile), "utf8").trim() : undefined) ??
    (briefPath && existsSync(briefPath) ? readFileSync(briefPath, "utf8").trim() : undefined);
  const existingGitProject = Boolean(projectDir && existsSync(join(projectDir, ".git")));
  if (!cli.preset && !prompt && !existingGitProject) {
    throw new Error(
      "paprika3d swarm: provide --preset <tilt-shift-train|papercraft-rts|diablo-rpg>, --prompt / --prompt-file, or --project-dir containing BRIEF.md",
    );
  }

  const decisionUrl = cli.decisionUrl ? validateDecisionUrl(cli.decisionUrl, Boolean(cli.allowRemoteDecisionUrl)) : null;
  const system1 = Boolean(cli.system1);
  const structuralRecheck = cli.structuralRecheck !== false;
  const criticPromotion = cli.criticPromotion !== false;

  const coordRoot = resolveCoordinatorRoot(cli.coordinatorDir);
  const scriptPath = join(coordRoot, "scripts", "paprika_swarm_smoke.py");
  const slug = cli.preset || (projectDir ? projectDir.split(/[\\/]/).pop() || "custom" : "custom");
  const runId = newRunId(slug);
  // A swarm on a project gets a folder of its own, so runs never mix their spend. One from a prompt makes its game here.
  const outDir = realish(cli.cwd ?? (projectDir ? join(swarmsDir(), runId) : "."));
  const reportPath = join(outDir, `${slug}-swarm-report.json`);
  const promptPath = prompt && !cli.preset && !projectDir ? join(outDir, ".paprika-swarm-prompt.md") : undefined;
  const paprikaBin = resolvePaprikaBin(cli.paprikaBin);
  const paprikaRoot = REPO_ROOT;

  const py = resolvePythonBinary();
  if (!py && !cli.dryRun) {
    throw new Error("paprika3d swarm: Python 3.10+ is required (tried python3, python, py -3) and was not found on PATH.");
  }
  const pythonBin = py?.bin ?? "python3";
  const pythonPrefixArgs = py?.prefixArgs ?? [];

  const typescriptJs = resolveTypescript5Js(projectDir);
  const model = cli.model ?? (resolvedAgent === "claude" ? "opus" : undefined);
  const liveDir = cli.liveDir ? resolve(cli.liveDir) : outDir;
  const workerCmd = buildAdapterOverrideCommand(
    {
      role: "worker",
      agent: resolvedAgent,
      model,
      maxTurns: cli.maxTurns ?? 18,
      billing: cli.billing,
      reasoningEffort: cli.reasoningEffort,
      allowUnmetered: cli.allowUnmetered,
      pluginDir: paprikaRoot,
      liveDir,
    },
    paprikaBin,
  );
  const criticCmd = buildAdapterOverrideCommand(
    {
      role: "critic",
      agent: resolvedAgent,
      model,
      maxTurns: cli.maxTurns ?? 20,
      billing: cli.billing,
      reasoningEffort: cli.reasoningEffort,
      allowUnmetered: cli.allowUnmetered,
      pluginDir: paprikaRoot,
      liveDir,
    },
    paprikaBin,
  );

  const matchSource = [
    prompt ?? cli.preset ?? "",
    lookPath && existsSync(lookPath) ? readFileSync(lookPath, "utf8") : "",
  ]
    .filter(Boolean)
    .join("\n");
  const matchedSkills =
    cli.styleSkills !== undefined
      ? cli.styleSkills.map(s => s.trim()).filter(Boolean)
      : matchSkills(`3d three.js game ${matchSource}`, projectDir ?? outDir)
          .map(m => m.skill)
          .filter(s => s !== "threejs-game");

  const command = [
    pythonBin,
    ...pythonPrefixArgs,
    scriptPath,
    "--mode", "swarm",
    "--harness", resolvedAgent,
    "--run-id", runId,
    "--claude-model", model ?? "opus",
    "--out-dir", outDir,
    "--workers", String(cli.workers ?? 8),
    "--waves", String(cli.waves ?? 2),
    "--wave2-mode", cli.wave2Mode ?? "split",
    "--max-wave2-lanes", String(cli.maxWave2Lanes ?? 3),
    "--worker-timeout-s", String(cli.workerTimeoutS ?? 480),
    "--heavy-worker-timeout-s", String(cli.heavyWorkerTimeoutS ?? 600),
    "--idle-timeout-s", String(cli.idleTimeoutS ?? 240),
    "--max-turns", String(cli.maxTurns ?? 18),
    "--paprika-bin", paprikaBin,
    "--paprika-root", paprikaRoot,
    "--worker-command-override", workerCmd,
    "--critic-command-override", criticCmd,
  ];
  if (metered) {
    if (cli.maxAgentUsd !== undefined) command.push("--max-agent-usd", String(cli.maxAgentUsd));
    command.push("--max-swarm-usd", String(cli.maxSwarmUsd ?? 25));
  }
  if (structuralRecheck) command.push("--structural-recheck");
  if (!criticPromotion) command.push("--disable-critic-promotion");
  if (projectDir) command.push("--project-dir", projectDir);
  if (cli.preprod) command.push("--preprod");
  if (cli.minutes !== undefined && cli.minutes > 0) command.push("--minutes", String(cli.minutes));
  if (cli.maxWaves !== undefined && cli.maxWaves > 0) command.push("--max-waves", String(cli.maxWaves));
  if (cli.targetScore !== undefined && cli.targetScore > 0) command.push("--target-score", String(cli.targetScore));
  if (cli.plateauWaves !== undefined && cli.plateauWaves > 0) command.push("--plateau-waves", String(cli.plateauWaves));
  const plateauRecovery = Boolean(cli.plateauRecovery);
  const blindAb = Boolean(cli.blindAb);
  if (plateauRecovery) command.push("--plateau-recovery");
  if (blindAb) command.push("--blind-ab");
  if (cli.repeatFindingThreshold !== undefined && cli.repeatFindingThreshold > 0) {
    command.push("--repeat-finding-threshold", String(Math.floor(cli.repeatFindingThreshold)));
  }
  if (cli.failedFixThreshold !== undefined && cli.failedFixThreshold > 0) {
    command.push("--failed-fix-threshold", String(Math.floor(cli.failedFixThreshold)));
  }
  if (cli.reassessThreshold !== undefined && cli.reassessThreshold > 0) {
    command.push("--reassess-threshold", String(Math.floor(cli.reassessThreshold)));
  }
  if (cli.maxReassessments !== undefined && cli.maxReassessments >= 0) {
    command.push("--max-reassessments", String(Math.floor(cli.maxReassessments)));
  }
  if (cli.waveCheckpointDir) command.push("--wave-checkpoint-dir", resolve(cli.waveCheckpointDir));
  if (matchedSkills.length) command.push("--style-skills", matchedSkills.join(","));
  if (cli.preset) command.push("--preset", cli.preset);
  if (cli.title) command.push("--title", cli.title);
  if (promptPath) command.push("--prompt-file", promptPath);

  const env = buildSwarmEnv(process.env, {
    coordRoot,
    system1,
    decisionUrl,
    decisionToken: cli.decisionToken,
    typescriptJs,
    criticPromotion,
  });

  delete env.PAPRIKA3D_DESIGN_ROOT;
  if (projectDir && env.PAPRIKA3D_DESIGN_MEMORY === "1") env.PAPRIKA3D_DESIGN_ROOT = projectDir;
  if (cli.dryRun) {
    const plan = {
      coordinatorRoot: coordRoot,
      pythonBin,
      pythonPrefixArgs,
      paprikaBin,
      paprikaRoot,
      agent: resolvedAgent,
      model,
      metered,
      system1,
      boardBackend: (decisionUrl ? "decision-http" : "deterministic-sqlite") as "deterministic-sqlite" | "decision-http",
      decisionUrl,
      structuralRecheck,
      typescriptJs,
      criticPromotion,
      plateauRecovery,
      blindAb,
      matchedSkills,
      command,
      env: {
        PYTHONPATH: env.PYTHONPATH!,
        PYTHONDONTWRITEBYTECODE: env.PYTHONDONTWRITEBYTECODE!,
        SWARM_BOARD_BACKEND: env.SWARM_BOARD_BACKEND!,
        ...(env.SWARM_DECISION_URL ? { SWARM_DECISION_URL: env.SWARM_DECISION_URL } : {}),
        ...(env.PAPRIKA_DISABLE_DECISION_CRITIC ? { PAPRIKA_DISABLE_DECISION_CRITIC: env.PAPRIKA_DISABLE_DECISION_CRITIC } : {}),
        ...(env.PAPRIKA_ENABLE_DECISION_CRITIC ? { PAPRIKA_ENABLE_DECISION_CRITIC: env.PAPRIKA_ENABLE_DECISION_CRITIC } : {}),
        ...(env.PAPRIKA_SWARM_CRITIC_PROMOTES_BEST ? { PAPRIKA_SWARM_CRITIC_PROMOTES_BEST: env.PAPRIKA_SWARM_CRITIC_PROMOTES_BEST } : {}),
        ...(env.SWARM_TYPESCRIPT_JS ? { SWARM_TYPESCRIPT_JS: env.SWARM_TYPESCRIPT_JS } : {}),
      },
      outDir,
    };
    const result: SwarmLocalResult = {
      runner: "local",
      ok: true,
      dryRun: true,
      outDir,
      reportPath,
      summary: `dry-run: would run local Paprika Swarm (${cli.workers ?? 8} ${resolvedAgent} workers, ${cli.waves ?? 2} waves, board=${plan.boardBackend}, system1=${system1 ? "on" : "off"}, ast-repair=${typescriptJs ? "ts5" : "agent-fallback"}, cost=${metered ? `cap $${cli.maxSwarmUsd ?? 25}` : "unknown/unmetered"}) in ${projectDir ?? outDir}`,
      plan,
    };
    return { ok: true, text: JSON.stringify(result, null, 2), result };
  }

  if (!existsSync(scriptPath)) {
    throw new Error(
      `paprika3d swarm: coordinator script not found at ${scriptPath}. Reinstall paprika3d or set PAPRIKA_SWARM_COORDINATOR.`,
    );
  }
  const waves = cli.waves ?? 2;
  const evidence = projectDir && process.env.PAPRIKA3D_VERIFIED_ISSUES === "1"
    ? await (await import("./loop-evidence.ts")).assignment(projectDir,cli.minutes ?? 60) : undefined;
  const assignment = (request ?? "") + (evidence?.hint ?? "");
  if (assignment.length > MAX_REQUEST_CHARS) { await evidence?.finish(); throw Error("request leaves no room for a verified issue"); }
  const run = await startRun({
    v: 1,
    id: runId,
    projectDir: projectDir ?? join(outDir, `${slug}-swarm`),
    outDir,
    request: (request || prompt?.split("\n").map(l => l.replace(/^#+\s*/, "").trim()).find(Boolean) || cli.title || slug).slice(0, 300),
    agent: resolvedAgent,
    model: model ?? null,
    workers: cli.workers ?? 8,
    limits: {
      minutes: cli.minutes && cli.minutes > 0 ? cli.minutes : null,
      maxWaves: cli.maxWaves && cli.maxWaves > 0 ? cli.maxWaves : cli.minutes ? Math.max(waves, 10) : waves,
      targetScore: cli.targetScore && cli.targetScore > 0 ? cli.targetScore : null,
      maxUsd: metered ? cli.maxSwarmUsd ?? 25 : null,
    },
    metered,
    startedAt: new Date().toISOString(),
    finishedAt: null,
    status: "running",
    message: null,
  }, assignment || request);
  if (projectDir) {
    try {
      if (cli.prepareGit) prepareProjectGit(projectDir);
      preflightProjectDir(projectDir, { allowDirty: Boolean(cli.allowDirty) });
    } catch (e) {
      run.discard();
      await evidence?.finish();
      throw e;
    }
  }

  console.error(
    `paprika3d swarm: launching ${cli.workers ?? 8} parallel ${resolvedAgent} workers (burns tokens much faster than single-agent paprika-loop; cap with --workers, --minutes, --max-waves${metered ? ", or --max-swarm-usd" : ""}).`,
  );
  if (system1 && !process.env.GEMINI_API_KEY && !process.env.GOOGLE_API_KEY) {
    console.error("paprika3d swarm: --system1 requested but GEMINI_API_KEY is unset; continuing with the sighted Chrome agent critic alone.");
  }
  if (!metered) {
    console.error(`[swarm] ${resolvedAgent} cost is unknown (unmetered harness; bounded by wall-clock --minutes, --max-waves, and worker timeouts).`);
  }
  if (structuralRecheck) {
    console.error(
      typescriptJs
        ? `[swarm] structural repair active (zero-LLM JS/TS AST repair via ${typescriptJs}).`
        : "[swarm] structural repair active (no TypeScript 5.x lib/typescript.js found; JS/TS mismatches will use short isolated agent fallback).",
    );
  }
  if (plateauRecovery || blindAb) {
    console.error(
      `[swarm] adaptive features active (plateau-recovery=${plateauRecovery ? "on" : "off"}, blind-ab=${blindAb ? "drops and close scores" : "drops"}).`,
    );
  }

  if (promptPath && prompt) writeFileSync(promptPath, prompt + "\n");
  rmSync(reportPath, { force: true });

  const child = spawn(command[0]!, command.slice(1), { cwd: dirname(coordRoot), env, stdio: ["inherit", "inherit", "pipe"] });
  let stopped = false, tail = "";
  child.stderr.on("data", (chunk: Buffer) => {
    process.stderr.write(chunk);
    tail = (tail + chunk.toString()).slice(-4000);
  });
  // The coordinator ends its agents on SIGTERM, then itself. A second signal changes nothing.
  const stop = () => { stopped = true; child.kill("SIGTERM"); };
  const signals = ["SIGINT", "SIGTERM"] as const;
  for (const signal of signals) process.on(signal, stop);
  const unwatch = run.watch(stop);
  const status = await new Promise<number>(done => {
    child.on("error", e => { tail = e.message; done(1); });
    child.on("close", code => done(code ?? 1));
    child.on("exit", code => setTimeout(done, 500, code ?? 1)); // a process it left behind may hold stderr open
  });
  unwatch();
  for (const signal of signals) process.off(signal, stop);
  const ok = status === 0;
  // The exit status also fails a run in which no wave merged, though it ended by its own limits.
  const exported = ok || (() => {
    try { return (JSON.parse(readFileSync(reportPath, "utf8")) as { export_ok?: boolean }).export_ok === true; } catch { return false; }
  })();
  run.finish(stopped ? "stopped" : exported ? "succeeded" : "failed", stopped || exported ? null : (tail.trim().split("\n").at(-1) ?? "").slice(0, 300) || null);
  if (evidence) {
    let selected: string | undefined;
    if (exported && !stopped) try {
      const report = JSON.parse(readFileSync(reportPath, "utf8"));
      if (report.export_ok === true && /^[a-f0-9]{40}$/.test(report.best_sha)) selected = report.best_sha;
    } catch { /* no verified output */ }
    await evidence.finish(selected);
  }
  const result: SwarmLocalResult = {
    runner: "local",
    ok,
    outDir,
    reportPath,
    summary: `local Paprika Swarm exited with status ${status} in ${outDir}`,
  };
  return { ok, text: JSON.stringify(result, null, 2), result };
}
