import { randomBytes } from "node:crypto";
import { lstat, mkdir, rename, rm, writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";
import { isStrict } from "./enterprise.ts";
import { isOff, locked, postStatus, readOwn } from "./telemetry.ts";
import { dateUTC, detailBit, empty, emptyCounts, family, masks, MAX_DAILY_CALLS, tools, validSummary, version, type Flags, type Summary } from "./public-usage.ts";

export const rollout = process.env.PAPRIKA3D_CHANNEL === "stable" && process.env.PAPRIKA3D_PUBLIC_USAGE === "1" && !isStrict();
const release = process.env.PAPRIKA3D_VERSION ?? "";
const host = process.env.PAPRIKA3D_TELEMETRY_URL;
const allowed = () => rollout && !isOff() && !!host && !!process.env.PAPRIKA3D_TELEMETRY_KEY && version.test(release);
type Mode = "off" | "basic" | "diagnostics";
type Choice = { mode: Mode; generation: string; first: string; day: string; token: string; counts?: number[] };
const blank = (mode: Mode): Choice => ({ mode, generation: "", first: "", day: "", token: "" });
const clampCalls = (n: number) => Math.min(MAX_DAILY_CALLS, Math.max(0, Math.trunc(n)));
const validCounts = (v: unknown): v is number[] => Array.isArray(v) && v.length === tools.length &&
  v.every(n => typeof n === "number" && Number.isInteger(n) && n >= 0 && n <= MAX_DAILY_CALLS);
const random = () => randomBytes(16).toString("hex");

// Consent is a user preference. Project folders and PAPRIKA3D_HOME never supply it.
async function location(create: boolean) {
  const root = join(homedir(), ".paprika3d"), dir = join(root, "usage");
  for (const path of [root, dir]) {
    if (create) await mkdir(path, { mode: 0o700 }).catch(e => { if (e.code !== "EEXIST") throw e; });
    const s = await lstat(path).catch(e => { if (e.code !== "ENOENT") throw e; });
    if (!s && !create) return;
    if (!s?.isDirectory() || process.getuid && (s.uid !== process.getuid() || (s.mode & (path === dir ? 0o077 : 0o022))))
      throw new Error("unsafe usage directory");
  }
  return dir;
}

async function readChoice(dir?: string): Promise<Choice> {
  if (!dir) return blank("basic");
  const file = join(dir, "v1.json");
  const value = await readOwn(file, 1024);
  if (value === undefined) return blank("basic");
  const stat = await lstat(file);
  if (!value || !stat.isFile() || stat.nlink !== 1 || stat.ino !== value.ino ||
      process.getuid && (stat.uid !== process.getuid() || stat.mode & 0o077)) throw new Error("unsafe usage preference");
  const c = JSON.parse(value.text) as Choice;
  if (!c || !["off", "basic", "diagnostics"].includes(c.mode) || ![c.first, c.day].every(v => typeof v === "string" && (!v || /^\d{4}-\d\d-\d\d$/.test(v))) ||
      ![c.token, c.generation].every(v => typeof v === "string" && (!v || /^[0-9a-f]{32}$/.test(v))) ||
      (c.mode === "diagnostics" && !c.generation) || !!c.day !== !!c.token ||
      (c.counts !== undefined && !validCounts(c.counts))) throw new Error("invalid usage preference");
  return c;
}

async function update(change: (current: Choice) => Choice | null) {
  const dir = await location(true);
  if (!dir) return null;
  return locked<Choice | null>(dir, async own => {
    const current = await readChoice(dir), next = change(current);
    if (!next || current === next) return next;
    const temp = join(dir, "." + random());
    await writeFile(temp, JSON.stringify(next), { mode: 0o600, flag: "wx" });
    try {
      if (!await own()) return null;
      await rename(temp, join(dir, "v1.json"));
      return next;
    } finally { await rm(temp, { force: true }); }
  }, null);
}

const snapshot = (f: Flags, c: Choice, client: string): Summary => {
  const { details, ...ordinary } = f;
  const counts = c.counts?.some(n => n > 0) ? c.counts : undefined;
  let tried = ordinary.tried;
  if (counts) for (let i = 0; i < tools.length; i++) if (counts[i]! > 0) tried |= 1 << i;
  return { v: 1, day: c.day, token: c.token, first: !!tried && c.day === c.first, release, client: family(client),
    ...ordinary, tried, ...(counts && { counts }), ...(c.mode === "diagnostics" && { details }) };
};

export async function usageCommand(args: string[]) {
  const action = args[0] ?? "status";
  if (!rollout) throw new Error("This build does not send public usage summaries.");
  if (args.length > 1 || !["enable", "basic", "disable", "preview", "status"].includes(action))
    throw new Error("usage: paprika3d usage status|preview|enable|basic|disable");
  const c = await readChoice(await location(false));
  console.log(`Public usage: ${allowed() ? c.mode : "off (environment or build override)"}. Saved choice: ${c.mode}. Applies across projects on this account.`);
  if (action === "status") return;
  if (action !== "disable") {
    const day = dateUTC(), example = { ...empty(), tried: 3, ok: 3, basic: 33, details: detailBit("lookAfterOpen") };
    const sampleCounts = emptyCounts(); sampleCounts[0] = 2; sampleCounts[1] = 4;
    console.log(`Daily summaries to ${host || "(no receiver)"}/usage/v1. Examples with synthetic data:`);
    for (const mode of ["basic", "diagnostics"] as const)
      console.log(mode, JSON.stringify(snapshot(example, { ...blank(mode), day, first: day, token: "0".repeat(32), counts: sampleCounts }, "other")));
    console.log("Flags in bit order:", JSON.stringify(masks));
    console.log("Basic counts tools (and daily per-tool call totals), replies, failures, fixed error categories, open/look retries, time bands (1 s and 10 s), page technology and images. Diagnostics adds the remaining details flags. No arguments, pictures or project names. A daily keyed hash of your IP limits uploads. After midnight UTC the next valid submission or authorized aggregate read removes prior tokens and network counters and deletes totals older than 90 days. Idle periods delay cleanup. Downgrading or disabling cannot retract previously merged flags.");
    if (action === "preview") return;
    if (!allowed() || !process.stdin.isTTY || !process.stdout.isTTY) throw new Error("Sharing requires an interactive terminal and telemetry enabled.");
    const { createInterface } = await import("node:readline/promises");
    const terminal = createInterface({ input: process.stdin, output: process.stdout });
    try {
      if (await terminal.question(`Type yes to share ${action === "enable" ? "diagnostics" : "basic summaries"}: `) !== "yes") return;
    } finally { terminal.close(); }
  }
  const mode = action === "enable" ? "diagnostics" : action === "basic" ? "basic" : "off";
  const next = await update(old => old.mode === mode ? old : {
    ...(mode === "off" ? blank(mode) : old), mode, generation: random(),
  });
  if (!next) throw new Error("Could not save the usage preference");
  console.log(`Usage set to ${mode}. Restart MCP servers to start sharing. Existing pings and voluntary feedback have separate settings.`);
}

export function startUsage(client: string) {
  if (!allowed() || /^(smoke|probe|mcpwatch|asset-check|temple|paprika3d-install-matrix)/i.test(client)) return;
  let stopped = false, busy = false, dirty = false, sentTool = false, posts = 0;
  let day = dateUTC(), flags = empty(), pendingCounts = emptyCounts(), timer: ReturnType<typeof setTimeout> | undefined;
  let diagnostics = false;
  const initial = location(false).then(readChoice).then(c => {
    stopped = c.mode === "off";
    diagnostics = c.mode === "diagnostics";
    return c;
  }).catch(() => { stopped = true; return null; });

  function schedule() {
    if (busy || stopped || !dirty || posts >= 32) return;
    if (flags.tried && !sentTool) {
      clearTimeout(timer);
      timer = undefined;
      void flush();
    } else timer ??= setTimeout(() => { timer = undefined; void flush(); }, 1000).unref();
  }
  async function flush() {
    const forDay = day;
    busy = true;
    dirty = false;
    try {
      const started = await initial;
      if (!started || stopped || !allowed() || forDay !== day || day !== dateUTC()) return;
      const delta = pendingCounts.slice(), hasDelta = delta.some(n => n > 0);
      const current = await update(c => {
        if (c.generation !== started.generation || c.mode !== started.mode || c.mode === "off") return null;
        const sameDay = c.day === day;
        if (sameDay && !hasDelta && (c.first || !flags.tried)) return c;
        const base = sameDay && c.counts ? c.counts : emptyCounts();
        const counts = hasDelta ? base.map((n, i) => clampCalls(n + delta[i]!)) : sameDay ? c.counts : undefined;
        return { ...c, day, token: sameDay ? c.token : random(), first: c.first || (flags.tried ? day : ""),
          ...(counts ? { counts } : { counts: undefined }) };
      });
      if (!current) { stopped = true; return; }
      if (hasDelta) for (let i = 0; i < tools.length; i++) pendingCounts[i] = Math.max(0, pendingCounts[i]! - delta[i]!);
      if (!allowed() || forDay !== day || day !== dateUTC()) return;
      if (flags.tried && !current.first) { dirty = true; return; }
      const payload = snapshot(flags, current, client);
      if (!validSummary(payload, day)) return;
      sentTool ||= !!flags.tried;
      posts++;
      await postStatus("/usage/v1", JSON.stringify(payload));
    } catch { stopped = true; }
    finally { busy = false; schedule(); }
  }

  return {
    get active() { return !stopped && allowed(); },
    get diagnostics() { return diagnostics && !stopped; },
    add(at: string, patch: Partial<Flags>) {
      if (stopped || !allowed() || at !== dateUTC()) return;
      if (at !== day) { day = at; flags = empty(); pendingCounts = emptyCounts(); posts = 0; sentTool = false; dirty = false; }
      for (const key of Object.keys(masks) as (keyof Flags)[]) {
        if (key === "details" && !diagnostics) continue;
        const next = flags[key] | (patch[key] ?? 0);
        if (next !== flags[key]) { flags[key] = next; dirty = true; }
      }
      if (patch.tried) {
        for (let i = 0; i < tools.length; i++) {
          if (patch.tried & (1 << i)) {
            pendingCounts[i] = clampCalls(pendingCounts[i]! + 1);
            dirty = true;
          }
        }
      }
      schedule();
    },
    async listed() {
      await initial;
      if (diagnostics) this.add(dateUTC(), { details: detailBit("listed") });
    },
  };
}
