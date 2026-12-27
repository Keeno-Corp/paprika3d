// Browser control: open a game in Chrome with the harness's clock and three.js hook, and own its page.
// The game is served (a dev command's URL, a static server over a file or folder, or a given URL),
// opened in puppeteer-core with the installed Chrome, and paused on virtual time before any of its
// scripts run (inject/clock.js), so every later operation decides when frames happen.
// Every operation on the page goes through Game.queue, so nothing interleaves.
// After the clock is installed, never use page.waitForFunction: its polling runs on the faked
// requestAnimationFrame and setInterval. Poll from the server with page.evaluate and a server-side sleep instead.
// __clock.step(n) returns a promise: make it the evaluated expression's value (page.evaluate awaits it) or await it in an
// async function; only its first frame runs before it returns.
import { createReadStream, readFileSync, readdirSync, realpathSync, mkdirSync, rmSync, statSync, existsSync, type Dirent } from "node:fs";
import { join, resolve, relative, isAbsolute, dirname, extname, posix, win32 } from "node:path";
import { cpus, homedir, loadavg, userInfo } from "node:os";
import { randomBytes } from "node:crypto";
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { once } from "node:events";
import { AsyncLocalStorage } from "node:async_hooks";
import type { Browser, BrowserContext, ConsoleMessage, KeyInput, MouseButton, Page } from "puppeteer-core";
import type { Step } from "./input.ts";
import { harnessDir } from "./state.ts";
import { VIEWPORT } from "./contract.ts";
import { SOFTWARE_GL } from "./budgets.ts";
import { isEnterprise } from "./enterprise.ts";
import type { EngineName, Rack } from "./engines.ts";
import type { OpenWhy } from "./public-usage.ts";

/** Chrome: PAPRIKA3D_CHROME as given, else the first found of the platform's install, one on PATH, and the newest in
 *  Playwright's or Puppeteer's cache (a tester's agent took a sudo detour for /usr/bin/google-chrome with Playwright's
 *  Chromium installed, 2026-10-20), then on Windows Edge, which is Chromium and on nearly every machine there; with none,
 *  the platform's path, so the error names it (Windows read the macOS path). */
export function findChrome(platform: NodeJS.Platform = process.platform, env: NodeJS.ProcessEnv = process.env, exists: (p: string) => boolean = existsSync): string {
  if (env.PAPRIKA3D_CHROME) return env.PAPRIKA3D_CHROME;
  const win = platform === "win32", path = win ? win32 : posix;
  const fallback = win ? "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" : platform === "linux" ? "/usr/bin/google-chrome" : "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const names = new Set(["chrome", "chrome.exe", "Chromium", "Google Chrome for Testing"]), home = homedir();
  // the first executable under a cache, folder names sorted descending so a later version comes first
  const newest = (d: string, depth = 0): string | undefined => {
    let list: Dirent[]; try { list = readdirSync(d, { withFileTypes: true }).sort((a, b) => b.name.localeCompare(a.name)); } catch { return; }
    for (const e of list) {
      const p = path.join(d, e.name);
      if (e.isFile() && names.has(e.name)) return p;
      if (e.isDirectory() && depth < 6) { const f = newest(p, depth + 1); if (f) return f; }
    }
  };
  const under = (dirs: (string | undefined)[], rest: string) => dirs.filter((d): d is string => !!d).map(d => path.join(d, rest));
  const onPath = (bins: string[]) => bins.flatMap(n => (env.PATH ?? "").split(path.delimiter).filter(Boolean).map(d => path.join(d, n)));
  const { ProgramFiles: files, "ProgramFiles(x86)": files86, LOCALAPPDATA: local } = env;
  const installs = win ? [fallback, ...under([files, files86, local], "Google\\Chrome\\Application\\chrome.exe"), ...under([files, local], "Chromium\\Application\\chrome.exe")] : [fallback];
  const caches = win ? under([home], ".cache/puppeteer/chrome").concat(under([local], "ms-playwright")) : under([home], ".cache/ms-playwright").concat(under([home], "Library/Caches/ms-playwright"), under([home], ".cache/puppeteer/chrome"));
  const edge = win ? [...under([files86, files], "Microsoft\\Edge\\Application\\msedge.exe"), ...onPath(["msedge.exe"])] : [];
  return [...installs, ...onPath(win ? ["chrome.exe", "chromium.exe"] : ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"])].find(exists)
    ?? caches.map(d => newest(d)).find(Boolean)
    ?? edge.find(exists)
    ?? fallback;
}
export const CHROME = findChrome();

const extraChromeArgs = (env: NodeJS.ProcessEnv = process.env): string[] =>
  (env.PAPRIKA3D_CHROME_ARGS ?? "").split(/\s+/).filter(Boolean);

/** Linux Chrome launch flags. Default (PAPRIKA3D_GPU !== "1") preserves the AA-3D container behavior (--no-sandbox +
 *  SwiftShader fallback when /dev/dri is absent, #268). Opt-in hardware GPU mode (PAPRIKA3D_GPU=1) enables real-GPU
 *  ANGLE Vulkan/EGL flags, keeps Chrome's sandbox enabled unless PAPRIKA3D_CHROME_NO_SANDBOX=1, omits SwiftShader,
 *  and appends any PAPRIKA3D_CHROME_ARGS overrides. */
export function linuxChromeArgs(env: NodeJS.ProcessEnv = process.env, hasDri: boolean = existsSync("/dev/dri")): string[] {
  const extra = extraChromeArgs(env);
  if (env.PAPRIKA3D_GPU === "1") {
    const angle = env.PAPRIKA3D_GPU_ANGLE === "egl" ? "egl" : "vulkan";
    return [
      ...(env.PAPRIKA3D_CHROME_NO_SANDBOX === "1" ? ["--no-sandbox"] : []),
      "--use-gl=angle",
      `--use-angle=${angle}`,
      ...(angle === "vulkan" ? ["--enable-features=Vulkan"] : []),
      "--ignore-gpu-blocklist",
      ...extra,
    ];
  }
  // Linux container default: no user namespaces for Chrome's sandbox, and without /dev/dri WebGPU runs on SwiftShader
  // Vulkan compositing so a WebGPURenderer page can present its swap chain (#268).
  return [
    "--no-sandbox",
    "--enable-unsafe-swiftshader",
    ...(hasDri ? [] : ["--enable-unsafe-webgpu", "--enable-features=Vulkan", "--use-vulkan=swiftshader", "--use-angle=swiftshader"]),
    ...extra,
  ];
}

/** Full Chrome launch flags for the given platform and environment. */
export function chromeArgs(platform: NodeJS.Platform = process.platform, env: NodeJS.ProcessEnv = process.env, hasDri?: boolean): string[] {
  const base = [`--window-size=${VIEWPORT.width},${VIEWPORT.height}`, "--disable-frame-rate-limit"];
  if (platform === "linux") return [...base, ...linuxChromeArgs(env, hasDri ?? existsSync("/dev/dri"))];
  if (platform === "win32" && env.PAPRIKA3D_GPU !== "1") return [...base, "--enable-unsafe-swiftshader", ...extraChromeArgs(env)];
  return [...base, ...extraChromeArgs(env)];
}

export const CHROME_ARGS = chromeArgs();

/** Environment passed to Chrome: on Windows, Chrome 136+ refuses `--remote-debugging-pipe` with "DevTools remote
 *  debugging requires a non-default data directory" when USERPROFILE is overridden to a temp/sandbox folder (such as in
 *  isolated tests or sandboxed shells), even with Puppeteer's temporary `--user-data-dir`. Restoring USERPROFILE (and
 *  HOME when it mirrored the override) to the OS profile directory in Chrome's child env alone lets Chrome start while
 *  paprika3d itself still honors process.env.USERPROFILE/HOME for state, consent and telemetry. */
export function chromeEnv(
  platform: NodeJS.Platform = process.platform,
  env: NodeJS.ProcessEnv = process.env,
  realHome: string = (() => { try { return userInfo().homedir; } catch { return ""; } })(),
): NodeJS.ProcessEnv {
  if (platform !== "win32" || !realHome) return env;
  const userProfile = env.USERPROFILE;
  if (!userProfile || userProfile.toLowerCase() === realHome.toLowerCase()) return env;
  const next: NodeJS.ProcessEnv = { ...env, USERPROFILE: realHome };
  if (env.HOME && env.HOME.toLowerCase() === userProfile.toLowerCase()) next.HOME = realHome;
  return next;
}

/** Whether Chrome launch flags explicitly force a software renderer (SwiftShader / llvmpipe). */
export function hasSoftwareLaunchFlag(args: readonly string[]): boolean {
  return args.some(a => /^--use-(?:angle|vulkan|gl)=(?:swiftshader|angle-swiftshader|llvmpipe)$/i.test(a));
}

/** Explicit Puppeteer protocolTimeout aligned with the active silence bound and scaled higher for software renderers. */
export function chromeProtocolTimeout(args: readonly string[], env: NodeJS.ProcessEnv = process.env): number {
  const explicit = Number(env.PAPRIKA3D_PROTOCOL_TIMEOUT_MS);
  if (Number.isFinite(explicit) && explicit > 0) return explicit;
  const bound = Number(env.PAPRIKA3D_BOUND_MS) || 30_000;
  const software = hasSoftwareLaunchFlag(args);
  return Math.max(software ? 360_000 : 180_000, bound * (software ? 12 : 6));
}

/** Raised by a tool when it stops cleanly on a cooperative AbortSignal without abandoning the page. */
export class CooperativeAbort extends Error {
  readonly reason: string;
  constructor(message: string, reason = "aborted") {
    super(message);
    this.name = "CooperativeAbort";
    this.reason = reason;
  }
}

const UNIDENTIFIED_GPU = /^(?:unknown|none|null|undefined|n\/a|nothing|webkit\s+webgl|mozilla|opengl(?:\s+es)?|webgl(?:\s*2)?)$/i;

/** Whether a WebGL/WebGPU renderer string positively identifies a hardware GPU. Rejects software renderers, empty or
 *  whitespace strings, masked placeholders, and "unknown"/"fallback" values so an empty GPU string (where
 *  SOFTWARE_GL.test("") is false) can never pass as a real GPU. */
export function hasPositiveGpuRenderer(renderer: string | undefined, software = false): boolean {
  if (software || typeof renderer !== "string") return false;
  const trimmed = renderer.trim();
  if (!trimmed) return false;
  if (SOFTWARE_GL.test(trimmed)) return false;
  if (UNIDENTIFIED_GPU.test(trimmed) || /\b(unknown|fallback)\b/i.test(trimmed)) return false;
  return true;
}

/** The page as the tools use it: the puppeteer Page members they call, so Chrome's page is one as it is, and Firefox's
    (engines.ts asPage) is puppeteer's own with BiDi's few differences covered. tsc flags a tool that starts using a member
    outside this list; add it here, and to asPage when Firefox answers it differently. browser() is only asked whether the browser is still connected. */
export type HarnessPage = Pick<Page, "evaluate" | "evaluateOnNewDocument" | "removeScriptToEvaluateOnNewDocument" | "goto" | "reload"
  | "url" | "isClosed" | "on" | "off" | "once" | "keyboard" | "mouse" | "touchscreen" | "screenshot" | "setViewport"
  | "viewport" | "emulateMediaFeatures" | "setCacheEnabled" | "createCDPSession" | "metrics" | "workers"> & { browser(): { readonly connected: boolean } };

const INJECT = ["devtools.js", "geometry.js", "clock.js", "network.js"].map(f => readFileSync(join(import.meta.dirname, "inject", f), "utf8")).join("\n");

/** Each distinct message once, with a (×N) count when repeated, at most n: a game logging one error a frame fills no
    reply and pushes no later error out. First-seen order keeps the first n; `last` orders by last occurrence and keeps
    the newest n. */
export function uniq(l: string[], n: number, last = false): string[] {
  const c = new Map<string, number>();
  for (const e of l) { const k = (c.get(e) ?? 0) + 1; if (last) c.delete(e); c.set(e, k); }
  const s = [...c];
  return (last ? s.slice(-n) : s.slice(0, n)).map(([e, k]) => k > 1 ? `${e} (×${k})` : e);
}

/** Waits for the errors a WebGPU frame raises after it ends: a failed shader or pipeline is reported a GPU round trip
    later (popErrorScope, then three's getCompilationInfo lines), so they landed between calls, where only observe
    counted them. A page with no WebGPU device returns at once. */
export const gpuSettled = (page: HarnessPage) => page.evaluate(`(async () => { const h = window.__harness, d = (h?.renderers ?? []).map(r => r.backend?.isWebGPUBackend && r.backend.device).filter(Boolean);
  if (!d.length) return; await Promise.all(d.map(d => d.queue.onSubmittedWorkDone())); for (let i = 0; i < 3; i++) await __clock.realTick(); })()`).catch(() => {});

/** URLs the harness itself asks a page to load (look's probe of the project's three, `threeUrl`): a page that refuses
    one (a CSP, a remote origin's loopback rule) logs it, and that is not the game's error. */
export const harnessLoads = new Set<string>();
export const NOT_GAME = /\/(node_modules|runtime\/dist)\/|\/(three|three\.module|three\.core|three-runtime|geo)\.js$/;
/** " (file:line:col)" of a thrown error's first stack frame in the game's own files on the page's origin (not three.js,
    the harness's runtime or geo, or node_modules; query dropped), so the agent opens the line instead of grepping. "" when none. */
function gameFrame(stack: string, pageUrl: string): string {
  let origin: string;
  try { origin = new URL(pageUrl).origin; } catch { return ""; }
  for (const m of stack.matchAll(/^\s+at (?:.*\()?(https?:\/\/\S+?):(\d+):(\d+)\)?$/gm)) {
    const path = m[1]!.replace(/[?#].*/, "");
    // a folder URL is its index.html (serveStatic): a page opened at its project's root read " (:113:11)"
    if (path.startsWith(origin + "/") && !NOT_GAME.test(path.slice(origin.length))) return ` (${path.slice(origin.length + 1).replace(/(^|\/)$/, "$1index.html")}:${m[2]}:${m[3]})`;
  }
  return "";
}

/** Collects the console log/warn/info lines the page prints from now on; the returned function stops and gives them, at
    most 5 distinct (uniq), the newest with `last`. The page's own listener disposes each message's args (tips #12); this
    one reads only type and text. Software GL's "[.WebGL-…] GPU stall due to ReadPixels" is the driver's, not the game's. */
export function printedLines(page: HarnessPage, last = false): () => string[] {
  const printed: string[] = [];
  const on = (m: ConsoleMessage) => {
    if (["log", "warn", "info"].includes(m.type()) && !m.text().startsWith("[.WebGL")) printed.push(`${m.type()}: ${m.text().slice(0, 300)}`);
  };
  page.on("console", on);
  return () => { page.off("console", on); return uniq(printed, 5, last); };
}

/** What the page reads from window.__harnessConfig before its own scripts run. */
export interface HarnessConfig { seed: number; runtime: { switches: Record<string, unknown> }; paused: boolean;
  /** WebGL runs on a software renderer: the clock ends every frame with a GPU sync (#25). Set by openGame once it knows. */
  software?: boolean }

export interface OpenOptions {
  /** An http(s) URL, or a file or folder to serve (relative to cwd); with `command`, the path, query and hash to open on its server. */
  url?: string;
  /** A dev-server command run in cwd; the game is the first localhost URL it prints, at `url`'s path when given. */
  command?: string;
  cwd: string;
  /** Show a Chrome window instead of running headless. */
  window?: boolean;
  viewport?: { width: number; height: number; deviceScaleFactor?: number };
  /** prefers-reduced-motion: reduce, until the next open. */
  reducedMotion?: boolean;
  /** A phone's user agent, touch points and coarse pointer, until the next open (Chrome only: engines.ts refuse()). */
  device?: "phone";
  config?: Partial<HarnessConfig>;
  /** A running headless Chrome (launchChrome()) to open the game in, in a browser context of its own that close() closes,
      leaving Chrome up for the next game: a launch and a close are ~0.4 s of every `open`. Ignored with `window`. */
  browser?: Browser | Promise<Browser>;
  /** The engine the page runs in: firefox through engines.ts's rack(), a browser of the game's own, with no CDP (no idle freeze) and `browser` ignored. Left out, Chrome, and only when Chrome is not there
      (launchChrome's "No Chrome at"), the engine engines.ts's fallback() picks; chromium given is Chrome or the error. */
  engine?: "chromium" | EngineName;
}

/** Starts the headless Chrome (or a window) games open in; `args` are added to CHROME_ARGS (the web 3D scorer's offline host rules). */
export function launchChrome({ window = false, viewport = VIEWPORT, args = [] }: { window?: boolean; viewport?: OpenOptions["viewport"]; args?: string[] } = {}): Promise<Browser> {
  if (!existsSync(CHROME)) return Promise.reject(new Error(`No Chrome at ${CHROME}${process.env.PAPRIKA3D_CHROME ? "" : " and none on PATH or in Playwright's or Puppeteer's cache"}: set PAPRIKA3D_CHROME to the path of Chrome or Chromium.`));
  launching++;
  // Headless, nobody hears it, and a muted Chrome still opens the speakers: macOS keeps that stream after the kill, and fifty of
  // them hold coreaudiod at two cores. Web Audio and media run on as before.
  const fullArgs = [...chromeArgs(), ...(window ? [] : ["--disable-audio-output"]), ...args, `${OWNER}${process.pid}`];
  return import("puppeteer-core").then(({ default: puppeteer }) => puppeteer.launch({
    executablePath: CHROME,
    headless: !window,
    defaultViewport: viewport,
    args: fullArgs,
    env: chromeEnv(),
    protocolTimeout: chromeProtocolTimeout(fullArgs),
    // over a pipe rather than a port, Chrome exits when the pipe closes, so it dies with its owner even on SIGKILL
    // (Claude Code kills a slow MCP server; a port-mode Chrome then ran on at 53% CPU for hours)
    pipe: true,
    handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false, // only the owner's close() ends Chrome, after the queue drains
  })).catch(e => { throw new Error(`Chrome launch failed (${CHROME}): ${e.message}`, { cause: e }); })
    .then(b => {
      launched.push(b.process());
      const pid = b.process()?.pid;
      if (pid) {
        live.add(pid);
        // a Chrome let go of (a relaunch after it stopped answering, a lost pipe) must not run on: kill its whole group
        b.once("disconnected", () => { live.delete(pid); killGroup(pid); });
      }
      return b;
    }).finally(() => { launching--; }).then(b => {
      reapChromes(); // each launch sweeps strays: launches are rare, so the tool calls between them pay nothing
      return b;
    });
}
/** Chrome switch naming the process that launched it. Chrome ignores a switch it does not know; reapChromes() reads it. */
export const OWNER = "--paprika3d-owner=";
/** Pids of the Chromes this process launched and still holds, and how many launches are under way: a Chrome mid-launch
    is in no set yet, so while one is, a sweep leaves this process's own Chromes alone. */
const live = new Set<number>();
let launching = 0;
/** SIGKILLs a Chrome and its helpers: puppeteer launches it detached, so its pid is its process group's. */
function killGroup(pid: number): void {
  try { process.kill(-pid, "SIGKILL"); } catch { try { process.kill(pid, "SIGKILL"); } catch {} }
}
const alive = (pid: number) => { try { process.kill(pid, 0); return true; } catch (e) { return (e as NodeJS.ErrnoException).code === "EPERM"; } };
/** The Chromes to kill in a `ps -axo pid=,command=` listing: those a paprika3d process launched (OWNER) whose owner is gone,
    or whose owner is this process but which it no longer holds. Each held 0.5-3 GB; a laptop gathered 8 (2026-11-17). */
export function strayChromes(ps: string, self: number, held: Set<number> | null, isAlive: (pid: number) => boolean): number[] {
  const out: number[] = [];
  for (const line of ps.split("\n")) {
    const m = line.match(/^\s*(\d+)\s.*?--paprika3d-owner=(\d+)(?:\s|$)/);
    if (!m || / --type=/.test(line)) continue; // the browser process alone carries the switch; a helper never matches
    const pid = Number(m[1]), owner = Number(m[2]);
    if (owner === self ? held && !held.has(pid) : !isAlive(owner)) out.push(pid);
  }
  return out;
}
/** Kills paprika3d's stray headless Chromes (strayChromes), in the background; resolves with how many. No-op on Windows.
    With `strict`, a process list that could not be read (Windows included) rejects instead of resolving 0, for a caller
    that must tell "no strays" from "not looked". */
export function reapChromes(strict = false): Promise<number> {
  const unread = "the process list could not be read";
  if (process.platform === "win32") return strict ? Promise.reject(new Error(unread)) : Promise.resolve(0);
  return new Promise((done, fail) => {
    const blind = () => strict ? fail(new Error(unread)) : done(0);
    try {
      execFile("ps", ["-axo", "pid=,command="], { maxBuffer: 64 << 20 }, (err, ps) => {
        if (err) return blind();
        const stray = strayChromes(ps, process.pid, launching ? null : live, alive);
        stray.forEach(killGroup);
        done(stray.length);
      });
    } catch { blind(); }
  });
}
/** Every Chrome process launched, never let go: under Bun (1.3.10) garbage collecting an exited Chrome's ChildProcess closes
    its pipe fds again, by then a later Chrome's DevTools pipe, so that Chrome exits and puppeteer waits forever (#28).
    shortcut: one small object per launch kept for good, drop it once Bun closes a child's extra stdio fds only once. */
const launched: unknown[] = [];

/** Kills a Chrome whose page stopped answering and waits (5 s at most) until puppeteer sees it gone, so the next call
    reopens the game before it runs instead of failing on the closed target. */
export async function stopChrome(b: Browser): Promise<void> {
  if (!b.connected) return;
  const gone = new Promise(r => b.once("disconnected", r));
  b.process()?.kill("SIGKILL");
  await Promise.race([gone, sleep(5_000)]);
}

const versions = new WeakMap<Browser, Promise<string>>();
/** Chrome's version ("155.0.8059.80"), asked once per launch: a shared Chrome serves many opens. */
const chromeVersion = (b: Browser) => versions.get(b) ?? (versions.set(b, b.version().then(v => v.replace(/^\D*\//, ""), () => "")), versions.get(b)!);

/** Active game slots sharing a Chrome Browser, so abandoning one slot checks healthy siblings before killing Chrome. */
const browserSlots = new WeakMap<Browser, Set<{ page: HarnessPage; alive: () => Promise<boolean> }>>();
/** Cached pre-navigation software-renderer probe per Browser launch via CDP SystemInfo.getInfo. */
const browserSoftware = new WeakMap<Browser, Promise<boolean>>();
async function detectSoftwareBeforeGoto(b: Browser | undefined, args: readonly string[]): Promise<boolean> {
  if (hasSoftwareLaunchFlag(args)) return true;
  if (!b) return false;
  const cached = browserSoftware.get(b);
  if (cached) return cached;
  const probe = (async () => {
    try {
      const client = await b.target().createCDPSession();
      try {
        const info = await Promise.race([
          client.send("SystemInfo.getInfo") as Promise<{ gpu?: { devices?: { vendorString?: string; deviceString?: string }[]; auxAttributes?: Record<string, unknown> } }>,
          sleep(1_000).then(() => null),
        ]);
        if (!info?.gpu) return false;
        const glRenderer = String(info.gpu.auxAttributes?.glRenderer ?? "");
        if (glRenderer && SOFTWARE_GL.test(glRenderer)) return true;
        const devices = info.gpu.devices ?? [];
        if (devices.length && devices.every(d => SOFTWARE_GL.test(`${d.vendorString ?? ""} ${d.deviceString ?? ""}`))) return true;
      } finally { await client.detach().catch(() => {}); }
    } catch {}
    return false;
  })();
  browserSoftware.set(b, probe);
  return probe;
}

export interface Game {
  /** Chrome, through puppeteer; none in another engine (engine). */
  browser?: Browser;
  /** The engine the page runs in and its version ("155.0.8059.80", "158.0"); `instead` is the Chrome path that was
      missing when the open, given no engine, fell back to this one. */
  engine: { name: "chromium" | EngineName; version: string; instead?: string };
  page: HarnessPage;
  url: string;
  /** The originally opened URL; immutable, used as reload()'s default target so navigating steps never shift later reloads. */
  readonly homeUrl: string;
  /** The folder served for a file or folder target; cwd for an http(s) URL or a dev command. */
  root: string;
  /** The harness's static server over root, so a page on any origin can load the project's node_modules/three
      (look()'s second copy of three); in static mode it also serves the game, else it serves nothing else. */
  files: string;
  /** `<cwd>/paprika3d/runs/<ISO>/`, where this run's files go. */
  runDir: string;
  config: HarnessConfig;
  /** The game's describe(), or what the three.js hook could infer. */
  info: Record<string, any>;
  threeRevision: string | number | null;
  /** Real milliseconds from navigation to ready (the page's own setup included), on its first load. */
  loadMs: number;
  /** What the page fetched while it opened (`__harness.loads`), read with describe() in one round trip for `open`'s reply. */
  loads: { name: string; status: number; bytes: number | null; error?: string }[];
  /** Page errors and console errors, in order. */
  errors: string[];
  /** three.js's own console warnings (lines starting "THREE."): its deprecation notices name removed API the game uses. */
  warned: string[];
  /** A dev command's last 200 lines of stdout and stderr after its URL line, kept up to date; empty without a command. */
  serverLog: string[];
  /** Keys pressed through page.keyboard and mouse buttons (`mouse:left`) not released yet. Chrome's input state outlives
      a navigation, so reload() and settle() release them: a second down of a held key arrives as a repeat, which most games ignore. */
  held: Set<string>;
  /** The steps `act` played since the last load, which `pacing` plays again on a page of its own. */
  played: Step[];
  /** While `act` plays: the frames its steps ask for and the frames stepped so far, for the reply of a call cut at its limit. */
  stepping?: { asked: number; most?: { at: number; step: Step; frames: number }; now: () => number };
  /** The size an `interact` resize set and the size before it, put back by the next reload when nothing else changed it. */
  resized?: { width: number; height: number; back: { width: number; height: number } };
  /** True while reload() loads the page again: the watchdog gives that load an open's bound. */
  loading?: boolean;
  /** Main-frame navigations the harness did not make (the page's own reload, a link): a call that failed after one failed
      on a new page, whatever its error said ("object null is not iterable" from a look whose page reloaded between two
      evaluates), and is put back and run again as a lost page is. */
  strayNavs: number;
  /** What the page told the server while its main thread may be too busy for a ping (a CDP binding, heard mid-task): when
      it last stepped a frame, advanced a harness phase, or started/ended a compile, plus active GPU/Wasm compile counts. */
  progress?: { at: number; compiles: number; wasm?: number; phase?: string; slowestMs?: number };
  /** Shader/pipeline compile summary recorded on the latest open or reload (count, total ms, slowest entries). */
  compiles?: { count: number; totalMs: number; slowest: { label: string; ms: number }[] };
  /** True once abandon() has been invoked on this game, so gone() triggers reopen even if page.close() raced. */
  abandoned?: boolean;
  /** WebGL runs on a software renderer (SwiftShader on a machine with no GPU), so frame times say nothing of a real one. */
  software: boolean;
  /** The WebGL renderer string (the GPU), which `perf` names: an M3's frame time says little of a phone's. */
  gpu: string;
  /** The WebGPU adapter a WebGPURenderer on WebGPU draws with (vendor, architecture, description), or "". */
  adapter: string;
  /** False only when the page's main thread did not answer a 1 s ping (on a session of its own): it is busy with one task
      (an endless loop, or one long frame step). Any other answer, an error or a closed page included, is true. */
  alive(): Promise<boolean>;
  /** Throws away a hung page: stops its script and closes its browser context, which ends its renderer and leaves other
      games' pages running; its whole Chrome is killed when the context does not close in 2 s, or has none (a window). */
  abandon(): Promise<void>;
  /** Stops the script the page's main thread runs and keeps the page: Chrome's Runtime.terminateExecution on the ping's
      session, which the renderer takes while busy (answered in 1 ms under `for (;;) {}`). False where the engine has no
      such call (Firefox) or Chrome did not answer in 2 s: the caller then abandons the page. */
  stop(): Promise<boolean>;
  /** Runs fn after every earlier queued operation; a call made from inside a queued fn runs at once. */
  queue<T>(fn: () => T | Promise<T>): Promise<T>;
  /** Merges config into the current one for the next load, without reloading (check and perf reload first anyway). */
  configure(config: Partial<HarnessConfig>): Promise<void>;
  /** Reloads the page with config merged into the current one, back to its paused first frame; at `url` when given. */
  reload(config?: Partial<HarnessConfig>, url?: string): Promise<void>;
  /** After the page navigated by itself under a step, releases the held keys and buttons, waits for the new document to boot
      under the harness (paused, frame 0) and returns its URL; throws "game not ready" when it is no three.js page. */
  settle(): Promise<string>;
  /** Closes page and browser and stops the dev server or static server. */
  close(): Promise<void>;
}

const sleep = (ms: number) => new Promise(r => setTimeout(r, ms));

/** A page call's error when the document it ran in went away under it: the page navigated (its own location.replace or
    reload, a link, a dev server's live reload) or its session was swapped. */
export const NAV_LOST = /Execution context was destroyed|Cannot find context with specified id|Not attached to an active page|detached Frame/;
/** Fresh headless Chrome on Windows intermittently aborts the initial goto before hitting localhost. */
export const NAV_ABORTED = /net::ERR_ABORTED/;

export async function navigateWithRetry(go: () => Promise<unknown>, onRetry: () => void, wait: (ms: number) => Promise<unknown> = sleep): Promise<void> {
  for (let attempt = 0; ; attempt++) {
    try { await go(); return; }
    catch (e) {
      const message = String((e as Error)?.message);
      if (NAV_ABORTED.test(message) && attempt < 2) {
        await wait(150);
        onRetry();
        continue;
      }
      if (NAV_LOST.test(message) && attempt === 0) {
        await wait(500);
        onRetry();
        continue;
      }
      throw e;
    }
  }
}

/** A failed `open`, with its cause for the usage summary, which never holds the message itself. */
export class OpenError extends Error {
  /** `stale`: Vite answered for a dependency cache that was replaced; only a new server helps. */
  constructor(message: string, readonly why: OpenWhy, readonly stale = false) { super(message); }
}
/** What one load of the page met, for ready()'s verdict when no game comes. */
type Saw = { status: number; threw: boolean; missing: boolean; staleAt: number };
const STALE_DEP = /504 \(Outdated Optimize Dep\)/;
// no script, frame, plugin, refresh or load handler: nothing that could still start a game
const INERT = `document.readyState === "complete" && !document.querySelector("script, iframe, frame, object, embed, canvas, meta[http-equiv=refresh i], body[onload]")`;

/** Polls from the server (5 ms, backing off to 50) until clock.js's endBoot() ends boot, so nothing moves until a step: at once when
    window.__game exists, or when a renderer or canvas context exists, the game has asked for a frame or drawn one (or stayed quiet without
    either for 3 s), and the page stayed idle with no request in flight across two polls.
    After 10 s (`readyWait`: longer on a busy host) a page with a renderer or canvas context is booted anyway (a request that never ends, like a long poll); one without throws. */
/** How long `ready` waits for a page, and what its failure says of the host: 10 s, stretched by the load per core (4x at
    most) as `guarded()`'s bound is. On a host still busy after long software-rendered runs a page that only loaded
    slowly failed every saved check with "game not ready after 10 s" and nothing named the load (public #361). */
export function readyWait(load = loadavg()[0]!, cores = cpus().length): { ms: number; busy: string } {
  const per = load / cores, ms = Math.round(10_000 * Math.min(4, Math.max(1, per)));
  return { ms, busy: per > 1 ? ` (the machine is busy: load ${load.toFixed(1)} on ${cores} cores, so the page may only have loaded slowly; try again once other work on it has stopped)` : "" };
}
const shows = async (page: HarnessPage) => {
  const says = String(await page.evaluate("(document.body?.innerText ?? '').trim().slice(0, 300)").catch(() => "")).replace(/\s+/g, " ");
  return says ? `\nThe page shows: "${says}"` : "";
};
async function ready(
  page: HarnessPage,
  errors: string[],
  requests: Set<unknown>,
  opts: { software?: boolean; progress?: { at: number; compiles: number; wasm?: number }; onRequestDone?: () => number; saw?: Saw } = {},
) {
  const saw = opts.saw;
  const { ms, busy } = readyWait(), start = Date.now();
  const baseMs = ms * (opts.software ? 2 : 1);
  const hardEnd = start + Math.max(baseMs * 3, opts.software ? 60_000 : 30_000);
  let lastProgress = start;
  let inert = 0, quiet = false, idleSince = 0, unframedSince = 0, wait = 5;
  for (;;) {
    const late = unframedSince > 0 && Date.now() - unframedSince >= 3_000;
    const s: unknown = await page.evaluate(`__clock.endBoot(${quiet && !requests.size}, ${late})`).catch(() => null); // null while the page's context is replaced
    if (s === "booted") return;
    const now = Date.now();
    if (opts.progress?.at && opts.progress.at > lastProgress) lastProgress = opts.progress.at;
    const reqDone = opts.onRequestDone?.() ?? 0;
    if (reqDone > lastProgress) lastProgress = reqDone;
    // polls start at 5 ms and back off to 50, so a game whose __game appears just after load (R3F's onCreated) is not
    // kept waiting a whole 50 ms on every reload; quiet still needs the page idle, with nothing in flight, for 50 ms.
    // "unframed": idle, but the game has neither asked for a frame nor drawn one, so it is still setting up; it boots
    // once quiet that way for 3 s.
    const idle = (s === "idle" || s === "unframed") && !requests.size;
    idleSince = idle ? idleSince || now : 0;
    unframedSince = idle && s === "unframed" ? unframedSince || now : 0;
    quiet = idle && now - idleSince >= 50;
    if (quiet && s === "unframed" && !late) { await sleep(wait); wait = Math.min(50, wait * 1.5); continue; }
    // a server's "not found" page and a page of words alone took the whole wait, up to 40 s on a busy host
    if (s === "busy" && !requests.size && await page.evaluate(INERT).catch(() => false)) {
      inert ||= now;
      if (now - inert >= 250) {
        const said = saw && saw.status >= 400 ? `the server answered ${saw.status}` : "the page has no script";
        throw new OpenError(`game not ready: ${said} for ${page.url()}, so nothing on it can start a game${await shows(page)}`, saw && saw.status >= 400 ? "pageMissing" : "noScene");
      }
    } else inert = 0;
    // Vite reloads the page itself after it optimized a dependency; when 3 s bring no reload, its cache was replaced under it
    if (saw?.staleAt && s === "busy" && !requests.size && now - saw.staleAt >= 3_000) {
      throw new OpenError(`game not ready: Vite answered 504 (Outdated Optimize Dep) on ${page.url()}. Another Vite server that shares this node_modules replaced its dependency cache; restart this server, and give each server a \`cacheDir\` of its own in vite.config to keep it from coming back\n${uniq(errors, 5).join("\n")}`, "fileMissing", true);
    }
    const activeCompile = (opts.progress?.compiles ?? 0) > 0 || (opts.progress?.wasm ?? 0) > 0;
    const deadline = Math.min(hardEnd, lastProgress + baseMs * (activeCompile ? 2 : 1));
    if (now > deadline) {
      if (await page.evaluate("!!(window.__harness?.renderers.length || window.__harness?.rawCanvas()) && (__clock.booted(), true)").catch(() => false)) return;
      // hooks/after-batch.ts matches "game not ready" (after cli.ts's prefix) to stay silent while no game is open
      // what the page itself says (ocean-noniv: "WebGPU is not available in this browser."), so a page that needs what headless has not is not read as broken (#44)
      const says = await shows(page), why: OpenWhy = saw && saw.status >= 400 ? "pageMissing" : saw?.threw ? "codeError" : saw?.missing ? "fileMissing" : busy ? "hostBusy" : "noScene";
      const waitedS = Math.round((now - start) / 1000);
      throw new OpenError(`game not ready after ${waitedS} s: no window.__game, three.js renderer or canvas context on ${page.url()}${busy}${says}${errors.length ? `\n${errors.join("\n")}` : ""}`, why);
    }
    if (quiet) continue; // the poll that ends boot follows at once
    await sleep(idle ? Math.max(1, Math.min(wait, idleSince + 50 - Date.now())) : wait); // idle: wake when it turns quiet
    wait = Math.min(50, wait * 1.5);
  }
}

// the renderer string of a WebGL context made for the purpose, freed at once
const GPU_NAME = `(() => { const gl = document.createElement("canvas").getContext("webgl"); if (!gl) return "";
  const name = gl.getParameter(gl.getExtension("WEBGL_debug_renderer_info")?.UNMASKED_RENDERER_WEBGL ?? gl.RENDERER);
  gl.getExtension("WEBGL_lose_context")?.loseContext(); return String(name); })()`;

// the adapter of the device a WebGPURenderer on WebGPU draws with: Chrome names an Apple GPU only "apple, metal-3" here,
// so the WebGL string above still names the chip; its fallback adapter (SwiftShader) is a software one
const ADAPTER = `(async () => { const r = window.__harness?.renderers.find(r => r.backend?.isWebGPUBackend); if (!r) return "";
  const i = r.backend.device?.adapterInfo ?? (await navigator.gpu?.requestAdapter())?.info; if (!i) return "";
  return [i.vendor, i.architecture, i.description].filter(Boolean).join(", ") + (i.isFallbackAdapter ? " (fallback adapter)" : ""); })()`;

/** `open`'s and `perf`'s line naming the GPU the page drew on, and saying so when it is a software one: a project's notes
    said "ANGLE Metal, Apple M4 Max" in one place and "a software renderer" in another, and agents tuned frame time
    without knowing which (Backrooms, #133). */
export function gpuLine(g: Pick<Game, "gpu" | "adapter" | "software">): string {
  const what = g.adapter ? `WebGPU adapter ${g.adapter}; WebGL names ${g.gpu || "nothing"}` : g.gpu || "unknown (no WebGL context)";
  return `GPU: ${what}${g.software ? ". A software renderer (no GPU): frame times here say nothing of a real GPU's." : "."}`;
}

/** What a check's run.json and the CLI's plain report say the page drew on: a passing `paprika3d check` named
    neither the backend nor the GPU, so a run folder could not show that its checks ran on WebGPU. */
export const drewOn = (g: Pick<Game, "gpu" | "adapter" | "software" | "info">) => {
  const renderer = typeof g.info?.renderer === "string" ? g.info.renderer : "";
  return { renderer, gpu: g.gpu, adapter: g.adapter, software: g.software, line: `Drawn on: ${renderer ? `${renderer}. ` : ""}${gpuLine(g)}` };
};

const DESCRIBE = `(() => {
  const g = window.__game, h = window.__harness;
  // which backend a WebGPURenderer page drew with: where Chrome has no WebGPU (Linux with a GPU), three falls back to WebGL 2,
  // and a page's forceWebGL picks it whatever the browser has
  const gpu = h.renderers.find(r => r.isWebGPURenderer), renderer = gpu ? { renderer: gpu.backend?.isWebGPUBackend ? "WebGPURenderer on WebGPU"
    : "WebGPURenderer on its WebGL 2 backend (" + (gpu.backend?.parameters?.forceWebGL ? "the page set forceWebGL" : "this browser has no WebGPU") + ")" } : {};
  // a describe() that returns a string, not an object, is kept whole: spread, it printed one key per character (#62)
  if (g?.describe) { const d = g.describe(); return { ...(d && typeof d === "object" ? d : { description: String(d) }), ...renderer, hasConvention: true }; }
  const scene = h.mainScene();
  // names that differ only by a trailing number (tree0 … tree2999) are one entry, as observe() lists them, and at most
  // 50 entries: 3,000 names filled \`open\`'s whole reply and cut off its errors, first check and run folder
  const groups = new Map();
  for (const o of scene?.children ?? []) if (o.name) { const k = o.name.replace(/\\d+$/, ""), g = groups.get(k); g ? g.push(o.name) : groups.set(k, [o.name]); }
  const entities = [...groups].flatMap(([k, names]) => names.length > 3 ? [k + "* (" + names.length + ")"] : names);
  return { three: h.revision, ...renderer, scenes: h.scenes.length, entities: entities.length > 50 ? [...entities.slice(0, 50), "… " + (entities.length - 50) + " more"] : entities, hasConvention: !!g };
})()`;

/** Starts a dev command and resolves with the first localhost URL it prints (30 s deadline), and its output: the last 200
    lines of stdout and stderr after the URL line, kept up to date while it runs. The command gets its own
    process group and a watcher that kills the group once its stdin pipe closes, so the dev server dies with this
    process even when this is killed before close() (Claude Code kills MCP servers that are slow to exit). Ending stdin stops it. */
// The ports this harness's own dev servers hold, by project: a --strictPort clash with one (another game of this session,
// a game not closed) read as a stranger on the port, 8 times
const devPorts = new Map<string, string>();
/** `wait` s for the URL, stretched by the host's load per core (4x at most) as readyWait is: at load 57 on 16 cores, 12
    opens failed at 30 s on a server that was only slow. */
export async function startCommand(command: string, cwd: string, wait = 30, host = { load: loadavg()[0]!, cores: cpus().length }): Promise<{ proc: ChildProcess; url: string; log: string[] }> {
  // fd 3 because sh gives a background job /dev/null as stdin; `kill 0` stays in the group because of detached (setsid).
  // The command runs as shell code, not after exec: `exec PORT=3000 npm run dev` takes `PORT=3000` as the program, and
  // `exec a && b` drops b. sh waits for it, so close still fires when the command exits.
  // A server that ignores SIGTERM gets SIGKILL 5 s later (the watcher ignores TERM to live that long): close() waited
  // for its exit for ever, and it outlived a killed harness.
  const win = process.platform === "win32";
  const watch = `exec 3<&0 </dev/null; (trap '' TERM; read _ <&3; kill -TERM 0; sleep 5; kill -KILL 0) >/dev/null 2>&1 & exec 3<&-\n${command}`;
  const proc = win
    ? spawn(process.env.ComSpec || "cmd.exe", ["/d", "/s", "/c", `"${command}"`], { cwd, windowsHide: true, windowsVerbatimArguments: true, stdio: ["pipe", "pipe", "pipe"] })
    : spawn("sh", ["-c", watch], { cwd, detached: true, stdio: ["pipe", "pipe", "pipe"] });
  if (win) {
    let killed = false;
    const killTree = (onExit: boolean) => {
      if (killed || !proc.pid || proc.exitCode !== null || proc.signalCode !== null) return;
      killed = true;
      const args = ["/pid", String(proc.pid), "/t", "/f"];
      if (onExit) { try { spawn("taskkill", args, { stdio: "ignore", windowsHide: true, detached: true }).unref(); } catch { try { proc.kill(); } catch {} } }
      else execFile("taskkill", args, { windowsHide: true }, err => { if (err && proc.exitCode === null && proc.signalCode === null) try { proc.kill(); } catch {} });
    };
    const onExit = () => killTree(true);
    process.once("exit", onExit);
    proc.stdin!.once("finish", () => killTree(false));
    proc.stdin!.once("close", () => killTree(false));
    proc.once("exit", () => process.off("exit", onExit));
  }
  // stderr was inherited, so a server-side error (Next's "window is not defined") behind a black page never reached the agent
  const log: string[] = [], part = ["", ""];
  let url = "";
  const out = () => [...log, ...part.filter(Boolean)].join("\n");
  const found = new Promise<string>((ok, fail) => {
    // the listeners stay on, so the pipes keep draining and a full pipe never blocks the server
    [proc.stdout!, proc.stderr!].forEach((stream, i) => stream.setEncoding("utf8").on("data", (s: string) => {
      const lines = (part[i] + s).replace(/\x1b\[[0-9;]*m/g, "").split(/\r\n?|\n/); // a bare \r too: a progress bar never ends its line
      part[i] = lines.pop()!.slice(-10_000); // a line with no end, or a minified bundle dumped as one, stays bounded too
      let from = 0;
      const at = i || url ? -1 : [...lines, part[i]].findIndex(l => LOCAL.test(l));
      if (at >= 0) {
        url = [...lines, part[i]][at]!.match(LOCAL)![0]; log.length = 0; from = at + 1; ok(url);
        const port = new URL(url).port;
        devPorts.set(port, cwd);
        proc.on("close", () => { if (devPorts.get(port) === cwd) devPorts.delete(port); });
      }
      for (const l of lines.slice(from)) if (log.push(l.slice(0, 2_000)) > 200) log.shift();
    }));
    proc.on("close", () => {
      const port = out().match(/port (\d+) is (?:already )?in use/i)?.[1], own = port && devPorts.get(port);
      fail(new OpenError(`${command} exited before printing a URL:\n${out()}${own ? `\nport ${port} is held by this harness's own dev server for ${own}, a game opened earlier in this session: pass that game's name to use it, or call \`open\` without --strictPort` : ""}`, "serverFailed"));
    });
  });
  let timer: NodeJS.Timeout | undefined;
  const { ms, busy } = readyWait(host.load, host.cores), limit = wait * ms / 10_000;
  const timeout = new Promise<never>((_, fail) => { timer = setTimeout(() => fail(new OpenError(`${command} printed no localhost URL in ${Math.round(limit)} s${busy}:\n${out()}`, "serverFailed")), limit * 1000); });
  try {
    return { proc, url: await Promise.race([found, timeout]), log };
  } catch (e) { proc.stdin!.end(); throw e; }
  finally { clearTimeout(timer); }
}
const LOCAL = /https?:\/\/(?:localhost|127\.0\.0\.1):\d+[^\s]*/;

// look()'s second copy of three, the only thing a page on another origin may load from the project.
const THREE_DIR = "/node_modules/three/";
/** What to do about a 404 under node_modules/three: install three only when it is missing. With three installed the
    path is what is wrong (examples/fonts left the npm package in 0.185.0, examples/js in r148) and installing again
    fixes nothing; when the installed three has the file, the server that answered (a deploy, a dev server) lacks it. */
function threeHint(at: string, ...dirs: string[]): string {
  let file = at.slice(at.indexOf(THREE_DIR) + THREE_DIR.length).replace(/[?#].*$/, ""), under = "";
  try { file = decodeURIComponent(file); } catch {} // a stray % in the URL: the error line still gets written
  // a nested page's ./node_modules/three: the folder the URL names, when it is not the project's own
  try { under = decodeURIComponent(new URL(at).pathname.split(THREE_DIR)[0]!.replace(/^\//, "")); } catch {}
  for (const dir of new Set(dirs)) {
    const three = join(dir, "node_modules/three"), pkg = join(three, "package.json");
    if (!existsSync(pkg)) continue;
    let version = "";
    try { version = String(JSON.parse(readFileSync(pkg, "utf8")).version ?? ""); } catch {}
    const installed = `the installed three${version && ` ${version}`}`;
    let has = false;
    try { has = !!file && !relative(three, join(three, file)).startsWith("..") && statSync(join(three, file)).isFile(); } catch {}
    if (!has) return ` (no such file in ${installed}: the path is wrong, not the install)`;
    let nested = false; // a folder of the project, not the path a deploy is mounted at
    try { nested = !!under && !relative(dir, join(dir, under)).startsWith("..") && statSync(join(dir, under)).isDirectory(); } catch {}
    return nested ? ` (${installed} has this file in the project's node_modules/three, not in ${under}/node_modules/three)`
      : ` (${installed} has this file: the server that answered does not serve it)`;
  }
  return " (run bun add three in cwd)";
}
// Optional local mirror served when PAPRIKA3D_THREE_DIR points outside root (offline / enterprise mode).
const THREE_MIRROR = "/__paprika3d_three__/";

// Chrome runs module scripts and streams wasm only with these types; others it sniffs.
const TYPES: Record<string, string> = { ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
  ".json": "application/json", ".wasm": "application/wasm", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".glb": "model/gltf-binary" };

// The static server's port, picked on the first open and kept for the process's life: a page URL an agent kept failed
// with ERR_CONNECTION_REFUSED after a reopen, and agents ran their own http.server instead (AA-3D N12).
let staticPort = 0;

// PAPRIKA3D_PRIVATE=1 (or enterprise mode): the static server answers only requests carrying this process's key,
// which the harness's own pages send strictly to the harness localhost origin, so another user on the box cannot read
// the game's files over 127.0.0.1.
let staticKey = "";
export const privateKey = () => (process.env.PAPRIKA3D_PRIVATE || isEnterprise()) ? (staticKey ||= randomBytes(16).toString("hex")) : "";

/** Validates the HTTP Host header against the bound loopback port to block DNS rebinding attacks. */
export function isAllowedStaticHost(hostHeader: string | undefined, port: number): boolean {
  const host = (hostHeader ?? "").trim().toLowerCase();
  if (!host || !port) return false;
  return host === "127.0.0.1" || host === "localhost" || host === `127.0.0.1:${port}` || host === `localhost:${port}`;
}

/** Serves root over 127.0.0.1; folders serve their index.html. Files under THREE_DIR get CORS; with threeOnly,
    nothing else is served, so a page on any origin cannot read the project's other files (.env and the like).
    Rejects dot-segments, invalid Host headers (DNS rebinding), and symlinks escaping root.
    Resolves with the server's base URL once it listens. */
export async function serveStatic(root: string, threeOnly = false): Promise<{ server: Server; url: URL }> {
  const realRoot = (() => { try { return realpathSync(root); } catch { return resolve(root); } })();
  // A throw in a request handler is uncaught and ends the whole MCP server: a malformed % (`<img src="100%.png">`), a
  // name too long to stat, or a file gone between the stat and the read answer that request alone.
  const server = createServer((req, res) => {
    try { answer(req, res); } catch { if (!res.headersSent) res.writeHead(400).end("bad request"); else res.destroy(); }
  });
  const answer = (req: IncomingMessage, res: ServerResponse) => {
    const port = (server.address() as AddressInfo | null)?.port ?? 0;
    if (!isAllowedStaticHost(req.headers.host, port)) return res.writeHead(403).end("forbidden");
    // Inspect the raw request path before WHATWG URL normalization collapses dot-segments like /%2e%2e/ or /../.
    const rawReqPath = (req.url ?? "/").split(/[?#]/, 1)[0] ?? "/";
    const rawPath = decodeURIComponent(rawReqPath);
    if (rawPath.includes("\0") || rawPath.includes("\\")) return res.writeHead(403).end("forbidden");
    // posix: a URL's path on every system; node's own normalize gives backslashes on Windows, which THREE_DIR never matches
    const url = posix.normalize(rawPath);
    const rawSegs = rawPath.split("/"), normSegs = url.split("/");
    const hasTraversal = rawSegs.some(seg => seg === "." || seg === "..") || normSegs.some(seg => seg === "." || seg === "..");
    // Allow package-manager / bundler dot-dirs inside /node_modules/ (e.g. Vite's /node_modules/.vite/deps/) while still blocking dotfiles everywhere else.
    const hasDotfile = normSegs[1] === "node_modules"
      ? normSegs.slice(2).some(seg => seg === ".env" || seg.startsWith(".env.") || seg === ".git" || seg === ".ssh")
      : rawSegs.some(seg => seg.startsWith(".")) || normSegs.some(seg => seg.startsWith("."));
    if (hasTraversal || hasDotfile) {
      return res.writeHead(403).end("forbidden");
    }
    const key = privateKey();
    if (key && req.headers["x-paprika3d-key"] !== key) return res.writeHead(403).end("forbidden");
    const threeMirrorEnv = process.env.PAPRIKA3D_THREE_DIR?.trim();
    const useMirror = !!threeMirrorEnv && url.startsWith(THREE_MIRROR);
    const three = useMirror || url.startsWith(THREE_DIR);
    if (threeOnly && !three) return res.writeHead(403).end("forbidden");
    let baseRoot = root, baseRealRoot = realRoot, path = join(root, url);
    if (useMirror) {
      baseRoot = resolve(threeMirrorEnv);
      try { baseRealRoot = realpathSync(baseRoot); } catch { return res.writeHead(404).end("not found"); }
      path = join(baseRoot, url.slice(THREE_MIRROR.length));
    }
    const relLex = relative(baseRoot, path);
    if (relLex.startsWith("..") || isAbsolute(relLex)) return res.writeHead(403).end("forbidden");
    let file = path, st = statSync(path, { throwIfNoEntry: false });
    if (st?.isDirectory()) st = statSync(file = join(path, "index.html"), { throwIfNoEntry: false });
    if (!st?.isFile()) return res.writeHead(404).end("not found");
    let realFile: string;
    try { realFile = realpathSync(file); } catch { return res.writeHead(404).end("not found"); }
    // Allow symlinked top-level node_modules (monorepos, worktrees, tests) outside enterprise mode while still
    // keeping every resolved file strictly inside that node_modules root; enterprise mode stays strictly inside baseRealRoot.
    let containmentRoot = baseRealRoot;
    if (!useMirror && !isEnterprise() && url.startsWith("/node_modules/")) {
      try { containmentRoot = realpathSync(join(root, "node_modules")); } catch {}
    }
    const relReal = relative(containmentRoot, realFile);
    if (!relReal || relReal.startsWith("..") || isAbsolute(relReal)) return res.writeHead(403).end("forbidden");
    // a validator and no-cache: every load asks again (an edit is never served stale) and an unchanged file is a 304,
    // so Chrome keeps it in its cache and reuses the compiled code of big scripts (three) across the check's reloads
    const etag = `"${st.size.toString(36)}-${st.mtimeMs.toString(36)}"`;
    const headers = { etag, "cache-control": "no-cache", ...three ? { "access-control-allow-origin": "*" } : {} };
    if (req.headers["if-none-match"] === etag) return res.writeHead(304, headers).end();
    res.writeHead(200, { ...headers, "content-type": TYPES[extname(realFile).toLowerCase()] ?? "application/octet-stream", "content-length": st.size });
    createReadStream(realFile).on("error", () => res.destroy()).pipe(res);
  };
  const listen = (port: number) => new Promise<void>((ok, fail) => {
    server.once("error", fail).listen(port, "127.0.0.1", () => { server.off("error", fail); ok(); });
  });
  // the previous game's server is closed before a reopen; one still open beside it (another named game) keeps the port
  await listen(staticPort).catch(() => listen(0));
  staticPort ||= (server.address() as AddressInfo).port;
  return { server, url: new URL(`http://127.0.0.1:${(server.address() as AddressInfo).port}/`) };
}

/** The switches `optimize` kept (game-runtime.json, or public/'s under vite): __harnessConfig.runtime wins over the
    file in the page, so without them every later open ran the game unoptimized. */
function keptSwitches(cwd: string): Record<string, unknown> {
  for (const f of [join(cwd, "game-runtime.json"), join(cwd, "public", "game-runtime.json")]) {
    try { return JSON.parse(readFileSync(f, "utf8")).switches ?? {}; } catch {}
  }
  return {};
}

/** Deletes the pictures and clips (~700 KB a look, #74) in every run folder under `runs` but the newest 10, keeping
    run.json, last-test.json and every other file (the hooks read those). A folder written to in the last hour is left
    whole: another live session may be using it. Baselines live in `paprika3d/baselines/`, never here. */
function shedPictures(runs: string) {
  let names: string[];
  try { names = readdirSync(runs).sort(); } catch { return; } // a run folder is named by its ISO time, so names sort by age
  for (const name of names.slice(0, -10)) {
    const dir = join(runs, name);
    try {
      if (Date.now() - statSync(dir).mtimeMs < 3_600_000) continue;
      for (const f of readdirSync(dir)) if (/\.(png|gif|mp4)$/i.test(f)) rmSync(join(dir, f), { force: true });
    } catch {} // not a folder, or gone under another session
  }
}

/** Opens a game in Chrome, paused on the harness clock, and waits until it is ready. */
export async function openGame(opts: OpenOptions): Promise<Game> {
  try { return await openOnce(opts); }
  catch (e) {
    // 10 of 43 failed opens on the Studio (2026-12-27): git worktrees that share one node_modules share Vite's cache too
    if (!(e instanceof OpenError && e.stale && opts.command)) throw e;
    return openOnce(opts, "The dev server was started a second time: another Vite server that shares this node_modules had replaced its dependency cache (504 Outdated Optimize Dep). Give each server a `cacheDir` of its own in vite.config.");
  }
}
async function openOnce(opts: OpenOptions, note?: string): Promise<Game> {
  const cwd = resolve(opts.cwd);
  let config: HarnessConfig = { seed: 1, runtime: { switches: keptSwitches(cwd) }, paused: true, ...opts.config };
  let proc: ChildProcess | undefined, served: { server: Server; url: URL } | undefined, url: string, root = cwd, serverLog: string[] = [], fileNote: string | undefined;
  const viewport = opts.viewport ?? VIEWPORT;
  // Chrome starts while the dev server does (vite then Chrome took 465 ms, both at once 291 ms); a failure meanwhile
  // closes it. A shared Chrome is only borrowed: this game gets a context of its own, and closing closes that alone.
  // Firefox: engines.ts launches it with the page, and says how to ping, drop and close it
  let other = opts.engine && opts.engine !== "chromium" ? opts.engine : undefined, shared = !other && !opts.window && !!opts.browser;
  let instead: string | undefined;
  const racks = (name: EngineName) => import("./engines.ts").then(m => m.rack(name, { window: opts.window, reducedMotion: opts.reducedMotion, viewport }));
  const chrome = !other && (shared ? Promise.resolve(opts.browser!) : launchChrome({ window: opts.window, viewport }));
  // no engine asked for and no Chrome: the page opens in another engine (engines.ts fallback()), saying so on `open`
  const launching: Promise<Browser | Rack> = other ? racks(other) : opts.engine ? chrome as Promise<Browser> : (chrome as Promise<Browser>).catch(async e => {
    const pick = String((e as Error)?.message).startsWith("No Chrome at ") && (await import("./engines.ts")).fallback();
    if (!pick) throw e;
    [other, shared, instead] = [pick, false, CHROME];
    return racks(pick);
  });
  launching.catch(() => {}); // awaited below; a rejection before then is not unhandled
  let context: BrowserContext | undefined;
  const end = (b: Browser | Rack) => shared ? context?.close() : b.close();
  try {
    if (opts.command) {
      ({ proc, url, log: serverLog } = await startCommand(opts.command, cwd));
      // a `url` beside a command is the path, query and hash to open on the server it started; the origin is always the one the
      // command printed, so a port Vite moved to is followed and a stale port cannot land on another project's server (#133)
      if (opts.url) {
        const u = new URL(opts.url, url), file = opts.url.match(/^[^?#]*/)![0];
        // a file named beside the command (index.html, public/index.html, an absolute path) is not a path on its server: the server's own URL opens, with the url's query;
        // a folder ("/", which every disk has) is a path on the server
        if (file && statSync(resolve(cwd, file), { throwIfNoEntry: false })?.isFile() && !/^https?:\/\//.test(opts.url)) { fileNote = `url names the file ${file}, which is not a path on the command's server, so its own URL opened${u.search || u.hash ? " with the url's query" : ""}`; url = new URL(u.search + u.hash, url).href; }
        else url = new URL(u.pathname + u.search + u.hash, url).href;
      }
    } else if (opts.url && /^https?:\/\//.test(opts.url)) url = opts.url;
    else {
      // cwd is the web root, so a project's /node_modules/... resolves; a target outside cwd is served from its own folder.
      // a query or hash ("index.html?level=2") is the page's, not part of the file's path
      const [, file = ".", suffix = ""] = (opts.url ?? ".").match(/^([^?#]*)(.*)$/s) ?? [];
      const target = resolve(cwd, file || ".");
      if (!existsSync(target)) throw new OpenError(`open: "${opts.url ?? "."}" does not exist under ${cwd}; pass an existing file or folder under cwd, an http URL, or a dev-server \`command\``, "pageMissing");
      const rel = relative(cwd, target);
      if (rel.startsWith("..") || isAbsolute(rel)) root = statSync(target).isDirectory() ? target : dirname(target);
      served = await serveStatic(root);
      const path = relative(root, target);
      url = new URL(encodeURI(path && statSync(target).isDirectory() ? path + "/" : path) + suffix, served.url).href; // trailing slash keeps the page's relative URLs inside its folder
    }
  } catch (e) {
    await launching.then(end).catch(() => {});
    served?.server.close();
    proc?.stdin!.end(); // a url that does not parse throws after the command started
    throw e;
  }
  const files = (served ??= await serveStatic(root, true)).url.href;

  let browser: Browser | undefined, racked: Rack | undefined;
  try {
    const got = await launching;
    if (other) racked = got as Rack; else browser = got as Browser;
    if (shared) context = await browser!.createBrowserContext();
    const page: HarnessPage = racked?.page ?? (shared ? await context!.newPage() : (await browser!.pages())[0] ?? await browser!.newPage());
    if (shared || opts.device) await page.setViewport({ ...viewport, ...opts.device && { isMobile: true, hasTouch: true } }); // hasTouch: maxTouchPoints, pointer: coarse, hover: none
    if (opts.device && !racked) {
      const v = (await (page as Page).browser().version()).match(/\/([\d.]+)/)?.[1] ?? "131.0.0.0";
      await (page as Page).setUserAgent(`Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${v} Mobile Safari/537.36`,
        { platform: "Android", platformVersion: "14", architecture: "", model: "Pixel 8", mobile: true });
    }
    const authKey = privateKey();
    if (authKey && !racked && served) {
      // Scope x-paprika3d-key strictly to the harness's own localhost static server origin instead of global
      // page.setExtraHTTPHeaders(), which would leak the key to every third-party or secondary origin the page requests.
      const servedOrigin = served.url.origin;
      const authCdp = await (page as Page).createCDPSession();
      authCdp.on("Fetch.requestPaused", async (ev: { requestId: string; request: { url: string; headers?: Record<string, string> } }) => {
        try {
          const sameOrigin = (() => { try { return new URL(ev.request.url).origin === servedOrigin; } catch { return false; } })();
          if (!sameOrigin) {
            await authCdp.send("Fetch.continueRequest", { requestId: ev.requestId }).catch(() => {});
            return;
          }
          const headers = Object.entries(ev.request.headers ?? {})
            .filter(([name]) => name.toLowerCase() !== "x-paprika3d-key")
            .map(([name, value]) => ({ name, value: String(value) }));
          headers.push({ name: "x-paprika3d-key", value: authKey });
          await authCdp.send("Fetch.continueRequest", { requestId: ev.requestId, headers }).catch(() => {});
        } catch {
          await authCdp.send("Fetch.continueRequest", { requestId: ev.requestId }).catch(() => {});
        }
      });
      await authCdp.send("Fetch.enable", {
        patterns: [{ urlPattern: `${servedOrigin}/*`, requestStage: "Request" }],
      });
    }
    // Firefox's is a launch pref (rack()), since BiDi has no media emulation
    if (opts.reducedMotion && !racked) await page.emulateMediaFeatures([{ name: "prefers-reduced-motion", value: "reduce" }]);
    // a server of the agent's own (python3 -m http.server) sends no cache-control, so Chrome reused edited modules on a
    // reload and an AA-3D agent compared 23 perf runs of stale code; the harness's own server revalidates every load
    if (!opts.command && /^https?:\/\//.test(opts.url ?? "")) await page.setCacheEnabled(false);
    const saw: Saw = { status: 0, threw: false, missing: false, staleAt: 0 };
    const errors: string[] = [note, fileNote].filter(n => n !== undefined), warned: string[] = [];
    page.on("pageerror", e => {
      saw.threw = true;
      const [first, ...rest] = String((e as Error)?.message ?? e).split("\n"); // act and eval show only the first line
      errors.push([first + gameFrame(String((e as Error)?.stack ?? ""), page.url()), ...rest].join("\n"));
    });
    // Chrome asks every page for /favicon.ico; its 404 is not the game's error. Each logged value comes with a handle
    // that keeps it alive in the page until released: a game logging an object a frame held 6.0 MB after 10,000 frames
    // (1.3 MB released), skewing perf's heapMB and gcPauses.
    page.on("console", m => {
      // a frozen page's sockets close with this line: the harness's freeze, not the game (4,309 replies listed it)
      const at = m.type() === "error" && !/^WebSocket connection to .* failed: Page entered Back-Forward Cache/.test(m.text()) ? m.location().url ?? "" : "/favicon.ico";
      // a failed load's location is the resource itself; name it, relative to the page, since the text alone names no file
      if (!at.endsWith("/favicon.ico") && /^Failed to load resource/.test(m.text())) { saw.missing = true; if (STALE_DEP.test(m.text())) saw.staleAt = Date.now(); }
      if (!at.endsWith("/favicon.ico") && !harnessLoads.has(at) && ![...harnessLoads].some(u => m.text().includes(u))) errors.push(m.text() + (/^Failed to load resource/.test(m.text()) && at
        ? ` ${at.replace(page.url().replace(/[^/]*([?#].*)?$/, ""), "")}${at.includes(THREE_DIR) ? threeHint(at, root, cwd) : ""}` : ""));
      // capped: an old getter read every frame warns every frame; a kind not yet seen is kept past the cap, since
      // `look` tells the ones printed after `open` (a first render's) and a per-frame warning had filled it by then
      const warn = m.type() === "warn" && m.text().startsWith("THREE.") ? m.text().slice(0, 300) : "";
      if (warn && (warned.length < 200 || warned.length < 400 && !warned.includes(warn))) warned.push(warn);
      for (const a of m.args()) a.dispose().catch(() => {});
    });

    // Requests the page still waits on keep boot going; streams that never end do not count.
    const requests = new Set<unknown>();
    let lastRequestDone = 0;
    // Initialize the watch CDP session, progress binding, and pre-navigation software detection BEFORE page.goto() so
    // the very first load receives software config, compile heartbeats, and request progress in ready() and guarded().
    const preSoftware = !racked && await detectSoftwareBeforeGoto(browser, chromeArgs());
    if (preSoftware) config = { ...config, software: true };
    const watch = racked ? null : await page.createCDPSession();
    const progress: NonNullable<Game["progress"]> = { at: 0, compiles: 0, wasm: 0 };
    if (watch) {
      watch.on("Runtime.bindingCalled", (e: { name: string; payload: string }) => {
        if (e.name !== "__paprika3dProgress") return;
        progress.at = Date.now();
        const c = /^c(\d+)$/.exec(e.payload);
        if (c) { progress.compiles = Number(c[1]); return; }
        const w = /^w(\d+)$/.exec(e.payload);
        if (w) { progress.wasm = Number(w[1]); return; }
        const h = /^h(\d+)$/.exec(e.payload);
        if (h) { progress.slowestMs = Math.max(progress.slowestMs ?? 0, Number(h[1])); return; }
        if (e.payload.startsWith("p:")) progress.phase = e.payload.slice(2);
      });
      watch.on("Runtime.consoleAPICalled", (e: { args?: { objectId?: string }[] }) => {
        // Runtime.enable on this second CDP session retains logged RemoteObjects unless released here too.
        for (const a of e.args ?? []) if (a.objectId) watch.send("Runtime.releaseObject", { objectId: a.objectId }).catch(() => {});
      });
      await watch.send("Runtime.enable").catch(() => {});
      await watch.send("Runtime.addBinding", { name: "__paprika3dProgress" }).catch(() => {});
    }
    page.on("request", r => { if (!["eventsource", "websocket"].includes(r.resourceType())) requests.add(r); });
    page.on("requestfinished", r => { requests.delete(r); lastRequestDone = progress.at = Date.now(); });
    page.on("requestfailed", r => { requests.delete(r); lastRequestDone = progress.at = Date.now(); });

    let injected = (await page.evaluateOnNewDocument(`window.__harnessConfig = ${JSON.stringify(config)};\n${INJECT}`)).identifier;
    const readyOpts = () => ({ software: !!config.software, progress, onRequestDone: () => lastRequestDone, saw });
    page.on("framenavigated", f => { if (!f.parentFrame()) saw.staleAt = 0; }); // Vite's own reload brings the new cache
    const load = async (go: () => Promise<{ status(): number } | null>) => {
      Object.assign(saw, { status: 0, threw: false, missing: false, staleAt: 0 });
      requests.clear(); // a navigation drops the old page's requests
      progress.compiles = 0;
      progress.wasm = 0;
      // the page's session can be swapped under a reload the page started itself (a location.reload() from `eval`):
      // `perf`'s reload then failed with "Not attached to an active page" twice in an AA-3D atlantis cell, and the
      // same call run again worked
      try { await navigateWithRetry(async () => { saw.status = (await go())?.status() ?? 0; }, () => requests.clear()); }
      catch (e) {
        const message = String((e as Error)?.message);
        // a request that never ends (a long poll, a server that never answers) holds the load event, not boot: ready()
        // boots past it; a document still parsing (a script that never ends) never loaded at all (#29)
        if (/Navigation timeout/.test(message)) {
          const parsed = await Promise.race([page.evaluate("document.readyState !== 'loading'").catch(() => false), sleep(2_000).then(() => false)]);
          if (!parsed) throw new Error(`the page never finished loading: still parsing its HTML after ${message.match(/\d+ ms/)?.[0] ?? "30 s"} (a script that never ends, or a server that never sends the whole page)`);
          const held = [...requests].map(r => (r as { url(): string }).url()).slice(0, 3);
          errors.push(`The page's load event never fired: ${held.length ? `requests never answered (${held.join(", ")})` : "a request never answered"} held it for ${message.match(/\d+ ms/)?.[0] ?? "30 s"}, so the harness opened the page without it`);
        } else {
          throw e;
        }
      }
      await ready(page, errors, requests, readyOpts());
    };
    const loadStart = Date.now();
    await load(() => page.goto(url));
    const loadMs = Date.now() - loadStart;

    const externalRuns = process.env.PAPRIKA3D_RUNS_DIR?.trim();
    const runsRoot = externalRuns ? resolve(externalRuns) : join(harnessDir(cwd), "runs");
    shedPictures(runsRoot);
    let runDir = join(runsRoot, new Date().toISOString().replace(/[:.]/g, "-"));
    if (existsSync(runDir)) runDir = `${runDir}-${randomBytes(2).toString("hex")}`;
    mkdirSync(runDir, { recursive: true });

    const inQueue = new AsyncLocalStorage<true>();
    let chain: Promise<unknown> = Promise.resolve();
    // A headless page left open burns ~40% of a core doing nothing (two cores under SwiftShader in the AA-3D containers,
    // where agents then killed the harness's Chrome or parked it on a blank page). Once the queue has been idle a while on
    // a paused clock the page is frozen, and the next queued call wakes it first. A frozen page still answers a plain
    // evaluate, but nothing that waits on a task, so every page call goes through the queue. Firefox has no freeze
    // and needs none: a page there on the paused clock idles at 0-2% of a core (cubes, snake, store-platformer, T2b).
    const cdp = opts.window || racked ? null : await page.createCDPSession();
    let pending = 0, frozen = false, idleNav = false, idle: ReturnType<typeof setTimeout> | undefined;
    const freezeMs = Number(process.env.PAPRIKA3D_FREEZE_MS) || 10_000;
    const devAttached = !!opts.command;
    // Freezing hides the page and waking leaves it hidden, and a hidden page runs no real-time frame: `perf` read "no
    // frames ran" on every page idle 10 s (AA-3D P1). Focus emulation shows it again, so it is on only while awake.
    const life = async (state: "frozen" | "active") => {
      if (state === "frozen") await cdp!.send("Emulation.setFocusEmulationEnabled", { enabled: false }).catch(() => {});
      await cdp!.send("Page.setWebLifecycleState", { state }).catch(() => {});
      if (state === "active") {
        await cdp!.send("Emulation.setFocusEmulationEnabled", { enabled: true }).catch(() => {});
        await page.evaluate("window.__clock?.present?.()").catch(() => {});
      }
    };
    const rest = () => {
      clearTimeout(idle);
      if (!cdp || devAttached) return;
      idle = setTimeout(() => {
        chain = chain.then(async () => {
          if (pending || frozen || !await page.evaluate(`(() => {
            if (!window.__clock?.paused?.()) return false;
            if (window.__harness?.devReload || window.__clock?.devClient?.()) return false;
            if (document.querySelector('script[src*="/@vite/"], script[src*="@vite/client"]')) return false;
            return true;
          })()`).catch(() => false)) return;
          frozen = true;
          await life("frozen");
        }).catch(() => {});
      }, freezeMs);
      idle.unref?.();
    };
    const b = browser;
    const aliveFn = () => watch!.send("Runtime.evaluate", { expression: "1" }, { timeout: 1_000 }).then(() => true, e => !/timed out/.test(String(e?.message)));
    const slotEntry = { page, alive: aliveFn };
    if (b) {
      let set = browserSlots.get(b);
      if (!set) browserSlots.set(b, set = new Set());
      set.add(slotEntry);
      page.once("close", () => set!.delete(slotEntry));
    }
    // the page's browser as the game's alive, abandon and close see it: another engine's from rack(), else Chrome's
    const seat: Pick<Rack, "alive" | "abandon" | "close"> & { version: string | Promise<string> } = racked ?? {
      version: chromeVersion(b!),
      alive: aliveFn,
      // Target.closeTarget answers at once but leaves a spinning renderer running; closing the context ends it (3 ms on a
      // `while (true)` page). When context.close() is slow and healthy sibling game slots share this Chrome, ping one
      // sibling first so we only SIGKILL Chrome when the browser process itself is wedged.
      abandon: async () => {
        browserSlots.get(b!)?.delete(slotEntry);
        watch!.send("Runtime.terminateExecution").catch(() => {});
        // puppeteer marks the page closed a moment after the close answers; callers test page.isClosed() next
        const closed = context && Promise.all([context.close(), page.isClosed() || new Promise(r => page.once("close", r))]).then(() => true, () => false);
        if (closed && await Promise.race([closed, sleep(2_000).then(() => false)])) return;
        const siblings = [...browserSlots.get(b!) ?? []].filter(s => !s.page.isClosed());
        if (siblings.length) {
          const siblingHealthy = await Promise.race([siblings[0]!.alive().catch(() => false), sleep(2_000).then(() => false)]);
          if (siblingHealthy) {
            await Promise.race([(page as Page).close().catch(() => {}), sleep(2_000)]);
            if (closed) await Promise.race([closed, sleep(2_000).then(() => false)]);
            return;
          }
        }
        await stopChrome(b!);
      },
      close: async () => {
        if (b) browserSlots.get(b)?.delete(slotEntry);
        await end(b!);
      },
    };
    let dropped: Promise<void> | undefined;
    const readCompiles = () => page.evaluate("window.__clock?.compiles?.() ?? null").catch(() => null) as Promise<Game["compiles"] | null>;
    const [info, loads, threeRevision] = await page.evaluate(`[${DESCRIBE}, window.__harness?.loads ?? [], window.__harness?.revision ?? null]`) as [Game["info"], Game["loads"], Game["threeRevision"]];
    const gpu = await page.evaluate(GPU_NAME) as string, adapter = await page.evaluate(ADAPTER).catch(() => "") as string;
    const initialCompiles = await readCompiles();
    // puppeteer keeps the pressed keys and buttons on the page, not the document, so a navigation leaves them down (Game.held)
    const letGo = async () => {
      for (const key of game.held) {
        if (key.startsWith("mouse:")) await page.mouse.up({ button: key.slice(6) as MouseButton });
        else await page.keyboard.up(key as KeyInput);
      }
      game.held.clear();
    };
    const software = preSoftware || SOFTWARE_GL.test(gpu) || /fallback|swiftshader/i.test(adapter);
    let reloadUrl = url;
    const game: Game = {
      strayNavs: 0,
      browser: b, engine: { name: other ?? "chromium", version: await seat.version, ...instead && { instead } }, page, url, homeUrl: url, root, files, runDir, config, errors, warned, serverLog, held: new Set(), played: [], info, loads,
      loadMs, threeRevision,
      gpu, adapter, software,
      alive: seat.alive,
      ...watch && { progress },
      ...initialCompiles && { compiles: initialCompiles },
      // a second caller (the control socket's check and a call both saw it hang) waits on the first
      abandon: () => {
        game.abandoned = true;
        return dropped ??= (async () => {
          clearTimeout(idle);
          await seat.abandon();
        })();
      },
      stop: async () => !!watch && await Promise.race([watch.send("Runtime.terminateExecution").then(() => true, () => false), sleep(2_000).then(() => false)]),
      queue<T>(fn: () => T | Promise<T>) {
        if (inQueue.getStore()) return Promise.resolve().then(fn);
        pending++;
        clearTimeout(idle);
        const run = chain.then(async () => {
          // terminateExecution ends the hung fn before its context is closed: the next waits for the close, so it sees it
          if (dropped) await dropped;
          if (frozen) { frozen = false; await life("active"); }
          if (idleNav) {
            idleNav = false;
            if (await page.evaluate("window.__clock?.booting?.() ?? false").catch(() => true)) await ready(page, errors, requests, readyOpts()).catch(() => {});
          }
          return inQueue.run(true, fn);
        });
        chain = run.catch(() => {});
        run.finally(() => { if (--pending === 0) rest(); }).catch(() => {});
        return run;
      },
      configure(next) {
        return game.queue(async () => {
          game.config = config = { ...config, ...next };
          await page.removeScriptToEvaluateOnNewDocument(injected);
          injected = (await page.evaluateOnNewDocument(`window.__harnessConfig = ${JSON.stringify(config)};\n${INJECT}`)).identifier;
        });
      },
      reload(next, to) {
        return game.queue(async () => {
          if (next) await game.configure(next);
          await letGo();
          game.played = [];
          await page.evaluate("scrollTo(0, 0)").catch(() => {}); // Chrome restores a reloaded page's scroll; a reload starts at the top, as an open does
          // an `interact` resize lasts until the next reload: a saved check run after one played at 390 px and failed
          //; a size a viewports look set since is that look's to put back
          const v = page.viewport(), r = game.resized;
          game.resized = undefined;
          if (v && r && v.width === r.width && v.height === r.height) await page.setViewport({ ...v, ...r.back });
          const t0 = Date.now();
          game.loading = true;
          progress.compiles = 0;
          progress.wasm = 0;
          const target = to ?? (page.url() !== reloadUrl ? reloadUrl : undefined);
          try { await load(() => target ? page.goto(target) : page.reload()); }
          finally { game.loading = false; }
          game.url = page.url();
          if (to) reloadUrl = game.url;
          game.loadMs = Date.now() - t0; // `perf` reports this reload's load-to-first-frame time (warm cache)
          const c = await readCompiles();
          if (c) game.compiles = c;
        });
      },
      settle() {
        return game.queue(async () => { await letGo(); await ready(page, errors, requests, readyOpts()); return page.url(); });
      },
      async close() {
        clearTimeout(idle);
        await seat.close().catch(() => {});
        served?.server.close();
        served?.server.closeAllConnections();
        if (proc && proc.exitCode === null && proc.signalCode === null) { const exited = once(proc, "exit"); proc.stdin!.end(); await exited; }
      },
    };
    page.on("framenavigated", f => { if (!f.parentFrame() && !game.loading) { game.strayNavs++; if (!pending) idleNav = true; } }); // the main frame only
    // If software rendering was discovered from the WebGL/WebGPU string rather than pre-goto flags/SystemInfo, update config now.
    if (game.software && !config.software) { await game.configure({ software: true }); await page.evaluate("window.__harnessConfig && (window.__harnessConfig.software = true)"); }
    return game;
  } catch (e) {
    const opened = racked ?? browser;
    if (opened) await end(opened)?.catch(() => {});
    served?.server.close();
    served?.server.closeAllConnections();
    if (proc) {
      const gone = e instanceof OpenError && e.stale && proc.exitCode === null && proc.signalCode === null ? once(proc, "exit") : undefined; // its port is wanted again
      proc.stdin!.end();
      await gone;
    }
    throw e;
  }
}
