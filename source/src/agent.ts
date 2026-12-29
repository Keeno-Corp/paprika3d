// Harness-agnostic agent adapter layer for paprika3d loops and external orchestrators.
// Node APIs only: published builds bundle src/ for Node.
import { spawn } from "node:child_process";
import { createWriteStream } from "node:fs";
import { basename } from "node:path";

export type AgentKind = "claude" | "codex" | "agy" | "custom";

export interface AgentCapabilities {
  /** Emits structured JSON lines on stdout. */
  streamingJson: boolean;
  /** Supports resuming an existing session by ID. */
  supportsResume: boolean;
  /** Reports authoritative per-session USD cost in structured output. */
  reportsCostUsd: boolean;
  /** Supports an explicit per-session turn cap flag. */
  supportsMaxTurns: boolean;
  /** Supports a read-only / judge execution mode. */
  supportsReadOnly: boolean;
  /** Supports passing a system prompt file directly. */
  supportsSystemPromptFile: boolean;
}

export interface AgentUsage {
  tokens: number;
  /** Exact USD cost reported by the harness, or "unknown" when unavailable (never coerced to 0). */
  costUsd: number | "unknown";
  inputTokens?: number;
  outputTokens?: number;
  cacheReadTokens?: number;
  thinkingTokens?: number;
}

export interface AgentRequest {
  cwd: string;
  prompt: string;
  model?: string;
  systemPromptFile?: string;
  systemPromptText?: string;
  turns?: number;
  readOnly?: boolean;
  allowWeb?: boolean;
  plugin?: boolean;
  pluginDir?: string;
  resumeSessionId?: string;
  timeoutMs?: number;
  env?: Record<string, string | undefined>;
  /** Explicit binary or wrapper prefix (e.g. "claude" or "/path/wrapper --flag"). */
  command?: string;
  /** Custom CLI command template tokens (or string) supporting {{prompt}}, {{cwd}}, {{model}}, {{systemPromptFile}}, {{turns}}, {{resume}}. */
  commandTemplate?: string | string[];
  extraArgs?: string[];
  settingsJson?: string;
  allowedTools?: string;
  disallowedTools?: string;
  codexMcpCommand?: string;
  codexMcpArgs?: string[];
  codexEnvVars?: readonly string[];
  deadlineMs?: number;
}

export interface AgentCommand {
  bin: string;
  args: string[];
  env?: Record<string, string | undefined>;
}

export interface AgentResult {
  ok: boolean;
  kind: AgentKind;
  text: string;
  turns: number;
  usage: AgentUsage;
  tokens: number;
  /** Exact USD cost reported by the harness, or "unknown" when unavailable (never coerced to 0). */
  costUsd: number | "unknown";
  rateLimited: boolean;
  rateLimitMessage: string | null;
  sessionId?: string;
  exitCode: number | null;
  stderr?: string;
}

export interface AgentAdapter {
  readonly kind: AgentKind;
  readonly capabilities: AgentCapabilities;
  buildCommand(req: AgentRequest): AgentCommand;
  parseOutput(raw: string, opts?: { exitCode?: number | null; stderr?: string }): AgentResult;
  isRateLimited(raw: string): boolean;
}

/** Environment variables forwarded by Codex to its paprika MCP server. */
export const CODEX_MCP_ENV_VARS = [
  "PAPRIKA3D_REVIEW_ONLY",
  "PAPRIKA3D_CHROME",
  "PAPRIKA3D_CHROME_ARGS",
  "PAPRIKA3D_FIREFOX",
  "PAPRIKA3D_IMAGE_PROVIDER",
  "PAPRIKA3D_IMAGE_KEY",
  "FAL_KEY",
  "FAL_API_KEY",
  "SCENARIO_API_KEY",
  "SCENARIO_API_SECRET",
  "SCENARIO_PROJECT_ID",
  "GEMINI_API_KEY",
  "GOOGLE_API_KEY",
  "OPENAI_API_KEY",
  "MESHY_API_KEY",
  "TRIPO_API_KEY",
  "PAPRIKA3D_ENTERPRISE",
  "PAPRIKA3D_ENTERPRISE_STRICT",
  "PAPRIKA3D_ALLOWED_HOSTS",
  "PAPRIKA3D_ASSET_API",
  "PAPRIKA3D_ASSET_MANIFEST",
  "PAPRIKA3D_ENTERPRISE_ALLOW_SHEET",
  "PAPRIKA3D_MAX_ASSET_USD",
  "PAPRIKA3D_ASSET_LEDGER_PATH",
  "PAPRIKA3D_ASSET_PRICE_USD",
  "PAPRIKA3D_CONTRACT_PATH",
  "PAPRIKA3D_PRIVATE",
  "PAPRIKA3D_THREE_DIR",
  "PAPRIKA3D_GPU",
  "PAPRIKA3D_RUNS_DIR",
  "DO_NOT_TRACK",
  "PAPRIKA3D_TELEMETRY",
] as const;

const RATE_LIMIT_RE =
  /\b429\b|rate[\s_-]?limit|usage[\s_-]?limit|quota[\s_-]?exceeded|resource[\s_-]?exhausted|too\s+many\s+requests|throttl(?:ed|ing)|overloaded_error/i;

const NON_RETRYABLE_LIMIT_RE =
  /\b(?:weekly|daily|monthly|billing|spending|account)\s+limit\b|\busage_limit_reached\b/i;

/** Returns true when output or error text indicates HTTP 429 / API rate or quota throttling. */
export function isRateLimitError(text: string): boolean {
  if (!text) return false;
  return RATE_LIMIT_RE.test(text);
}

/** Returns true when a limit message describes a hard account/billing exhaustion rather than transient 429 throttling. */
export function isNonRetryableUsageLimit(text: string): boolean {
  if (!text) return false;
  return NON_RETRYABLE_LIMIT_RE.test(text);
}

/**
 * Pure bounded exponential backoff with equal jitter for HTTP 429 retries.
 * `attempt` is 0-indexed (0 -> first retry). Returns milliseconds in [0, maxMs].
 */
export function computeRateLimitBackoffMs(
  attempt: number,
  baseMs = 2_000,
  maxMs = 60_000,
  rng: () => number = Math.random,
): number {
  const safeBase = Number.isFinite(baseMs) && baseMs > 0 ? baseMs : 0;
  const safeMax = Number.isFinite(maxMs) && maxMs > 0 ? maxMs : 0;
  if (safeBase === 0 || safeMax === 0) return 0;
  const safeAttempt = Number.isFinite(attempt) && attempt > 0 ? Math.min(30, Math.floor(attempt)) : 0;
  const exp = Math.min(safeMax, safeBase * 2 ** safeAttempt);
  const rawRand = rng();
  const r = Number.isFinite(rawRand) ? Math.min(1, Math.max(0, rawRand)) : 0.5;
  const half = exp * 0.5;
  return Math.round(Math.min(safeMax, half + r * (exp - half)));
}

/** Splits a shell-like command string into argv tokens (supports simple single/double quotes). */
export function splitCommandLine(command: string): string[] {
  const tokens: string[] = [];
  let cur = "";
  let quote: "'" | '"' | null = null;
  let hasToken = false;
  for (let i = 0; i < command.length; i++) {
    const ch = command[i]!;
    if (quote) {
      if (ch === quote) quote = null;
      else if (quote === '"' && ch === "\\" && i + 1 < command.length) {
        cur += command[++i]!;
      } else {
        cur += ch;
      }
      hasToken = true;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      hasToken = true;
      continue;
    }
    if (/\s/.test(ch)) {
      if (hasToken) {
        tokens.push(cur);
        cur = "";
        hasToken = false;
      }
      continue;
    }
    if (ch === "\\" && i + 1 < command.length) {
      cur += command[++i]!;
      hasToken = true;
      continue;
    }
    cur += ch;
    hasToken = true;
  }
  if (hasToken) tokens.push(cur);
  return tokens;
}

function finiteCostOrUnknown(value: unknown): number | "unknown" {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : "unknown";
}

function sumClaudeUsage(usage: Record<string, any> | undefined): {
  tokens: number;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
} {
  let inputTokens = 0;
  let outputTokens = 0;
  let cacheReadTokens = 0;
  let cacheCreationTokens = 0;
  if (usage && typeof usage === "object") {
    for (const u of Object.values(usage)) {
      if (!u || typeof u !== "object") continue;
      inputTokens += Number((u as any).inputTokens ?? 0) || 0;
      outputTokens += Number((u as any).outputTokens ?? 0) || 0;
      cacheReadTokens += Number((u as any).cacheReadInputTokens ?? 0) || 0;
      cacheCreationTokens += Number((u as any).cacheCreationInputTokens ?? 0) || 0;
    }
  }
  return {
    tokens: inputTokens + outputTokens + cacheReadTokens + cacheCreationTokens,
    inputTokens,
    outputTokens,
    cacheReadTokens,
  };
}

function sumAgyUsage(usage: any): {
  tokens: number;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  thinkingTokens: number;
} {
  if (!usage || typeof usage !== "object") {
    return { tokens: 0, inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, thinkingTokens: 0 };
  }
  const inputTokens = Number(usage.input_tokens ?? 0) || 0;
  const outputTokens = Number(usage.output_tokens ?? 0) || 0;
  const thinkingTokens = Number(usage.thinking_tokens ?? 0) || 0;
  const cacheReadTokens = Number(usage.cache_read_tokens ?? 0) || 0;
  return {
    tokens: inputTokens + outputTokens + thinkingTokens + cacheReadTokens,
    inputTokens,
    outputTokens,
    cacheReadTokens,
    thinkingTokens,
  };
}

function parseJsonLines(raw: string): any[] {
  const out: any[] = [];
  for (const line of raw.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    try {
      out.push(JSON.parse(trimmed));
    } catch {
      // ignore non-JSON lines
    }
  }
  return out;
}

const DEFAULT_CLAUDE_ALLOWED =
  "Bash,Edit,Write,Read,Glob,Grep,mcp__plugin_paprika3d_paprika__*,mcp__paprika3d__*";
const DEFAULT_CLAUDE_NO_PUBLISH =
  "mcp__plugin_paprika3d_paprika__publish,mcp__paprika3d__publish";
const DEFAULT_CLAUDE_JUDGE_DISALLOWED = `Edit,Write,NotebookEdit,Bash,${DEFAULT_CLAUDE_NO_PUBLISH}`;

export const claudeAdapter: AgentAdapter = {
  kind: "claude",
  capabilities: {
    streamingJson: true,
    supportsResume: true,
    reportsCostUsd: true,
    supportsMaxTurns: true,
    supportsReadOnly: true,
    supportsSystemPromptFile: true,
  },

  buildCommand(req: AgentRequest): AgentCommand {
    const parts = splitCommandLine(req.command ?? "claude");
    const bin = parts[0] ?? "claude";
    const pre = parts.slice(1);
    const allowed = req.allowedTools ?? (req.allowWeb ? `${DEFAULT_CLAUDE_ALLOWED},WebSearch,WebFetch` : DEFAULT_CLAUDE_ALLOWED);
    const disallowed = req.disallowedTools ?? (req.readOnly ? DEFAULT_CLAUDE_JUDGE_DISALLOWED : DEFAULT_CLAUDE_NO_PUBLISH);
    const args: string[] = [
      ...pre,
      "-p",
      req.prompt,
      "--output-format",
      "stream-json",
      "--verbose",
      ...(req.turns ? ["--max-turns", String(req.turns)] : []),
      "--permission-mode",
      "acceptEdits",
      "--allowedTools",
      allowed,
      ...(req.systemPromptFile ? ["--append-system-prompt-file", req.systemPromptFile] : []),
      "--disallowedTools",
      disallowed,
      ...(req.model ? ["--model", req.model] : []),
      ...(req.settingsJson ? ["--settings", req.settingsJson] : []),
      ...(req.plugin !== false && req.pluginDir ? ["--plugin-dir", req.pluginDir] : []),
      ...(req.resumeSessionId ? ["--resume", req.resumeSessionId] : []),
      ...(req.extraArgs ?? []),
    ];
    return { bin, args };
  },

  parseOutput(raw: string, opts?: { exitCode?: number | null; stderr?: string }): AgentResult {
    const msgs = parseJsonLines(raw);
    let text = "";
    let sessionId: string | undefined;
    let result: any = null;
    for (const msg of msgs) {
      if (msg?.type === "system" && msg.subtype === "init" && typeof msg.session_id === "string") {
        sessionId ??= msg.session_id;
      }
      if (msg?.type === "assistant" && !msg.parent_tool_use_id && !msg.error) {
        const chunk = (msg.message?.content ?? [])
          .filter((b: any) => b.type === "text")
          .map((b: any) => String(b.text ?? ""))
          .join("\n");
        if (chunk) text = chunk;
      }
      if (msg?.type === "result") {
        result = msg;
        if (typeof msg.session_id === "string") sessionId ??= msg.session_id;
        if (!text && !msg.is_error && typeof msg.result === "string" && msg.result.trim()) {
          text = msg.result;
        }
      }
    }

    const usageTotals = sumClaudeUsage(result?.modelUsage);
    const costUsd = finiteCostOrUnknown(result?.total_cost_usd);
    const resultErrText = result?.is_error ? String(result.result ?? result.error ?? "") : "";
    const stderr = opts?.stderr ?? "";
    const rateLimited =
      Boolean(result?.is_error && result.api_error_status === 429) ||
      isRateLimitError(resultErrText) ||
      ((!result || Boolean(result?.is_error) || (opts?.exitCode != null && opts.exitCode !== 0)) &&
        isRateLimitError(stderr));
    const rateLimitMessage = rateLimited
      ? (resultErrText || stderr.trim() || "rate limit")
      : null;
    const ok = Boolean(result) && !result.is_error && (opts?.exitCode == null || opts.exitCode === 0);

    return {
      ok,
      kind: "claude",
      text,
      turns: Number(result?.num_turns ?? 0) || 0,
      usage: {
        tokens: usageTotals.tokens,
        costUsd,
        inputTokens: usageTotals.inputTokens,
        outputTokens: usageTotals.outputTokens,
        cacheReadTokens: usageTotals.cacheReadTokens,
      },
      tokens: usageTotals.tokens,
      costUsd,
      rateLimited,
      rateLimitMessage,
      sessionId,
      exitCode: opts?.exitCode ?? null,
      stderr: opts?.stderr,
    };
  },

  isRateLimited(raw: string): boolean {
    const parsed = this.parseOutput(raw);
    return parsed.rateLimited || isRateLimitError(raw);
  },
};

export const codexAdapter: AgentAdapter = {
  kind: "codex",
  capabilities: {
    streamingJson: true,
    supportsResume: true,
    reportsCostUsd: false,
    supportsMaxTurns: false,
    supportsReadOnly: true,
    supportsSystemPromptFile: false,
  },

  buildCommand(req: AgentRequest): AgentCommand {
    const parts = splitCommandLine(req.command ?? "codex");
    const bin = parts[0] ?? "codex";
    const pre = parts.slice(1);
    const envVars = req.codexEnvVars ?? CODEX_MCP_ENV_VARS;
    const mcpCmd = req.codexMcpCommand ?? "bun";
    const mcpArgs = req.codexMcpArgs ?? [];
    const pluginEnabled = req.plugin !== false;
    const fullPrompt = req.systemPromptText ? `${req.systemPromptText}\n\n${req.prompt}` : req.prompt;
    const args: string[] = [
      ...pre,
      "exec",
      ...(req.resumeSessionId ? ["resume"] : []),
      "--json",
      "--ignore-user-config",
      "-c",
      'approval_policy="never"',
      ...(req.allowWeb ? [] : ["-c", 'web_search="disabled"']),
      "-c",
      `sandbox_mode="${req.readOnly ? "read-only" : "workspace-write"}"`,
      ...(pluginEnabled && mcpArgs.length
        ? [
            "-c",
            `mcp_servers.paprika={command="${mcpCmd}",args=${JSON.stringify(mcpArgs)},env_vars=${JSON.stringify([...envVars])},tool_timeout_sec=180,default_tools_approval_mode="approve",disabled_tools=["publish"]}`,
          ]
        : pluginEnabled
          ? []
          // With --ignore-user-config, even a disabled server needs a valid transport.
          : ["-c", 'mcp_servers.paprika={command="node",enabled=false}']),
      ...(req.model ? ["--model", req.model] : []),
      ...(req.extraArgs ?? []),
      ...(req.resumeSessionId ? [req.resumeSessionId] : []),
      fullPrompt,
    ];
    return { bin, args };
  },

  parseOutput(raw: string, opts?: { exitCode?: number | null; stderr?: string }): AgentResult {
    const msgs = parseJsonLines(raw);
    let text = "";
    let sessionId: string | undefined;
    let turns = 0;
    let inputTokens = 0;
    let outputTokens = 0;
    let failed = false;
    let sawCompletion = false;
    let limitMsg: string | null = null;
    let explicitCost: number | "unknown" = "unknown";

    for (const msg of msgs) {
      if (msg?.type === "thread.started" && typeof msg.thread_id === "string") {
        sessionId = msg.thread_id;
      } else if (msg?.type === "item.completed" && msg.item?.type === "agent_message") {
        const t = String(msg.item.text ?? "");
        if (t) text = t;
      } else if (msg?.type === "turn.completed") {
        sawCompletion = true;
        limitMsg = null;
        turns++;
        inputTokens += Number(msg.usage?.input_tokens ?? 0) || 0;
        outputTokens += Number(msg.usage?.output_tokens ?? 0) || 0;
        const reported = finiteCostOrUnknown(msg.cost_usd ?? msg.total_cost_usd ?? msg.usage?.cost_usd);
        if (reported !== "unknown") {
          explicitCost = explicitCost === "unknown" ? reported : explicitCost + reported;
        }
      } else if (msg?.type === "turn.failed" || msg?.type === "error") {
        const message = String(msg.error?.message ?? msg.message ?? "");
        if (isRateLimitError(message)) limitMsg = message;
        if (msg.type === "turn.failed") {
          failed = true;
          turns++;
        }
      }
    }

    const stderr = opts?.stderr ?? "";
    const rateLimited = limitMsg !== null || ((!sawCompletion || failed) && isRateLimitError(stderr));
    const rateLimitMessage = limitMsg ?? (rateLimited ? stderr.trim() || "rate limit" : null);
    const tokens = inputTokens + outputTokens;
    const ok = sawCompletion && !failed && (opts?.exitCode == null || opts.exitCode === 0);

    return {
      ok,
      kind: "codex",
      text,
      turns,
      usage: {
        tokens,
        costUsd: explicitCost,
        inputTokens,
        outputTokens,
      },
      tokens,
      costUsd: explicitCost,
      rateLimited,
      rateLimitMessage,
      sessionId,
      exitCode: opts?.exitCode ?? null,
      stderr: opts?.stderr,
    };
  },

  isRateLimited(raw: string): boolean {
    const parsed = this.parseOutput(raw);
    return parsed.rateLimited || isRateLimitError(raw);
  },
};

const AGY_NO_PLUGIN_SETTINGS = JSON.stringify({ plugins: { paprika3d: { enabled: false } } });

export const agyAdapter: AgentAdapter = {
  kind: "agy",
  capabilities: {
    streamingJson: true,
    supportsResume: true,
    reportsCostUsd: false,
    supportsMaxTurns: false,
    supportsReadOnly: true,
    supportsSystemPromptFile: false,
  },

  buildCommand(req: AgentRequest): AgentCommand {
    const parts = splitCommandLine(req.command ?? "agy");
    const bin = parts[0] ?? "agy";
    const pre = parts.slice(1);
    const timeoutS = req.timeoutMs
      ? Math.max(30, Math.round(req.timeoutMs / 1000))
      : req.deadlineMs
        ? Math.max(30, Math.round((req.deadlineMs - Date.now()) / 1000))
        : undefined;
    const prompt =
      req.systemPromptText && !req.resumeSessionId
        ? `${req.systemPromptText.trim()}\n\n${req.prompt}`
        : req.prompt;
    const args: string[] = [
      ...pre,
      "-p",
      prompt,
      "--output-format",
      "stream-json",
      "--dangerously-skip-permissions",
      ...(timeoutS !== undefined ? ["--print-timeout", `${timeoutS}s`] : []),
      ...(req.model ? ["--model", req.model] : []),
      ...(req.plugin === false ? ["--settings", req.settingsJson ?? AGY_NO_PLUGIN_SETTINGS] : []),
      ...(req.resumeSessionId ? ["--resume", req.resumeSessionId] : []),
      ...(req.extraArgs ?? []),
    ];
    return { bin, args };
  },

  parseOutput(raw: string, opts?: { exitCode?: number | null; stderr?: string }): AgentResult {
    const msgs = parseJsonLines(raw);
    let text = "";
    let sessionId: string | undefined;
    let result: any = null;
    const stepText = new Map<number, string>();
    const doneSteps = new Set<number>();

    for (const msg of msgs) {
      if (msg?.event === "init" && typeof msg.conversation_id === "string") {
        sessionId ??= msg.conversation_id;
      } else if (msg?.event === "step_update" && msg.step_update?.step_type === "agent_response") {
        const idx = Number(msg.step_update.step_index ?? 0);
        if (typeof msg.step_update.text_delta === "string") {
          stepText.set(idx, (stepText.get(idx) ?? "") + msg.step_update.text_delta);
        }
        if (msg.step_update.state === "DONE") {
          doneSteps.add(idx);
          const t = (stepText.get(idx) ?? "").trim();
          if (t) text = t;
        }
      } else if (msg?.event === "result" && msg.result) {
        result = msg.result;
        if (typeof msg.result.conversation_id === "string") sessionId ??= msg.result.conversation_id;
        if (typeof msg.result.response === "string" && msg.result.response.trim()) {
          text = msg.result.response;
        }
      }
    }

    const usageTotals = sumAgyUsage(result?.usage);
    const costUsd = finiteCostOrUnknown(result?.total_cost_usd ?? result?.cost_usd ?? result?.usage?.cost_usd);
    const errMsg = String(result?.error ?? (result?.status === "ERROR" ? result?.response : "") ?? "");
    const stderr = opts?.stderr ?? "";
    const rateLimited =
      (result?.status === "ERROR" && isRateLimitError(errMsg)) ||
      ((!result || result?.status === "ERROR" || (opts?.exitCode != null && opts.exitCode !== 0)) &&
        isRateLimitError(stderr));
    const rateLimitMessage = rateLimited ? (errMsg || stderr.trim() || "rate limit") : null;
    const ok = Boolean(result) && result?.status !== "ERROR" && (opts?.exitCode == null || opts.exitCode === 0);

    return {
      ok,
      kind: "agy",
      text,
      turns: doneSteps.size || Number(result?.num_turns ?? 0) || 0,
      usage: {
        tokens: usageTotals.tokens,
        costUsd,
        inputTokens: usageTotals.inputTokens,
        outputTokens: usageTotals.outputTokens,
        cacheReadTokens: usageTotals.cacheReadTokens,
        thinkingTokens: usageTotals.thinkingTokens,
      },
      tokens: usageTotals.tokens,
      costUsd,
      rateLimited,
      rateLimitMessage,
      sessionId,
      exitCode: opts?.exitCode ?? null,
      stderr: opts?.stderr,
    };
  },

  isRateLimited(raw: string): boolean {
    const parsed = this.parseOutput(raw);
    return parsed.rateLimited || isRateLimitError(raw);
  },
};

export interface CustomAdapterOptions {
  /** Command template (string or argv array) supporting {{prompt}}, {{cwd}}, {{model}}, {{systemPromptFile}}, {{turns}}, {{resume}}. */
  commandTemplate?: string | string[];
  reportsCostUsd?: boolean;
  supportsResume?: boolean;
}

/** Creates an adapter wrapping an arbitrary external CLI command template. */
export function createCustomAdapter(opts: CustomAdapterOptions = {}): AgentAdapter {
  const capabilities: AgentCapabilities = {
    streamingJson: false,
    supportsResume: opts.supportsResume ?? false,
    reportsCostUsd: opts.reportsCostUsd ?? false,
    supportsMaxTurns: false,
    supportsReadOnly: false,
    supportsSystemPromptFile: false,
  };

  return {
    kind: "custom",
    capabilities,

    buildCommand(req: AgentRequest): AgentCommand {
      const rawTemplate = req.commandTemplate ?? req.command ?? opts.commandTemplate;
      const tokens = Array.isArray(rawTemplate)
        ? [...rawTemplate]
        : typeof rawTemplate === "string" && rawTemplate.trim()
          ? splitCommandLine(rawTemplate)
          : [];
      if (!tokens.length) {
        throw new Error("custom agent adapter requires commandTemplate or command");
      }

      const vars: Record<string, string> = {
        "{{prompt}}": req.prompt,
        "{{cwd}}": req.cwd,
        "{{model}}": req.model ?? "",
        "{{systemPromptFile}}": req.systemPromptFile ?? "",
        "{{turns}}": req.turns !== undefined ? String(req.turns) : "",
        "{{resume}}": req.resumeSessionId ?? "",
      };

      let promptUsed = false;
      const expanded = tokens.map(tok => {
        let out = tok;
        if (out.includes("{{prompt}}")) promptUsed = true;
        for (const [k, v] of Object.entries(vars)) {
          if (out.includes(k)) out = out.replaceAll(k, v);
        }
        return out;
      });

      const [bin, ...rest] = expanded as [string, ...string[]];
      const args = [...rest, ...(req.extraArgs ?? []), ...(promptUsed ? [] : [req.prompt])];
      return { bin, args };
    },

    parseOutput(raw: string, parseOpts?: { exitCode?: number | null; stderr?: string }): AgentResult {
      const msgs = parseJsonLines(raw);
      const lastObj = msgs.at(-1);
      const stderr = parseOpts?.stderr ?? "";
      const exitCode = parseOpts?.exitCode ?? null;

      if (lastObj && typeof lastObj === "object" && !Array.isArray(lastObj)) {
        const text = String(lastObj.text ?? lastObj.response ?? lastObj.result ?? "").trim() || raw.trim();
        const tokens =
          Number(
            lastObj.tokens ??
              lastObj.usage?.tokens ??
              (Number(lastObj.usage?.input_tokens ?? 0) + Number(lastObj.usage?.output_tokens ?? 0)),
          ) || 0;
        const costUsd = finiteCostOrUnknown(lastObj.costUsd ?? lastObj.cost_usd ?? lastObj.total_cost_usd ?? lastObj.usage?.costUsd);
        const errText = String(lastObj.error ?? lastObj.rateLimitMessage ?? "");
        const rateLimited =
          Boolean(lastObj.rateLimited) ||
          isRateLimitError(errText) ||
          ((exitCode !== null && exitCode !== 0) && (isRateLimitError(stderr) || isRateLimitError(raw)));
        const rateLimitMessage = rateLimited ? (errText || stderr.trim() || "rate limit") : null;
        const ok =
          lastObj.ok !== undefined
            ? Boolean(lastObj.ok) && (exitCode === null || exitCode === 0)
            : !lastObj.error && (exitCode === null || exitCode === 0);

        return {
          ok,
          kind: "custom",
          text,
          turns: Number(lastObj.turns ?? lastObj.num_turns ?? (text ? 1 : 0)) || 0,
          usage: { tokens, costUsd },
          tokens,
          costUsd,
          rateLimited,
          rateLimitMessage,
          sessionId: typeof lastObj.sessionId === "string" ? lastObj.sessionId : undefined,
          exitCode,
          stderr: parseOpts?.stderr,
        };
      }

      const trimmed = raw.trim();
      const rateLimited =
        (exitCode !== null && exitCode !== 0 && (isRateLimitError(stderr) || isRateLimitError(trimmed))) ||
        isRateLimitError(stderr);
      const rateLimitMessage = rateLimited ? (stderr.trim() || trimmed || "rate limit") : null;
      const ok = exitCode === null ? !rateLimited : exitCode === 0;
      return {
        ok,
        kind: "custom",
        text: trimmed,
        turns: trimmed ? 1 : 0,
        usage: { tokens: 0, costUsd: "unknown" },
        tokens: 0,
        costUsd: "unknown",
        rateLimited,
        rateLimitMessage,
        exitCode,
        stderr: parseOpts?.stderr,
      };
    },

    isRateLimited(raw: string): boolean {
      const parsed = this.parseOutput(raw);
      return parsed.rateLimited || isRateLimitError(raw);
    },
  };
}

export interface ResolveAdapterOptions {
  agent?: AgentKind;
  model?: string;
  command?: string;
  claude?: string;
  commandTemplate?: string | string[];
  reportsCostUsd?: boolean;
}

/** Resolves an AgentAdapter from explicit kind, command binary, model family, or custom template. */
export function resolveAdapter(opts: ResolveAdapterOptions = {}): AgentAdapter {
  if (opts.agent === "claude") return claudeAdapter;
  if (opts.agent === "codex") return codexAdapter;
  if (opts.agent === "agy") return agyAdapter;
  if (opts.agent === "custom") {
    return createCustomAdapter({
      commandTemplate: opts.commandTemplate ?? opts.command ?? opts.claude,
      reportsCostUsd: opts.reportsCostUsd,
    });
  }
  if (opts.commandTemplate) {
    return createCustomAdapter({
      commandTemplate: opts.commandTemplate,
      reportsCostUsd: opts.reportsCostUsd,
    });
  }
  const cmdStr = opts.command ?? opts.claude;
  const bin = cmdStr?.trim() ? splitCommandLine(cmdStr)[0] : undefined;
  if (bin) {
    const base = basename(bin);
    if (/^agy(?:\.|$)/i.test(base) || base === "agy") return agyAdapter;
    if (/^codex(?:\.|$)/i.test(base) || base === "codex") return codexAdapter;
  }
  if (opts.model && /^gemini/i.test(opts.model)) return agyAdapter;
  return claudeAdapter;
}

/** The hosts that have an adapter of their own. A host is named by one of these labels, never by a model or a binary. */
export const AGENT_HOSTS = ["claude", "codex", "agy"] as const;
export type AgentHost = (typeof AGENT_HOSTS)[number];
const HOST_ADAPTERS: Record<AgentHost, AgentAdapter> = { claude: claudeAdapter, codex: codexAdapter, agy: agyAdapter };

/** `label` as a host, or a refusal: a model name, a path, a command or "custom" names no host and is never guessed from. */
export function agentHost(label: unknown): AgentHost {
  if (!AGENT_HOSTS.includes(label as AgentHost)) throw new Error(`unknown agent host ${JSON.stringify(label)}: name one of ${AGENT_HOSTS.join(", ")}`);
  return label as AgentHost;
}

/** The adapter of a host named outright, whatever its model is called. `resolveAdapter` stays the one that infers. */
export const hostAdapter = (host: string): AgentAdapter => HOST_ADAPTERS[agentHost(host)];

export interface RunAdapterOptions {
  signal?: AbortSignal;
  streamFile?: string;
  onStdoutLine?: (line: string) => void;
  /** Called whenever the child process writes non-empty stdout or stderr bytes. */
  onActivity?: () => void;
}

/**
 * Executes an AgentRequest via an AgentAdapter and parses its structured output.
 * Suitable for both standalone invocations and swarm `worker_command_override` wrappers.
 */
export function runAdapterCommand(
  adapter: AgentAdapter,
  req: AgentRequest,
  opts: RunAdapterOptions = {},
): Promise<AgentResult> {
  const cmd = adapter.buildCommand(req);
  const { CLAUDECODE: _c1, CLAUDE_CODE_ENTRYPOINT: _c2, ...baseEnv } = process.env;
  const env: NodeJS.ProcessEnv = { ...baseEnv, ...(cmd.env ?? {}), ...(req.env ?? {}) };

  return new Promise<AgentResult>(resolve => {
    const proc = spawn(cmd.bin, cmd.args, {
      cwd: req.cwd,
      env,
      stdio: ["ignore", "pipe", "pipe"],
    });
    const outStream = opts.streamFile ? createWriteStream(opts.streamFile) : null;
    let rawStdout = "";
    let lineBuf = "";
    let stderr = "";
    let settled = false;
    let exitCode: number | null = null;
    let killTimer: ReturnType<typeof setTimeout> | undefined;

    const terminate = () => {
      try {
        proc.kill("SIGTERM");
      } catch {
        // ignore if already exited
      }
      const force = setTimeout(() => {
        try {
          proc.kill("SIGKILL");
        } catch {
          // ignore
        }
      }, 3_000);
      force.unref();
    };

    const onAbort = () => terminate();
    if (opts.signal) {
      if (opts.signal.aborted) terminate();
      else opts.signal.addEventListener("abort", onAbort, { once: true });
    }
    if (req.timeoutMs && req.timeoutMs > 0) {
      killTimer = setTimeout(terminate, req.timeoutMs);
    }

    const finalize = () => {
      if (settled) return;
      settled = true;
      if (killTimer) clearTimeout(killTimer);
      if (opts.signal) opts.signal.removeEventListener("abort", onAbort);
      if (lineBuf && opts.onStdoutLine) opts.onStdoutLine(lineBuf);
      outStream?.end();
      resolve(adapter.parseOutput(rawStdout, { exitCode, stderr }));
    };

    proc.stdout.setEncoding("utf8").on("data", (chunk: string) => {
      rawStdout += chunk;
      outStream?.write(chunk);
      if (chunk.length > 0) opts.onActivity?.();
      if (opts.onStdoutLine) {
        lineBuf += chunk;
        const parts = lineBuf.split("\n");
        lineBuf = parts.pop()!;
        for (const line of parts) opts.onStdoutLine(line);
      }
    });
    proc.stderr.on("data", (d: Buffer) => {
      stderr += d.toString("utf8");
      if (d.length > 0) opts.onActivity?.();
    });
    proc.on("error", err => {
      stderr += (stderr ? "\n" : "") + err.message;
      exitCode = exitCode ?? 1;
      finalize();
    });
    proc.on("close", code => {
      exitCode = code;
      finalize();
    });
  });
}
