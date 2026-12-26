// Engine bridges: the playtest loop (open, observe, interact, look, test, invariants, eval, perf) on a Godot, Unity or
// Unreal game, through a small bridge inside the engine (native/<engine>/) that speaks one protocol: a JSON request per
// line on 127.0.0.1 and a JSON reply per line. The bridge pauses the game at frame 0 on a fixed 60 Hz clock and a
// seeded RNG, and only `step` advances it, as the browser harness's paused clock does. What ports from the page
// harness is the method: the describe/observe/act/setState contract, the step and expect formats, game-tests.json and
// its rerun, and the invariants. Editing scenes and assets stays with each engine's own MCP or CLI.
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { createConnection, type Socket } from "node:net";
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { homedir } from "node:os";
import { isDeepStrictEqual } from "node:util";
import { predicates, verdicts, saveTest, savedCheck, savedPlay, type Keypoint } from "./contract.ts";

export const NATIVE = ["godot", "unity", "unreal"] as const;
export type NativeEngine = (typeof NATIVE)[number];
export const isNative = (e: unknown): e is NativeEngine => NATIVE.includes(e as NativeEngine);
const NAME: Record<NativeEngine, string> = { godot: "Godot", unity: "Unity", unreal: "Unreal" };
const ENV: Record<NativeEngine, string> = { godot: "PAPRIKA3D_GODOT", unity: "PAPRIKA3D_UNITY", unreal: "PAPRIKA3D_UNREAL" };
/** Where an editor already running with the bridge listens when no port was given (Unity's and Unreal's editors). */
export const DEFAULT_PORT = 47123;
const BRIDGES = resolve(import.meta.dirname, "..", "native");
// what the engine's own tools do, named in open's reply: paprika plays and checks, they edit
const EDIT: Record<NativeEngine, string> = {
  godot: "Edit scenes and scripts as files (or with a Godot MCP); paprika plays and checks.",
  unity: "Edit scenes, assets and scripts with Unity's own MCP or CLI (the AI Assistant package); paprika plays and checks.",
  unreal: "Edit actors, Blueprints and materials with Unreal MCP (Unreal Editor 5.9+); paprika plays and checks."
};

type Reply = { id: number; ok: boolean; result?: any; error?: string };

/** One connection to a bridge: requests in order, each answered by id. */
export class Bridge {
  private buf = "";
  private next = 1;
  private waiting = new Map<number, { ok: (v: any) => void; no: (e: Error) => void; timer: NodeJS.Timeout }>();
  closed = false;
  private constructor(private socket: Socket) {
    socket.setNoDelay(true);
    socket.setEncoding("utf8");
    socket.on("data", (d: string) => {
      this.buf += d;
      for (let at = this.buf.indexOf("\n"); at >= 0; at = this.buf.indexOf("\n")) {
        const line = this.buf.slice(0, at); this.buf = this.buf.slice(at + 1);
        let r: Reply;
        try { r = JSON.parse(line); } catch { continue; }
        const w = this.waiting.get(r.id);
        if (!w) continue;
        this.waiting.delete(r.id); clearTimeout(w.timer);
        r.ok ? w.ok(r.result) : w.no(new Error(r.error ?? "the bridge answered with no error text"));
      }
    });
    const gone = () => {
      this.closed = true;
      for (const w of this.waiting.values()) { clearTimeout(w.timer); w.no(new Error("the engine closed the bridge connection")); }
      this.waiting.clear();
    };
    socket.on("close", gone); socket.on("error", gone);
  }
  static connect(port: number, timeoutMs = 2_000): Promise<Bridge> {
    return new Promise((ok, no) => {
      const s = createConnection({ host: "127.0.0.1", port });
      const t = setTimeout(() => { s.destroy(); no(new Error(`no bridge answered on 127.0.0.1:${port}`)); }, timeoutMs);
      s.once("connect", () => { clearTimeout(t); ok(new Bridge(s)); });
      s.once("error", e => { clearTimeout(t); no(e); });
    });
  }
  call<T = any>(cmd: string, args: Record<string, unknown> = {}, timeoutMs = 60_000): Promise<T> {
    if (this.closed) return Promise.reject(new Error("the engine closed the bridge connection"));
    const id = this.next++;
    return new Promise<T>((ok, no) => {
      const timer = setTimeout(() => { this.waiting.delete(id); no(new Error(`the bridge did not answer ${cmd} in ${Math.round(timeoutMs / 1000)} s`)); }, timeoutMs);
      this.waiting.set(id, { ok, no, timer });
      this.socket.write(JSON.stringify({ id, cmd, ...args }) + "\n");
    });
  }
  close() { this.closed = true; this.socket.destroy(); }
}

export interface NativeGame {
  engine: NativeEngine; version: string; cwd: string; bridge: Bridge; proc?: ChildProcess;
  describe: Record<string, unknown>; hasGame: boolean; renderer: string; size: [number, number];
  /** the engine's output lines and errors since the last call that reported them */
  output: string[]; errors: string[];
  /** state at the last observe or play, for "changed" */
  last?: unknown;
  close(): Promise<void>;
}

/** The DOM `event.code` a step names as each engine's key name. */
export function keyName(engine: NativeEngine, code: string): string {
  const m = /^Key([A-Z])$/.exec(code) ?? /^Digit(\d)$/.exec(code);
  const digit = ["Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"];
  if (m) return engine === "unreal" && /\d/.test(m[1]!) ? digit[+m[1]!]! : engine === "unity" && /\d/.test(m[1]!) ? `Digit${m[1]}` : m[1]!;
  const arrow = /^Arrow(Left|Right|Up|Down)$/.exec(code)?.[1];
  if (arrow) return engine === "unity" ? `${arrow}Arrow` : arrow;
  const side = /^(Shift|Control|Alt|Meta)(Left|Right)$/.exec(code);
  if (side) {
    const [, k, s] = side;
    if (engine === "godot") return k === "Control" ? "Ctrl" : k === "Meta" ? "Meta" : k!;
    return engine === "unity" ? `${s}${k === "Control" ? "Ctrl" : k === "Meta" ? "Meta" : k}` : `${s}${k === "Meta" ? "Command" : k}`;
  }
  const same: Record<string, Record<NativeEngine, string>> = {
    Space: { godot: "Space", unity: "Space", unreal: "SpaceBar" }, Enter: { godot: "Enter", unity: "Enter", unreal: "Enter" },
    Escape: { godot: "Escape", unity: "Escape", unreal: "Escape" }, Tab: { godot: "Tab", unity: "Tab", unreal: "Tab" },
    Backspace: { godot: "Backspace", unity: "Backspace", unreal: "BackSpace" }
  };
  if (same[code]) return same[code][engine];
  throw new Error(`key "${code}": name a key by its event.code, as KeyA, Digit1, ArrowLeft, Space, Enter, Escape, Tab, Backspace or ShiftLeft`);
}

const which = (names: string[]) => {
  for (const n of names) {
    const r = spawnSync(process.platform === "win32" ? "where" : "which", [n], { encoding: "utf8" });
    const p = r.status === 0 ? r.stdout.split(/\r?\n/)[0]!.trim() : "";
    if (p) return p;
  }
  return "";
};

/** The engine's executable: its PAPRIKA3D_<ENGINE> variable, then the usual names and install folders. */
export function engineBinary(engine: NativeEngine, cwd: string, env = process.env): string {
  const set = env[ENV[engine]];
  if (set) { if (!existsSync(set)) throw new Error(`${ENV[engine]} is ${set}, which does not exist`); return set; }
  const home = env.HOME || env.USERPROFILE || homedir();
  if (engine === "godot") {
    const p = which(["godot", "godot4", "Godot"]) || ["/Applications/Godot.app/Contents/MacOS/Godot"].find(existsSync);
    if (p) return p;
  }
  if (engine === "unity") {
    const v = /m_EditorVersion:\s*(\S+)/.exec(readOr(join(cwd, "ProjectSettings/ProjectVersion.txt")))?.[1];
    const hubs = [`/Applications/Unity/Hub/Editor`, join(home, "Unity/Hub/Editor"), "C:\\Program Files\\Unity\\Hub\\Editor"];
    for (const h of hubs) for (const ver of v ? [v] : dirs(h)) {
      const p = [join(h, ver, "Unity.app/Contents/MacOS/Unity"), join(h, ver, "Editor/Unity"), join(h, ver, "Editor/Unity.exe")].find(existsSync);
      if (p) return p;
    }
  }
  if (engine === "unreal") {
    const listed = [join(home, "Library/Application Support/Epic/UnrealEngineLauncher/LauncherInstalled.dat"), "C:\\ProgramData\\Epic\\UnrealEngineLauncher\\LauncherInstalled.dat"]
      .flatMap(f => { try { return JSON.parse(readOr(f)).InstallationList ?? []; } catch { return []; } })
      .filter((i: any) => /^UE_5/.test(i?.AppName ?? "")).sort((a: any, b: any) => b.AppName.localeCompare(a.AppName)).map((i: any) => String(i.InstallLocation));
    const found = ["C:\\Program Files\\Epic Games", join(home, "UnrealEngine")].flatMap(r => dirs(r).filter(d => /^UE_5/.test(d)).sort().reverse().map(d => join(r, d)));
    for (const d of [...listed, ...found]) {
      const p = [join(d, "Engine/Binaries/Mac/UnrealEditor.app/Contents/MacOS/UnrealEditor"), join(d, "Engine/Binaries/Linux/UnrealEditor"), join(d, "Engine/Binaries/Win64/UnrealEditor.exe")].find(existsSync);
      if (p) return p;
    }
  }
  throw new Error(`no ${NAME[engine]} found: set ${ENV[engine]} to its executable${engine === "unity" ? " (the Hub's Editor/Unity)" : engine === "unreal" ? " (UnrealEditor)" : ""}, or start the game with the paprika3d bridge yourself and set PAPRIKA3D_BRIDGE_PORT`);
}
const readOr = (f: string) => { try { return readFileSync(f, "utf8"); } catch { return ""; } };
const dirs = (d: string) => { try { return readdirSync(d); } catch { return []; } };

/** The engine's project file in `cwd`, or a line saying what is missing. */
export function projectFile(engine: NativeEngine, cwd: string): string {
  if (engine === "godot") { if (existsSync(join(cwd, "project.godot"))) return join(cwd, "project.godot"); throw new Error(`no project.godot in ${cwd}: pass the Godot project's folder as cwd`); }
  if (engine === "unity") { if (existsSync(join(cwd, "ProjectSettings/ProjectVersion.txt"))) return cwd; throw new Error(`no ProjectSettings/ProjectVersion.txt in ${cwd}: pass the Unity project's folder as cwd`); }
  const u = dirs(cwd).find(f => f.endsWith(".uproject"));
  if (u) return join(cwd, u);
  throw new Error(`no .uproject in ${cwd}: pass the Unreal project's folder as cwd`);
}

const GODOT_AUTOLOAD = 'PaprikaBridge="*res://addons/paprika3d/bridge.gd"';

/** Puts the engine's bridge in the project (replacing an older copy) and returns what it wrote, for the reply. */
export function installBridge(engine: NativeEngine, cwd: string): string[] {
  const wrote: string[] = [];
  const copy = (from: string, to: string) => {
    const src = join(BRIDGES, from), dst = join(cwd, to);
    const same = existsSync(dst) && sameTree(src, dst);
    if (!same) { mkdirSync(dst, { recursive: true }); cpSync(src, dst, { recursive: true }); wrote.push(to); }
  };
  if (engine === "godot") {
    copy("godot/addons/paprika3d", "addons/paprika3d");
    const f = join(cwd, "project.godot"), text = readFileSync(f, "utf8");
    if (!text.includes(GODOT_AUTOLOAD)) {
      const next = /^\[autoload\]\s*$/m.test(text) ? text.replace(/^\[autoload\]\s*$/m, `[autoload]\n\n${GODOT_AUTOLOAD}`) : `${text.trimEnd()}\n\n[autoload]\n\n${GODOT_AUTOLOAD}\n`;
      writeFileSync(f, next); wrote.push("project.godot's [autoload] PaprikaBridge");
    }
  } else if (engine === "unity") copy("unity/com.paprika3d.bridge", "Packages/com.paprika3d.bridge");
  else copy("unreal/Paprika3DBridge", "Plugins/Paprika3DBridge");
  return wrote;
}
const sameTree = (a: string, b: string): boolean => dirs(a).every(n => {
  const pa = join(a, n), pb = join(b, n);
  try { return readdirSync(pa) && sameTree(pa, pb); } catch { return readOr(pa) === readOr(pb) && existsSync(pb); }
});

/** The command line that starts `engine` on the project with the bridge listening on a free port. */
export function launchArgs(engine: NativeEngine, cwd: string, size: [number, number], seed = 1): string[] {
  const [w, h] = size;
  if (engine === "godot") return ["--path", cwd, "--resolution", `${w}x${h}`, "--fixed-fps", "60", "--disable-vsync", "--", "--paprika-port=0", `--paprika-seed=${seed}`];
  if (engine === "unity") return ["-projectPath", cwd, "-logFile", "-", "-screen-width", String(w), "-screen-height", String(h), "-paprikaPort", "0", "-paprikaSeed", String(seed)];
  return [projectFile("unreal", cwd), "-stdout", "-FullStdOutLogOutput", "-NoSplash", `-ResX=${w}`, `-ResY=${h}`, "-benchmark", "-fps=60", "-deterministic", "-paprikaPort=0", `-paprikaSeed=${seed}`];
}

const READY = /PAPRIKA_BRIDGE_PORT=(\d+)/;
// the bridge's own script failed to load, so no port will come
const BRIDGE_BROKEN = /Failed to (load script|instantiate an autoload).*paprika3d|PaprikaBridge.*(error CS|failed)|paprika3d_bridge.*Error/;
const ERRORISH = /^(ERROR|SCRIPT ERROR|USER ERROR|Error|Exception|NullReferenceException|LogPython: Error|.*\bError:)/;

/** Ends the engine when this process dies without closing it (SIGKILL, a crash): a watcher in its own process group reads
    a pipe only this process holds, and the pipe's end is the signal. SIGKILL follows SIGTERM by 5 s. Not on Windows. */
function endWithOwner(proc: ChildProcess) {
  if (process.platform === "win32" || !proc.pid) return;
  const w = spawn("sh", ["-c", `read _; kill -TERM ${proc.pid} && sleep 5 && kill -KILL ${proc.pid}`], { detached: true, stdio: ["pipe", "ignore", "ignore"] });
  w.on("error", () => {});
  w.unref();
  proc.once("exit", () => w.kill("SIGKILL")); // the pid may be another process's by the time this one ends
}

/** Opens the project in its engine with the bridge, paused at frame 0; an editor already running the bridge on
    PAPRIKA3D_BRIDGE_PORT (or 47123 for Unity and Unreal) is used instead of starting one. */
export async function openNative(engine: NativeEngine, cwd: string, opts: { size?: [number, number]; env?: NodeJS.ProcessEnv; timeoutMs?: number } = {}): Promise<{ game: NativeGame; wrote: string[]; reused: boolean }> {
  const env = opts.env ?? process.env, size = opts.size ?? [960, 540];
  const output: string[] = [], errors: string[] = [];
  const asked = Number(env.PAPRIKA3D_BRIDGE_PORT) || (engine === "godot" ? 0 : DEFAULT_PORT);
  if (asked) {
    const b = await Bridge.connect(asked, 1_000).catch(() => null);
    if (b) {
      const hello = await b.call("hello", {}, 5_000).catch(() => null);
      if (hello?.engine === engine) return { game: await made(engine, cwd, b, undefined, hello, output, errors), wrote: [], reused: true };
      b.close();
      if (env.PAPRIKA3D_BRIDGE_PORT) throw new Error(`PAPRIKA3D_BRIDGE_PORT ${asked} answers, but not as a ${NAME[engine]} bridge${hello?.engine ? ` (it is ${hello.engine})` : ""}`);
    } else if (env.PAPRIKA3D_BRIDGE_PORT) throw new Error(`no bridge answered on PAPRIKA3D_BRIDGE_PORT ${asked}: start the game with the paprika3d bridge, or unset it to let open start ${NAME[engine]}`);
  }
  projectFile(engine, cwd);
  const bin = engineBinary(engine, cwd, env);
  const wrote = installBridge(engine, cwd);
  if (engine === "godot") spawnSync(bin, ["--headless", "--path", cwd, "--import"], { timeout: 180_000, stdio: "ignore", env });
  const proc = spawn(bin, launchArgs(engine, cwd, size), { cwd, env, stdio: ["ignore", "pipe", "pipe"] });
  endWithOwner(proc);
  const port = await new Promise<number>((ok, no) => {
    const limit = opts.timeoutMs ?? (engine === "godot" ? 60_000 : 600_000);
    const t = setTimeout(() => no(new Error(`${NAME[engine]} started but its bridge did not report a port in ${Math.round(limit / 1000)} s.${tail(output, errors)}`)), limit);
    const read = (d: Buffer) => {
      for (const line of d.toString("utf8").split(/\r?\n/)) {
        if (!line.trim()) continue;
        const m = READY.exec(line);
        if (m) { clearTimeout(t); ok(+m[1]!); continue; }
        (ERRORISH.test(line.trim()) ? errors : output).push(line.trim());
        if (BRIDGE_BROKEN.test(line)) { clearTimeout(t); no(new Error(`${NAME[engine]} could not load the paprika3d bridge.${tail(output, errors)}`)); }
        if (output.length > 500) output.splice(0, 250);
      }
    };
    proc.stdout!.on("data", read); proc.stderr!.on("data", read);
    proc.once("exit", code => { clearTimeout(t); no(new Error(`${NAME[engine]} exited (code ${code}) before its bridge listened.${tail(output, errors)}`)); });
  }).catch(e => { proc.kill(); throw e; });
  const b = await Bridge.connect(port, 10_000);
  const hello = await b.call("hello", {}, 30_000);
  return { game: await made(engine, cwd, b, proc, hello, output, errors), wrote, reused: false };
}
const tail = (output: string[], errors: string[]) => {
  const t = [...errors.slice(-5), ...output.slice(-5)];
  return t.length ? `\nIts last output:\n${t.join("\n")}` : "";
};

async function made(engine: NativeEngine, cwd: string, bridge: Bridge, proc: ChildProcess | undefined, hello: any, output: string[], errors: string[]): Promise<NativeGame> {
  return {
    engine, cwd, bridge, proc, output, errors, version: String(hello.version ?? ""), describe: hello.describe ?? {}, hasGame: !!hello.game,
    renderer: String(hello.renderer ?? ""), size: (hello.size ?? [0, 0]) as [number, number],
    async close() {
      if (proc && proc.exitCode === null) {
        await bridge.call("quit", {}, 2_000).catch(() => {});
        const exited = new Promise(ok => proc.once("exit", ok));
        await Promise.race([exited, new Promise(ok => setTimeout(ok, 3_000))]);
        if (proc.exitCode === null) proc.kill();
      }
      bridge.close();
    }
  };
}

/** The engine's new errors and log lines (from its output and its bridge), taken once. */
async function drain(g: NativeGame): Promise<{ errors: string[]; logs: string[] }> {
  const fromBridge = await g.bridge.call<{ errors: string[]; lines: string[] }>("logs", {}, 10_000).catch(() => ({ errors: [], lines: [] }));
  const errors = uniq([...g.errors.splice(0), ...fromBridge.errors]), logs = uniq([...g.output.splice(0), ...fromBridge.lines]).filter(l => !READY.test(l));
  return { errors, logs: logs.slice(-5) };
}
const uniq = (a: string[]) => [...new Set(a.map(s => s.slice(0, 300)))];

export const observeNative = async (g: NativeGame) => (await g.bridge.call<{ state: unknown }>("observe")).state;

type NStep = Record<string, any>;
const NATIVE_STEPS = "key, wait, state, action and until";

/** Plays steps on the bridge: a key held for its frames (or pressed / released with `down`), `wait`, `state`, `action`
    (the game's act(), or for Godot an Input Map action) and `until`. Each step advances its `frames` (default 1). */
export async function playNative(g: NativeGame, steps: NStep[]): Promise<{ before: unknown; after: unknown; frames: number; untilMissed?: string }> {
  if (!Array.isArray(steps)) throw new Error("steps must be a list, as [{ key: \"ArrowRight\", frames: 30 }]");
  // validate every step before touching the engine bridge so invalid steps neither half-play nor spend a round-trip
  for (const [i, s] of steps.entries()) {
    const n = s.frames === undefined ? 1 : Number(s.frames);
    if (!Number.isInteger(n) || n < 0) throw new Error(`step ${i}: frames is a whole number of frames, 0 or more`);
    if (typeof s.key === "string") keyName(g.engine, s.key);
    else if ("until" in s) predicates(s.until, "until");
    else if (!("wait" in s || "action" in s || "state" in s))
      throw new Error(`step ${i}: ${NAME[g.engine]} games take ${NATIVE_STEPS} steps; mouse, touch, pad, scroll, resize, clock and control steps need a browser page`);
  }
  const before = await observeNative(g);
  let frames = 0, untilMissed: string | undefined;
  const step = async (n: number) => { if (n > 0) { await g.bridge.call("step", { frames: n }, 60_000 + n * 50); frames += n; } };
  for (const [i, s] of steps.entries()) {
    const n = s.frames === undefined ? 1 : Number(s.frames);
    if (typeof s.key === "string") {
      const name = keyName(g.engine, s.key);
      if (s.down === undefined) { await g.bridge.call("key", { name, down: true }); await step(Math.max(1, n)); await g.bridge.call("key", { name, down: false }); await step(1); }
      else { await g.bridge.call("key", { name, down: !!s.down }); await step(n); }
    } else if ("wait" in s) await step(Number(s.wait));
    else if ("action" in s) { const { frames: _, ...input } = s; await g.bridge.call("act", { input }); await step(n); }
    else if ("state" in s) { await g.bridge.call("set_state", { state: s.state }); await step(n); }
    else if ("until" in s) {
      const preds = predicates(s.until, "until"), max = Number(s.max ?? 600);
      let ok = false;
      for (let k = 0; k <= max; k++) { if (verdicts(preds, await observeNative(g)).every(v => v.ok)) { ok = true; break; } if (k < max) await step(1); }
      if (!ok) untilMissed = `until ${JSON.stringify(s.until)} did not hold within ${max} frames`;
    }
  }
  return { before, after: await observeNative(g), frames, untilMissed };
}

/** Each changed leaf path between two states, as "a.b: 1 → 2", up to 8. */
export function changes(a: unknown, b: unknown, at = "", out: string[] = []): string[] {
  if (out.length >= 8) return out;
  if (a && b && typeof a === "object" && typeof b === "object" && Array.isArray(a) === Array.isArray(b)) {
    for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) changes((a as any)[k], (b as any)[k], at ? `${at}.${k}` : k, out);
  } else if (!isDeepStrictEqual(a, b)) out.push(`${at || "state"}: ${JSON.stringify(a)} → ${JSON.stringify(b)}`);
  return out;
}

const expectLines = (expect: unknown, state: unknown) => {
  const vs = verdicts(predicates(expect), state);
  return { ok: vs.every(v => v.ok), text: `Expect: ${vs.map(v => `${v.path} ${v.ok ? "✓" : `✗ ${JSON.stringify(v.got)}, wanted ${v.want}`}`).join(" · ")}` };
};

export type NativeResult = { text: string; image?: { data: string; mimeType: string }; failed?: boolean };

export async function nativeOpenText(g: NativeGame, wrote: string[], reused: boolean): Promise<string> {
  const { errors } = await drain(g);
  return [
    `Opened ${NAME[g.engine]} ${g.version} project ${g.cwd}${reused ? " in the running editor's bridge" : ""}, paused at frame 0 on a fixed 60 Hz clock.`,
    g.renderer && `Renderer: ${g.renderer}.`,
    wrote.length ? `Wrote ${wrote.join(", ")} (the paprika3d bridge, dormant unless paprika3d starts the game).` : "",
    g.hasGame ? `describe(): ${JSON.stringify(g.describe)}` : `No game contract: observe() lists named nodes' positions. Add a node in group "paprika_game" with describe(), observe(), act(input) and set_state(partial) to read and set the game's own state.`,
    errors.length ? `Errors so far:\n${errors.slice(0, 10).join("\n")}` : "",
    EDIT[g.engine],
    `Next: \`look\` to see it, then \`interact\` (${NATIVE_STEPS} steps) for each interaction.`
  ].filter(Boolean).join("\n");
}

const TOOLS = new Set(["observe", "interact", "look", "eval", "test", "invariants", "perf"]);
/** Whether a tool runs on an engine game; the others need a browser page. */
export const nativeTool = (name: string) => TOOLS.has(name);

/** Runs one of paprika's tools on the open engine game. */
export async function runNative(name: string, g: NativeGame, a: Record<string, any>): Promise<NativeResult> {
  if (name === "observe") {
    const state = await observeNative(g), { errors, logs } = await drain(g), changed = g.last === undefined ? [] : changes(g.last, state);
    g.last = state;
    return { text: JSON.stringify({ state, ...changed.length && { changed }, ...errors.length && { errors }, ...logs.length && { logs } }) };
  }
  if (name === "interact") {
    if (a.save !== undefined && (typeof a.save !== "string" || !/^[\w-]{1,64}$/.test(a.save))) throw new Error('save: a name of letters, digits, - or _, as "pickup"');
    if (a.save !== undefined && a.expect === undefined) throw new Error("a saved check needs `expect`, or it passes whatever happens: add expect: { path: value } for what this play must reach");
    const steps = (a.steps ?? []) as NStep[];
    const seen = a.save !== undefined ? savedCheck(g.cwd, a.save) : undefined;
    let restarted = "";
    if (a.save !== undefined) {
      await g.bridge.call("reload", {}, 60_000);
      restarted = "Played from a fresh reload at frame 0, as `test` reruns a saved check.\n";
      const lead = savedPlay(steps).state;
      if (Object.keys(lead).length) await g.bridge.call("set_state", { state: lead });
    }
    const played = a.save !== undefined ? savedPlay(steps) : { actions: steps };
    const r = await playNative(g, played.actions);
    const { errors, logs } = await drain(g);
    g.last = r.after;
    const changed = changes(r.before, r.after);
    const lines = [restarted + JSON.stringify({ frames: r.frames, state: r.after, ...changed.length && { changed }, ...errors.length && { errors }, ...logs.length && { logs } })];
    if (!changed.length) lines.push(`Nothing in observe() changed over ${r.frames} frames.`);
    if (r.untilMissed) lines.push(r.untilMissed);
    let ok = true;
    if (a.expect !== undefined) { const e = expectLines(a.expect, r.after); ok = e.ok; lines.push(e.text); }
    if (a.save !== undefined) {
      if (!ok) lines.push("Not saved: an Expect entry failed, and a saved check must pass when it is saved.");
      else {
        const n = await saveTest(g.cwd, a.save, steps, predicates(a.expect), undefined, undefined, seen);
        lines.push(`${seen ? "Replaced" : "Saved"} check "${a.save}" in ${join(g.cwd, "game-tests.json")} (${n === 1 ? "1 check" : `${n} checks`} now); \`test\` reruns them all, each from a fresh reload.`);
      }
    }
    const res: NativeResult = { text: lines.join("\n"), failed: !ok || !!r.untilMissed };
    if (a.look) { const l = await runNative("look", g, {}); res.text += `\n${l.text}`; res.image = l.image; }
    return res;
  }
  if (name === "look") {
    const shot = await g.bridge.call<{ width: number; height: number; png: string; frame: number }>("capture", {}, 60_000);
    const scene = await g.bridge.call<{ items: { name: string; type: string; where: string; size?: number }[]; camera?: string }>("scene").catch(() => ({ items: [] as { name: string; type: string; where: string }[], camera: undefined }));
    const unseen = scene.items.filter(i => i.where && i.where !== "hidden");
    const { errors } = await drain(g);
    const text = [
      `${NAME[g.engine]} frame ${shot.frame}, ${shot.width} × ${shot.height}; ${scene.items.length} drawn node${scene.items.length === 1 ? "" : "s"}${scene.camera ? `, ${scene.camera} camera` : ""}.`,
      unseen.length ? `Not in view: ${unseen.slice(0, 12).map(i => `${i.name} (${i.where})`).join(", ")}` : "",
      errors.length ? `Errors: ${errors.slice(0, 5).join("; ")}` : ""
    ].filter(Boolean).join("\n");
    return { text, image: { data: shot.png, mimeType: "image/png" } };
  }
  if (name === "eval") {
    if (typeof a.code !== "string" || !a.code.trim()) throw new Error("code: an expression to evaluate in the engine");
    const v = await g.bridge.call("eval", { code: a.code });
    return { text: JSON.stringify(v) ?? "null" };
  }
  if (name === "perf") {
    const frames = Math.max(1, Math.min(3600, Number(a.frames ?? 120)));
    const p = await g.bridge.call<Record<string, number>>("perf", { frames }, 120_000 + frames * 100);
    const f = (k: string, d = 2) => typeof p[k] === "number" ? p[k]!.toFixed(d) : "?";
    return { text: `${NAME[g.engine]} over ${p.frames ?? frames} frames: process ${f("process_ms")} ms a frame (worst ${f("worst_process_ms")} ms), physics ${f("physics_ms")} ms, wall ${f("wall_ms_per_frame")} ms; ${f("draw_calls", 0)} draw calls, ${f("primitives", 0)} primitives, ${f("objects", 0)} objects, ${f("nodes", 0)} nodes, ${f("video_mb", 1)} MB video memory. The frame time is this machine's, at a fixed 60 Hz step.` };
  }
  if (name === "test") return testNative(g, a.only === undefined ? undefined : [a.only].flat().map(String));
  if (name === "invariants") return invariantsNative(g);
  throw new Error(`${name} needs a browser page; the open game is ${NAME[g.engine]}`);
}

/** Reruns game-tests.json's checks, each from a fresh reload with its state set, as `test` does a page's. */
export async function testNative(g: NativeGame, only?: string[]): Promise<NativeResult> {
  const file = join(g.cwd, "game-tests.json");
  if (!existsSync(file)) return { text: "No game-tests.json here: save a check with `interact`'s `save` and `expect` first." };
  const all = (JSON.parse(readFileSync(file, "utf8")).keypoints ?? []) as Keypoint[];
  const ks = only ? all.filter(k => only.includes(k.id)) : all;
  const lines: string[] = [];
  let passed = 0;
  for (const k of ks) {
    try {
      await g.bridge.call("reload", {}, 60_000);
      if (Object.keys(k.state ?? {}).length) await g.bridge.call("set_state", { state: k.state });
      const r = await playNative(g, k.actions as NStep[]);
      if (k.frames) await g.bridge.call("step", { frames: k.frames });
      const state = k.frames ? await observeNative(g) : r.after, vs = verdicts(k.expect, state), bad = vs.filter(v => !v.ok);
      const { errors } = await drain(g);
      if (!bad.length && !r.untilMissed) { passed++; lines.push(`✓ ${k.id}`); }
      else lines.push(`✗ ${k.id} — ${[...bad.map(v => `${v.path} is ${JSON.stringify(v.got)}, wanted ${v.want}`), r.untilMissed ?? ""].filter(Boolean).join("; ")}${errors.length ? `; errors: ${errors.slice(0, 3).join("; ")}` : ""}`);
    } catch (e) { lines.push(`✗ ${k.id} — threw: ${(e as Error).message.split("\n")[0]}`); }
  }
  lines.push(`${passed} of ${ks.length} checks passed`);
  return { text: lines.join("\n"), failed: passed < ks.length };
}

/** The scripted play invariants runs: each arrow and Space held, then a wait. */
export const PLAY: NStep[] = [{ key: "ArrowRight", frames: 20 }, { key: "ArrowUp", frames: 10 }, { key: "ArrowLeft", frames: 20 }, { key: "Space", frames: 5 }, { key: "ArrowDown", frames: 10 }, { wait: 30 }];

/** The page harness's invariants on an engine game: the contract, plain JSON, the setState round trip, inputs change
    the state, no errors, and the same inputs give the same state after a reload. */
export async function invariantsNative(g: NativeGame): Promise<NativeResult> {
  const start = Date.now(), lines: [string, string][] = [];
  const run = async (name: string, fn: () => Promise<string>) => { try { lines.push([name, await fn()]); } catch (e) { lines.push([name, `threw: ${(e as Error).message.split("\n")[0]}`]); } };
  await g.bridge.call("reload", {}, 60_000);
  await drain(g);
  const hello = await g.bridge.call("hello");
  lines.push(["the game has describe, observe, act and set_state", hello.game ? "" : `no game contract: add a node in group "paprika_game" with describe(), observe(), act(input) and set_state(partial)`]);
  if (hello.game) {
    await run("observe() is plain JSON", async () => ((await g.bridge.call<string[]>("plain")) ?? []).join("; "));
    await run("set_state(observe()) leaves observe() unchanged", async () => {
      const s = await observeNative(g);
      await g.bridge.call("set_state", { state: s });
      const after = await observeNative(g);
      return isDeepStrictEqual(after, s) ? "" : `observe() changed at ${changes(s, after).join(", ")}: set_state ignores or alters them`;
    });
    await g.bridge.call("reload", {}, 60_000);
    const first = await playNative(g, PLAY).catch(e => ({ error: (e as Error).message }) as const);
    if ("error" in first) lines.push(["the scripted play runs", first.error]);
    else {
      const { errors } = await drain(g);
      lines.push(["inputs change the state", isDeepStrictEqual(first.before, first.after) ? `observe() after ${PLAY.length} key steps equals frame 0` : ""]);
      lines.push(["no errors while loading and playing", errors.slice(0, 3).join("; ")]);
      await run("the same inputs give the same state", async () => {
        await g.bridge.call("reload", {}, 60_000);
        const again = await playNative(g, PLAY);
        return isDeepStrictEqual(again.after, first.after) ? "" : `a replay differs at ${changes(first.after, again.after).join(", ")}: use the engine's seeded random and the frame's delta, never wall-clock time`;
      });
    }
  }
  const passed = lines.filter(([, why]) => !why).length;
  return { failed: passed < lines.length, text: [...lines.map(([n, why]) => (why ? `✗ ${n} — ${why}` : `✓ ${n}`)), `${passed} of ${lines.length} invariants passed in ${((Date.now() - start) / 1000).toFixed(1)} s`].join("\n") };
}
