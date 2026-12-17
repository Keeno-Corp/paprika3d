// Public, multi-harness Paprika Swarm CLI runner and adapter wrapper.
// Node APIs only: published builds bundle src/ for Node (never Bun.* or import.meta.dir).
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  CODEX_MCP_ENV_VARS,
  resolveAdapter,
  runAdapterCommand,
  type AgentKind,
  type AgentRequest,
} from "./agent.ts";
import { isEnterprise } from "./enterprise.ts";
import { resolveAgent } from "./loop.ts";
import { matchSkills } from "../hooks/route-skills-lib.ts";

export interface SwarmCliArgs {
  preset?: string;
  title?: string;
  prompt?: string;
  promptFile?: string;
  cwd?: string;
  projectDir?: string;
  workers?: number;
  waves?: number;
  minutes?: number;
  maxWaves?: number;
  targetScore?: number;
  plateauWaves?: number;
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
}

const THIS_FILE = fileURLToPath(import.meta.url);
const THIS_DIR = dirname(THIS_FILE);
export const REPO_ROOT = resolve(THIS_DIR, "..");

/** Env vars that could silently enable a System 1 model or Decision HTTP server if inherited. */
export const SCRUBBED_SYSTEM1_ENV = [
  "SWARM_DECISION_URL",
  "SWARM_DECISION_HOOK_TOKEN",
  "SWARM_DECISION_ADMIN_TOKEN",
  "SWARM_ORACLE_TOKEN",
  "SWARM_BOARD_BACKEND",
  "PAPRIKA_ENABLE_DECISION_CRITIC",
  "PAPRIKA_DISABLE_DECISION_CRITIC",
  "PAPRIKA_SWARM_CRITIC_PROMOTES_BEST",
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
  const env: Record<string, string | undefined> = {};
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
  };

  const cwd = process.cwd();
  const req = buildPublicAdapterRequest(opts, prompt, cwd);
  const adapter = resolveAdapter({ agent: opts.agent as AgentKind });
  const cleanup = opts.agent === "agy" ? stageAgySwarmGuards(cwd, role === "critic") : () => {};
  try {
    const res = await runAdapterCommand(adapter, req);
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
  } finally {
    cleanup();
  }
}

export async function runSwarmCli(cli: SwarmCliArgs): Promise<{ ok: boolean; text: string; result: SwarmLocalResult }> {
  if (isEnterprise()) {
    throw new Error(
      "paprika3d swarm is disabled in enterprise builds. Run enterprise and Paprika Studio swarms through the supervised enterprise workflow.",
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

  const projectDir = cli.projectDir ? resolve(cli.projectDir) : undefined;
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
  const outDir = resolve(cli.cwd ?? (projectDir ? dirname(projectDir) : "."));
  const slug = cli.preset || (projectDir ? projectDir.split(/[\\/]/).pop() || "custom" : "custom");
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
    },
    paprikaBin,
  );
  const criticCmd = buildAdapterOverrideCommand(
    {
      role: "critic",
      agent: resolvedAgent,
      model,
      maxTurns: Math.min(cli.maxTurns ?? 15, 15),
      billing: cli.billing,
      reasoningEffort: cli.reasoningEffort,
      allowUnmetered: cli.allowUnmetered,
      pluginDir: paprikaRoot,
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
    "--claude-model", model ?? "opus",
    "--out-dir", outDir,
    "--workers", String(cli.workers ?? 8),
    "--waves", String(cli.waves ?? 2),
    "--wave2-mode", cli.wave2Mode ?? "split",
    "--max-wave2-lanes", String(cli.maxWave2Lanes ?? 3),
    "--worker-timeout-s", String(cli.workerTimeoutS ?? 480),
    "--heavy-worker-timeout-s", String(cli.heavyWorkerTimeoutS ?? 600),
    "--idle-timeout-s", String(cli.idleTimeoutS ?? 150),
    "--max-turns", String(cli.maxTurns ?? 18),
    "--paprika-bin", paprikaBin,
    "--paprika-root", paprikaRoot,
    "--worker-command-override", workerCmd,
    "--critic-command-override", criticCmd,
  ];
  if (metered) {
    command.push("--max-agent-usd", String(cli.maxAgentUsd ?? 4));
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
  if (projectDir) {
    preflightProjectDir(projectDir, { allowDirty: Boolean(cli.allowDirty) });
  }

  console.error(
    `paprika3d swarm: launching ${cli.workers ?? 8} parallel ${resolvedAgent} workers (burns tokens much faster than single-agent paprika-loop; cap with --workers, --minutes, --max-waves${metered ? ", or --max-swarm-usd" : ""}).`,
  );
  if (system1 && !process.env.GEMINI_API_KEY && !process.env.GOOGLE_API_KEY) {
    console.error("paprika3d swarm: --system1 requested but GEMINI_API_KEY is unset; continuing with the sighted Chrome agent critic alone.");
  }
  if (!metered) {
    console.error(`paprika3d swarm: ${resolvedAgent} cost is unknown (unmetered harness; bounded by wall-clock --minutes, --max-waves, and worker timeouts).`);
  }
  if (structuralRecheck) {
    console.error(
      typescriptJs
        ? `paprika3d swarm: structural repair active (zero-LLM JS/TS AST repair via ${typescriptJs}).`
        : "paprika3d swarm: structural repair active (no TypeScript 5.x lib/typescript.js found; JS/TS mismatches will use short isolated agent fallback).",
    );
  }

  mkdirSync(outDir, { recursive: true });
  if (promptPath && prompt) writeFileSync(promptPath, prompt + "\n");

  const proc = spawnSync(command[0]!, command.slice(1), {
    cwd: dirname(coordRoot),
    env,
    stdio: "inherit",
  });
  const ok = proc.status === 0;
  const result: SwarmLocalResult = {
    runner: "local",
    ok,
    outDir,
    reportPath,
    summary: `local Paprika Swarm exited with status ${proc.status ?? 1} in ${outDir}`,
  };
  return { ok, text: JSON.stringify(result, null, 2), result };
}
