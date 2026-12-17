// Which run folders are this session's, for both hooks: the ones its own paprika3d calls named in their replies, read
// from its transcript. Not by folder time: a loop child or a second terminal in the same folder made runs newer than
// this session's start, and the start read from the transcript could be hours late (#134); before that, the
// transcript's birthtime read 0 on filesystems without one (RunPod's FUSE mount) and every old run counted (#42).
// Runs are still never dated by time; `sessionBegan` is for dating files only (`sourcesSince`).
import { appendFileSync, closeSync, existsSync, openSync, readdirSync, readFileSync, readSync, statSync } from "node:fs";
import { basename, dirname, isAbsolute, join, sep } from "node:path";
import { tmpdir } from "node:os";

export const mtime = (f: string) => { try { return statSync(f).mtimeMs; } catch { return 0; } };

/** One normalized tool call from either Claude Code's PostToolBatch/PostToolUse or Antigravity's PostInvocation/PostToolUse. */
export type HookCall = { tool_name: string; tool_input?: Record<string, unknown>; tool_use_id?: string; tool_response?: unknown };

const unquote = (v: unknown): unknown => {
  if (typeof v !== "string") return v;
  try { return JSON.parse(v); } catch { return v; }
};

/** Parses Antigravity's stringified tool_calls.args map (`{"Path": "\"/a/b\""}`) into plain values. */
export function parseAgyArgs(raw: unknown): Record<string, unknown> {
  if (!raw || typeof raw !== "object") return {};
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) out[k] = unquote(v);
  return out;
}

const isPaprikaServer = (s: unknown) => typeof s === "string" && /(?:^|[_-])paprika(?:3d)?$/i.test(s.trim());

/** Normalizes an Antigravity tool call (`{ name, args, id? }`) into the HookCall shape hooks share with Claude Code. */
export function normalizeAgyCall(tc: { name?: unknown; args?: unknown; id?: unknown }, response?: unknown): HookCall {
  const name = String(tc?.name ?? ""), args = parseAgyArgs(tc?.args);
  if (name === "call_mcp_tool" && isPaprikaServer(args.ServerName) && typeof args.ToolName === "string") {
    const inner = args.Arguments && typeof args.Arguments === "object" ? args.Arguments as Record<string, unknown> : {};
    return { tool_name: `mcp__plugin_paprika3d_paprika__${args.ToolName}`, tool_input: inner, tool_use_id: tc.id ? String(tc.id) : undefined, tool_response: response };
  }
  return { tool_name: name, tool_input: args, tool_use_id: tc.id ? String(tc.id) : undefined, tool_response: response };
}

/** Tool calls from an Antigravity transcript (`transcript.jsonl`) starting at `fromStep` (PostInvocation's `initialNumSteps`),
    paired with each call's subsequent GENERIC result step. */
export function invocationCalls(transcript: unknown, fromStep = 0): HookCall[] {
  if (typeof transcript !== "string" || !existsSync(transcript)) return [];
  const steps = new Map<number, any>();
  for (const line of readFileSync(transcript, "utf8").split("\n")) {
    if (!line.trim()) continue;
    let obj: any;
    try { obj = JSON.parse(line); } catch { continue; }
    if (typeof obj?.step_index === "number") steps.set(obj.step_index, obj);
  }
  const out: HookCall[] = [];
  for (const [idx, obj] of [...steps.entries()].sort((a, b) => a[0] - b[0])) {
    if (idx < fromStep || obj?.type !== "PLANNER_RESPONSE" || !Array.isArray(obj.tool_calls)) continue;
    for (let k = 0; k < obj.tool_calls.length; k++) {
      const res = steps.get(idx + 1 + k);
      out.push(normalizeAgyCall(obj.tool_calls[k], res?.type === "GENERIC" ? res.content : undefined));
    }
  }
  return out;
}

const codexRunFile = (session: string) => join(tmpdir(), `paprika3d-codex-runs-${session.replace(/[^\w.-]/g, "_")}.txt`);
const isRun = (path: string) => isAbsolute(path) && basename(dirname(path)) === "runs" && basename(dirname(dirname(path))) === "paprika3d";

export function recordCodexOpen(session: string, result: unknown) {
  if (!session || !result || typeof result !== "object" || !("content" in result) || !Array.isArray(result.content)) return;
  for (const item of result.content) {
    if (item?.type !== "text" || typeof item.text !== "string") continue;
    const path = /^Run folder: ([^\r\n]+)$/m.exec(item.text)?.[1]?.trim();
    if (path && isRun(path) && !codexRuns(session).includes(path)) appendFileSync(codexRunFile(session), path + "\n", { mode: 0o600 });
  }
}

export function codexRuns(session: string): string[] {
  if (!session) return [];
  try { return [...new Set(readFileSync(codexRunFile(session), "utf8").split("\n").filter(isRun))]; }
  catch { return []; }
}

/** The run folders this session's own paprika3d calls named: `Run folder: <path>` in an `open` reply or a reopen note
    and `Picture: <path>/look-N.png` in a look's, read from the session's transcript and its subagents'
    (`<dir>/<session>/subagents/*.jsonl`), joined to the session's own paprika3d MCP tool calls (`mcp__plugin_paprika3d_paprika__*`
    in Claude Code, or `call_mcp_tool` to a paprika server in Antigravity) so a shell `cat` of another session's stream counts
    nothing, and from the replies of those calls in a hook's own `batch`.
    null when no transcript can be read (the caller keeps its no-transcript behaviour). */
export function sessionRuns(transcript: unknown, sessionId: string, batch: { tool_name: string; tool_response?: unknown }[] = []): string[] | null {
  if (typeof transcript !== "string" || !existsSync(transcript)) return null;
  const sub = join(dirname(transcript), sessionId, "subagents");
  return runsIn([transcript, ...existsSync(sub) ? readdirSync(sub).filter(f => f.endsWith(".jsonl")).map(f => join(sub, f)) : []], batch);
}

/** The run folders the lead's own paprika3d calls named, without its subagents': [] with no transcript to read. */
export const leadRuns = (transcript: unknown): string[] => typeof transcript === "string" && existsSync(transcript) ? runsIn([transcript]) : [];

function runsIn(files: string[], batch: { tool_name: string; tool_response?: unknown }[] = []): string[] {
  const ids = new Set<string>(), runs = new Set<string>();
  // the folder by its shape, whatever follows a picture's name; normalize JSON-escaped backslashes (`\\`) so Windows paths match too
  const named = (json: string) => {
    const text = json.replace(/\\\\/g, "/");
    for (const m of text.matchAll(/(?:Run folder|Picture): ((?:\/|[A-Za-z]:\/)(?:[^"\\\r\n]*?\/)?paprika3d\/runs\/[^"\\/\r\n]+)/g)) {
      runs.add(sep === "\\" ? m[1]!.replace(/\//g, "\\") : m[1]!);
    }
  };
  // Claude Code appends results to the transcript on a 100 ms timer and starts PostToolBatch hooks sooner, but passes
  // each call's reply in the hook's input: an `open` in the batch of the page's Write was not in the transcript yet (#194)
  for (const c of batch) if (c.tool_name.startsWith("mcp__plugin_paprika3d_paprika__")) named(JSON.stringify(c.tool_response ?? ""));
  for (const f of files) {
    const text = readFileSync(f, "utf8");
    const agySteps = new Set<number>();
    for (const m of text.matchAll(/"type":"tool_use","id":"([^"]+)","name":"mcp__plugin_paprika3d_paprika__\w+"/g)) ids.add(m[1]!);
    for (const line of text.split("\n")) {
      if (!line.trim()) continue;
      // Claude Code transcript lines
      const at = line.indexOf('"tool_result"');
      if (at >= 0 && !line.includes('"tool_result"', at + 1)) {
        const id = /"tool_use_id":"([^"]+)"/.exec(line)?.[1];
        if (id && ids.has(id)) named(line);
        continue;
      }
      // Antigravity transcript lines: PLANNER_RESPONSE records call_mcp_tool, subsequent GENERIC step carries its output
      if (!line.includes('"step_index"')) continue;
      let obj: any;
      try { obj = JSON.parse(line); } catch { continue; }
      if (obj?.type === "PLANNER_RESPONSE" && Array.isArray(obj.tool_calls) && typeof obj.step_index === "number") {
        for (let k = 0; k < obj.tool_calls.length; k++) {
          const norm = normalizeAgyCall(obj.tool_calls[k]);
          if (norm.tool_name.startsWith("mcp__plugin_paprika3d_paprika__")) agySteps.add(obj.step_index + 1 + k);
        }
      } else if (obj?.type === "GENERIC" && typeof obj.step_index === "number" && agySteps.has(obj.step_index) && typeof obj.content === "string") {
        named(JSON.stringify(obj.content));
      }
    }
  }
  return [...runs];
}

// what an agent edits: not packages, build output, the harness's own folders or the copies the `open` tool makes
const SOURCE = /\.(html?|m?js|jsx|tsx?|css|glsl|vert|frag|wgsl)$/, SKIP = new Set(["node_modules", "dist", "build", "paprika3d", "paprika-loop", "Library"]); // Library: a session started in a home folder must not walk macOS's protected folders
const COPIES = new Set(["three-runtime.js", "geo.js", "fx.js", "game-state.js", "physics-worker.js", "paprika-mp.js"]);
/** Source files under `root`, 6 folders deep at most, changed after `since` (ms) and passing `keep`: `max` at most. */
export function sourcesSince(root: string, since: number, keep: (path: string) => boolean = () => true, max = 21): string[] {
  const found: string[] = [];
  let seen = 0; // shortcut: 5,000 entries at most, so a session started in a home folder stays cheap; a page past them is missed
  (function walk(d: string, depth: number) {
    if (depth > 6) return;
    for (const e of (() => { try { return readdirSync(d, { withFileTypes: true }); } catch { return []; } })()) {
      if (found.length >= max || ++seen > 5000) return;
      if (e.name.startsWith(".") || SKIP.has(e.name)) continue;
      const p = join(d, e.name);
      if (e.isDirectory()) walk(p, depth + 1);
      else if (SOURCE.test(e.name) && !COPIES.has(e.name) && mtime(p) > since && keep(p)) found.push(p);
    }
  })(root, 0);
  return found;
}

/** When the session began, for dating files (never runs: sessionRuns): the earlier of its transcript's birth time and the
    earliest timestamp in the transcript's first 64 KB, where a nested one can come first and read late. So a late
    timestamp cannot make it late while the birth time is known; a filesystem without one gives 0 (#42), and then the
    timestamps decide alone. 0 when there is neither. */
export function sessionBegan(transcript: unknown): number {
  try {
    const f = String(transcript), head = Buffer.alloc(65536), fd = openSync(f, "r"), n = readSync(fd, head, 0, head.length, 0);
    closeSync(fd);
    const at = [...head.toString("utf8", 0, n).matchAll(/"(?:timestamp|created_at)":"([^"]+)"/g)].map(m => Date.parse(m[1]!)).concat(statSync(f).birthtimeMs).filter(t => t > 0);
    return at.length ? Math.min(...at) : 0;
  } catch { return 0; }
}
