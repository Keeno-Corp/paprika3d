// Live statusline state and renderer shared across MCP providers (Claude Code, Codex, Antigravity and other clients).
// The MCP server writes a small pulse file under $PAPRIKA3D_HOME/pulse/ on every tool start, progress update and
// completion, so any statusline or status consumer sees live `p3d` activity without per-client PreToolUse/PostToolUse
// hooks. Uses node: APIs only (bundled for Node >=20.11).
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { homedir, hostname, userInfo } from "node:os";
import { join, resolve, sep } from "node:path";
import { harnessHome } from "./state.ts";

export interface PulseRecord {
  pid: number;
  state: "running" | "done" | "error";
  tool: string;
  detail?: string;
  cwd?: string;
  client?: string;
  startedAt: number;
  updatedAt: number;
}

export interface ActivePulse {
  record: PulseRecord;
  ageMs: number;
  /** 0 (vivid) .. 100 (grey); negative means hidden. */
  fade: number;
  sparkle: boolean;
}

export type CodexTreeNode = string | { type: "text"; props?: { color?: string; preserveWhitespace?: boolean }; children: CodexTreeNode[] };

const RUNNING_MAX_MS = 120_000;
const DONE_MAX_MS = 6_000;
const STALE_FILE_MS = 5 * 60_000;
const RAINBOW: readonly [number, number, number][] = [
  [255, 94, 98], [255, 128, 64], [255, 170, 50], [240, 210, 60],
  [160, 220, 80], [60, 210, 140], [40, 200, 200], [60, 170, 255],
  [100, 130, 255], [150, 100, 255], [210, 90, 230], [255, 90, 170],
];
const FRAMES = ["◐", "◓", "◑", "◒"] as const;
const SPARKLE_RGB: readonly [number, number, number] = [255, 210, 80];
const GREY = 140;
const RESET = "\x1b[0m";

export const pulseDir = (home = harnessHome()) => join(home, "pulse");

function pidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try { process.kill(pid, 0); return true; }
  catch (e) { return (e as NodeJS.ErrnoException).code === "EPERM"; }
}

function normPath(p: string): string {
  const abs = resolve(p);
  try { return realpathSync(abs); } catch { return abs; }
}

function pathsMatch(a: string, b: string): boolean {
  const na = normPath(a), nb = normPath(b);
  return na === nb || na.startsWith(nb + sep) || nb.startsWith(na + sep);
}

let lastPruneAt = 0;
function pruneStale(dir: string, now: number) {
  if (now - lastPruneAt < 30_000) return;
  lastPruneAt = now;
  try {
    for (const f of readdirSync(dir)) {
      if (!f.startsWith("server-") || !f.endsWith(".json")) continue;
      const full = join(dir, f);
      const st = statSync(full);
      if (now - st.mtimeMs < STALE_FILE_MS) continue;
      const pid = Number(/^server-(\d+)\.json$/.exec(f)?.[1] ?? 0);
      if (!pidAlive(pid)) rmSync(full, { force: true });
    }
  } catch {}
}

/** Writes the server's current tool pulse atomically. Best-effort: never throws into an MCP tool call. */
export function writePulse(record: PulseRecord, home = harnessHome()): void {
  try {
    const dir = pulseDir(home);
    mkdirSync(dir, { recursive: true, mode: 0o700 });
    const file = join(dir, `server-${record.pid}.json`);
    const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
    writeFileSync(tmp, JSON.stringify(record) + "\n", { mode: 0o600 });
    renameSync(tmp, file);
    pruneStale(dir, record.updatedAt);
  } catch {}
}

/** Removes this server process's pulse file on clean shutdown. */
export function clearPulse(pid = process.pid, home = harnessHome()): void {
  try { rmSync(join(pulseDir(home), `server-${pid}.json`), { force: true }); } catch {}
}

export function computeFade(state: PulseRecord["state"], ageMs: number): { fade: number; sparkle: boolean } {
  if (ageMs < 0) return { fade: 0, sparkle: false };
  if (state === "running") {
    return ageMs < RUNNING_MAX_MS ? { fade: 0, sparkle: false } : { fade: -1, sparkle: false };
  }
  if (ageMs >= DONE_MAX_MS) return { fade: -1, sparkle: false };
  const ageSec = Math.floor(ageMs / 1000);
  const fade = ageSec < 3 ? 0 : Math.min(100, (ageSec - 2) * 22);
  return { fade, sparkle: ageMs < 1000 };
}

function readLegacyClaudePulse(sessionId: string, claudePulseDir: string, now: number): ActivePulse | null {
  if (!sessionId) return null;
  const safe = sessionId.replace(/[^\w.-]/g, "_");
  const file = join(claudePulseDir, safe);
  if (!existsSync(file)) return null;
  try {
    const st = statSync(file);
    const raw = readFileSync(file, "utf8").trim();
    const state: PulseRecord["state"] = raw === "PreToolUse" ? "running" : "done";
    const ageMs = Math.max(0, now - st.mtimeMs);
    const { fade, sparkle } = computeFade(state, ageMs);
    if (fade < 0) return null;
    return {
      record: { pid: 0, state, tool: "paprika3d", startedAt: st.mtimeMs, updatedAt: st.mtimeMs },
      ageMs,
      fade,
      sparkle,
    };
  } catch {
    return null;
  }
}

export interface ReadPulseOptions {
  cwd?: string;
  sessionId?: string;
  now?: number;
  home?: string;
  claudePulseDir?: string;
  checkAlive?: (pid: number) => boolean;
}

/** Finds the most relevant active or recently completed paprika3d pulse for this workspace/session. */
export function readActivePulse(opts: ReadPulseOptions = {}): ActivePulse | null {
  const now = opts.now ?? Date.now();
  const dir = pulseDir(opts.home);
  const alive = opts.checkAlive ?? pidAlive;
  const candidates: ActivePulse[] = [];

  if (existsSync(dir)) {
    let entries: string[] = [];
    try { entries = readdirSync(dir); } catch {}
    for (const f of entries) {
      if (!f.startsWith("server-") || !f.endsWith(".json")) continue;
      try {
        const parsed = JSON.parse(readFileSync(join(dir, f), "utf8")) as Partial<PulseRecord>;
        if (!parsed || typeof parsed.pid !== "number" || typeof parsed.updatedAt !== "number" || typeof parsed.state !== "string") continue;
        if (parsed.state !== "running" && parsed.state !== "done" && parsed.state !== "error") continue;
        if (parsed.state === "running" && !alive(parsed.pid)) continue;
        if (opts.cwd && parsed.cwd && !pathsMatch(opts.cwd, parsed.cwd)) continue;
        const ageMs = Math.max(0, now - parsed.updatedAt);
        const { fade, sparkle } = computeFade(parsed.state, ageMs);
        if (fade < 0) continue;
        candidates.push({
          record: {
            pid: parsed.pid,
            state: parsed.state,
            tool: typeof parsed.tool === "string" ? parsed.tool : "paprika3d",
            detail: typeof parsed.detail === "string" ? parsed.detail : undefined,
            cwd: typeof parsed.cwd === "string" ? parsed.cwd : undefined,
            client: typeof parsed.client === "string" ? parsed.client : undefined,
            startedAt: typeof parsed.startedAt === "number" ? parsed.startedAt : parsed.updatedAt,
            updatedAt: parsed.updatedAt,
          },
          ageMs,
          fade,
          sparkle,
        });
      } catch {}
    }
  }

  if (opts.sessionId) {
    const legacy = readLegacyClaudePulse(opts.sessionId, opts.claudePulseDir ?? join(homedir(), ".claude", "paprika3d-pulse"), now);
    if (legacy) candidates.push(legacy);
  }

  if (!candidates.length) return null;
  candidates.sort((a, b) => {
    const ar = a.record.state === "running" ? 1 : 0;
    const br = b.record.state === "running" ? 1 : 0;
    if (ar !== br) return br - ar;
    return b.record.updatedAt - a.record.updatedAt;
  });
  return candidates[0]!;
}

function nextFrame(key: string, home = harnessHome()): number {
  try {
    const dir = pulseDir(home);
    mkdirSync(dir, { recursive: true, mode: 0o700 });
    const hash = createHash("sha1").update(key || "default").digest("hex").slice(0, 12);
    const file = join(dir, `frame-${hash}.n`);
    const prev = existsSync(file) ? Number(readFileSync(file, "utf8").trim()) || 0 : 0;
    const next = (prev + 1) % 10_000;
    writeFileSync(file, `${next}\n`, { mode: 0o600 });
    return next;
  } catch {
    return Math.floor(Date.now() / 1000) % 12;
  }
}

function fadeRgb(rgb: readonly [number, number, number], fade: number): [number, number, number] {
  const f = Math.max(0, Math.min(100, fade));
  return [
    Math.round(rgb[0] + (GREY - rgb[0]) * f / 100),
    Math.round(rgb[1] + (GREY - rgb[1]) * f / 100),
    Math.round(rgb[2] + (GREY - rgb[2]) * f / 100),
  ];
}

const ansiRgb = ([r, g, b]: [number, number, number]) => `\x1b[38;2;${r};${g};${b}m`;
const hexRgb = ([r, g, b]: [number, number, number]) =>
  `#${r.toString(16).padStart(2, "0")}${g.toString(16).padStart(2, "0")}${b.toString(16).padStart(2, "0")}`.toUpperCase();

/** Renders the `◐ p3d` rainbow spinner / `✦ p3d` sparkle segment as ANSI or plain text. */
export function renderPulseAnsi(active: ActivePulse, frame: number, plain = false): string {
  const glyph = active.sparkle ? "✦" : FRAMES[frame % FRAMES.length]!;
  if (plain) return `${glyph} p3d`;
  const ballRgb = fadeRgb(active.sparkle ? SPARKLE_RGB : RAINBOW[frame % RAINBOW.length]!, active.fade);
  const letters = ["p", "3", "d"].map((c, i) => `${ansiRgb(fadeRgb(RAINBOW[(frame + 1 + i) % RAINBOW.length]!, active.fade))}${c}`).join("");
  return `${ansiRgb(ballRgb)}${glyph} ${letters}${RESET}`;
}

/** Renders the `◐ p3d` rainbow spinner / `✦ p3d` sparkle segment as Codex TUI statusline nodes. */
export function renderPulseCodexNodes(active: ActivePulse, frame: number): CodexTreeNode[] {
  const glyph = active.sparkle ? "✦" : FRAMES[frame % FRAMES.length]!;
  const ballColor = hexRgb(fadeRgb(active.sparkle ? SPARKLE_RGB : RAINBOW[frame % RAINBOW.length]!, active.fade));
  const nodes: CodexTreeNode[] = [
    { type: "text", props: { color: ballColor }, children: [glyph] },
    " ",
  ];
  for (let i = 0; i < 3; i++) {
    const ch = "p3d"[i]!;
    const color = hexRgb(fadeRgb(RAINBOW[(frame + 1 + i) % RAINBOW.length]!, active.fade));
    nodes.push({ type: "text", props: { color }, children: [ch] });
  }
  return nodes;
}

function gitBranch(cwd: string): string {
  if (!cwd) return "";
  try {
    const r = spawnSync("git", ["-C", cwd, "--no-optional-locks", "rev-parse", "--abbrev-ref", "HEAD"], { encoding: "utf8", timeout: 400 });
    if (r.status !== 0) return "";
    const out = r.stdout.trim();
    if (out !== "HEAD") return out;
    const s = spawnSync("git", ["-C", cwd, "--no-optional-locks", "rev-parse", "--short", "HEAD"], { encoding: "utf8", timeout: 400 });
    return s.status === 0 ? s.stdout.trim() : "";
  } catch {
    return "";
  }
}

function contextBar(usedPct: number): string {
  const pct = Math.max(0, Math.min(100, Math.round(usedPct)));
  const filled = Math.max(0, Math.min(10, Math.floor(pct * 10 / 100)));
  return `[${"█".repeat(filled)}${"░".repeat(10 - filled)}] ${pct}% ctx`;
}

export interface StatuslineInput {
  session_id?: string;
  conversationId?: string;
  cwd?: string;
  workspace?: { current_dir?: string };
  model?: { display_name?: string; id?: string };
  context_window?: { used_percentage?: number | null };
}

/** Renders a full Claude Code / Antigravity statusline with the `p3d` segment prepended when active. */
export function renderFullStatusline(input: StatuslineInput, opts: { home?: string; now?: number; frame?: number; plain?: boolean } = {}): string {
  const cwd = input.workspace?.current_dir || input.cwd || "";
  const sid = input.session_id || input.conversationId || "";
  const active = readActivePulse({ cwd: cwd || undefined, sessionId: sid || undefined, home: opts.home, now: opts.now });
  const frame = opts.frame ?? (active ? nextFrame(sid || cwd || String(active.record.pid), opts.home) : 0);
  const pulse = active ? renderPulseAnsi(active, frame, opts.plain) : "";
  const user = process.env.USER || (() => { try { return userInfo().username; } catch { return ""; } })();
  const host = hostname().split(".")[0] || "";
  const branch = gitBranch(cwd);
  const used = input.context_window?.used_percentage;
  const model = input.model?.display_name || input.model?.id || "";

  if (opts.plain) {
    const parts = [
      pulse,
      [user && host ? `${user}@${host}` : "", cwd, branch ? `(${branch})` : ""].filter(Boolean).join(" "),
      typeof used === "number" && Number.isFinite(used) ? contextBar(used) : "",
      model,
    ].filter(Boolean);
    return parts.join(" | ") || "paprika3d";
  }

  const green = "\x1b[32m", yellow = "\x1b[33m", cyan = "\x1b[36m";
  const prefix = pulse ? `${pulse} | ` : "";
  const idPart = user && host ? `${green}${user}@${host} ` : "";
  const dirPart = cwd ? `${yellow}${cwd}` : "";
  const gitPart = branch ? `${cyan} (${branch})` : "";
  const head = `${idPart}${dirPart}${gitPart}${RESET}`.trim();
  const rest = [
    head,
    typeof used === "number" && Number.isFinite(used) ? contextBar(used) : "",
    model,
  ].filter(Boolean).join(" | ");
  return `${prefix}${rest || "paprika3d"}`;
}

export interface CodexStatuslineState {
  thread?: {
    id?: string;
    workspace?: { cwd?: string };
    model?: { display_name?: string; reasoning_level?: string };
    usage?: { context?: { used_percentage?: number | null } };
  };
}

/** Renders the Codex TUI `status_line_provider` UI tree for `resources/read`. */
export function renderCodexFooterTree(state: CodexStatuslineState, opts: { home?: string; now?: number; frame?: number } = {}): { type: "text"; props: { preserveWhitespace: true }; children: CodexTreeNode[] } {
  const thread = state.thread ?? {};
  const cwd = thread.workspace?.cwd ?? "";
  const sid = thread.id ?? "";
  const active = readActivePulse({ cwd: cwd || undefined, sessionId: sid || undefined, home: opts.home, now: opts.now });
  const frame = opts.frame ?? (active ? nextFrame(sid || cwd || String(active.record.pid), opts.home) : 0);
  const children: CodexTreeNode[] = [];
  if (active) {
    children.push(...renderPulseCodexNodes(active, frame), " | ");
  }
  const user = process.env.USER || (() => { try { return userInfo().username; } catch { return ""; } })();
  const host = hostname().split(".")[0] || "";
  if (user && host) {
    children.push({ type: "text", props: { color: "green" }, children: [`${user}@${host} `] });
  }
  if (cwd) {
    children.push({ type: "text", props: { color: "yellow" }, children: [cwd] });
    const branch = gitBranch(cwd);
    if (branch) children.push({ type: "text", props: { color: "cyan" }, children: [` (${branch})`] });
  }
  const used = thread.usage?.context?.used_percentage;
  if (typeof used === "number" && Number.isFinite(used)) {
    children.push(` | ${contextBar(used)}`);
  }
  const model = [thread.model?.display_name, thread.model?.reasoning_level].filter(Boolean).join(" ");
  if (model) {
    children.push(children.length ? ` | ${model}` : model);
  }
  if (!children.length) children.push("Codex");
  return { type: "text", props: { preserveWhitespace: true }, children };
}

const CODEX_URI = "ui://paprika3d/footer";
const CODEX_TOOL = {
  name: "statusline",
  title: "paprika3d status line",
  description: "Shows live paprika3d activity and workspace status in the Codex footer.",
  inputSchema: { type: "object", properties: {} },
  _meta: { "openai/ui": { entrypoints: [{ type: "statusline", resourceUri: CODEX_URI }] } },
};

/** Handles one JSON-RPC method for the Codex statusline provider MCP server. */
export function handleCodexStatuslineRpc(method: string, params: Record<string, any> = {}, opts: { home?: string; now?: number } = {}): unknown {
  switch (method) {
    case "initialize":
      return {
        protocolVersion: params.protocolVersion ?? "2025-06-18",
        capabilities: { tools: {}, resources: {} },
        serverInfo: { name: "paprika3d-statusline", version: process.env.PAPRIKA3D_VERSION ?? "0.0.0-src" },
      };
    case "ping":
      return {};
    case "tools/list":
      return { tools: [CODEX_TOOL] };
    case "tools/call":
      return { content: [{ type: "text", text: `The statusline resource is ${CODEX_URI}.` }] };
    case "resources/list":
      return { resources: [{ name: "footer", uri: CODEX_URI, mimeType: "application/json" }] };
    case "resources/templates/list":
      return { resourceTemplates: [] };
    case "resources/read": {
      if (params.uri !== CODEX_URI) throw { code: -32602, message: `Unknown resource URI: ${params.uri}` };
      const state = (params._meta?.["com.openai/codex-statusline-state"] ?? {}) as CodexStatuslineState;
      const tree = renderCodexFooterTree(state, opts);
      return { contents: [{ uri: CODEX_URI, mimeType: "application/json", text: JSON.stringify(tree) }] };
    }
    default:
      throw { code: -32601, message: `Method not found: ${method}` };
  }
}

async function serveCodexStatusline(): Promise<void> {
  const dec = new TextDecoder();
  let buf = "";
  const send = (msg: unknown) => { process.stdout.write(JSON.stringify(msg) + "\n"); };
  for await (const chunk of process.stdin) {
    buf += dec.decode(chunk as Uint8Array, { stream: true });
    let nl: number;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (!line) continue;
      let req: any;
      try { req = JSON.parse(line); }
      catch { send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } }); continue; }
      if (!req || typeof req !== "object" || typeof req.method !== "string") {
        send({ jsonrpc: "2.0", id: req?.id ?? null, error: { code: -32600, message: "Invalid request" } });
        continue;
      }
      if (req.id === undefined || req.id === null) continue;
      try {
        send({ jsonrpc: "2.0", id: req.id, result: handleCodexStatuslineRpc(req.method, req.params ?? {}) });
      } catch (e: any) {
        const code = typeof e?.code === "number" ? e.code : -32603;
        send({ jsonrpc: "2.0", id: req.id, error: { code, message: String(e?.message ?? e) } });
      }
    }
  }
}

async function readStdinText(): Promise<string> {
  if (process.stdin.isTTY) return "";
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
  return Buffer.concat(chunks).toString("utf8");
}

/** CLI entry point for `paprika3d statusline [--segment | --json | --codex-mcp] [--cwd DIR] [--session ID] [--plain]`. */
export async function statuslineCommand(args: string[]): Promise<void> {
  if (args.includes("--codex-mcp")) {
    await serveCodexStatusline();
    return;
  }
  const flag = (name: string) => args.includes(name);
  const value = (name: string) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
  const raw = await readStdinText();
  let input: StatuslineInput = {};
  if (raw.trim()) {
    try { input = JSON.parse(raw) as StatuslineInput; } catch {}
  }
  const cwd = value("--cwd") ?? input.workspace?.current_dir ?? input.cwd;
  const sessionId = value("--session") ?? input.session_id ?? input.conversationId;
  const plain = flag("--plain");

  if (flag("--json")) {
    const active = readActivePulse({ cwd: cwd || undefined, sessionId: sessionId || undefined });
    const frame = active ? nextFrame(sessionId || cwd || String(active.record.pid)) : 0;
    const out = active
      ? {
          active: true,
          state: active.record.state,
          tool: active.record.tool,
          detail: active.record.detail ?? null,
          cwd: active.record.cwd ?? null,
          client: active.record.client ?? null,
          ageMs: active.ageMs,
          fade: active.fade,
          sparkle: active.sparkle,
          text: renderPulseAnsi(active, frame, plain),
        }
      : { active: false, state: "idle", tool: null, detail: null, cwd: null, client: null, ageMs: null, fade: -1, sparkle: false, text: "" };
    process.stdout.write(JSON.stringify(out) + "\n");
    return;
  }

  if (flag("--segment")) {
    const active = readActivePulse({ cwd: cwd || undefined, sessionId: sessionId || undefined });
    if (!active) return;
    const frame = nextFrame(sessionId || cwd || String(active.record.pid));
    process.stdout.write(renderPulseAnsi(active, frame, plain));
    return;
  }

  const merged: StatuslineInput = { ...input, ...(cwd ? { cwd } : {}), ...(sessionId ? { session_id: sessionId } : {}) };
  process.stdout.write(renderFullStatusline(merged, { plain }));
}
