// The harness's MCP server: a hand-written stdio JSON-RPC loop (one JSON message per line, no SDK, the way Paprika's
// src/app.ts does it) with its tools over one open game (`eval` runs the agent's code in the page), plus a
// local control socket for the hook's CLI. With
// PAPRIKA3D_LOOP=lean (test/native-server.test.ts) it also lists `invariants`;
// `asset_search` reaches the hosted asset library over the network (src/asset.ts), and `publish` puts the project on
// <slug>.paprika3d.app (src/publish.ts), both in both builds.
// The server is the only owner of Chrome: every tool and every socket request runs through the open Game's queue, so
// the hook's check can never interleave with the agent's own steps. The socket listens on 127.0.0.1 at a random port
// with a random token, both saved in the project's state.json; it refuses any request carrying an Origin header, so a
// web page cannot reach it. Tool results are text under 10k tokens; `open`'s ends with the run folder and a look's starts
// with its picture's path in it, the lines the hooks find a session's runs by (hooks/session.ts). A tool's own error is
// an isError result the model reads, never a JSON-RPC error. Stdout carries protocol JSON only; logs go to stderr.
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs";
import { basename, dirname, join, relative, resolve } from "node:path";
import { cpus, loadavg, totalmem } from "node:os";
import { createHash, randomBytes } from "node:crypto";
import { AsyncLocalStorage } from "node:async_hooks";
import { matchSkills } from "../hooks/route-skills-lib.ts";
import { MODELS } from "./library.ts";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { json } from "node:stream/consumers";
import { CooperativeAbort, drewOn, gpuLine, gpuSettled, launchChrome, NAV_LOST, openGame, printedLines, reapChromes, uniq, type Game } from "./browser.ts";
import { clipText, REC_NAVIGATED, RECORD_MAX_S, VIDEO_MAX_S, videoText } from "./record.ts";
import { BROWSERS, EngineUnsupported, engineSaid, inSharedChrome, notes, refuse, visualReplay, type BrowserWord } from "./engines.ts";
import type { Browser } from "puppeteer-core";
import { MissingChecks, checksIfPresent, contractInstructions, drawnOn, elsewhereLine, expectVisualErrors, loadChecks, onPage, pageOf, predicates, repeatedVisualKey, saveContract, savedCheck, savedPlay, saveTest, validateContract, visualVerdict, VIEWPORT, VIEWPORTS, type Contract, type ExpectVisual } from "./contract.ts";
import { check, drawsSoftware, pageView, prepareKeypoint, type CheckResult, type Paused } from "./check.ts";
import { invariants } from "./invariants.ts";
import { NATIVE, isNative, nativeTool, openNative, nativeOpenText, runNative, type NativeGame, type NativeResult } from "./native.ts";
import { capAct, observe } from "./scene.ts";
import { AFTER_STOP, evaluate, sceneEdit } from "./eval.ts";
import { act, hover, sweepRates, type Step } from "./input.ts";
import { withVisualEvidence, FRAME, look, lookFrom, lookText, faultLines, faultDiff, faultsNow, coversText, views, cameras, namedCam, sheet, viewports, viewportsText, sheetText, shortText, scrollSweep, zoom, zoomOutside, probe, opening, saveBaseline, compareBaseline, colours, type Cover, type Look, type SheetItem } from "./look.ts";
import { feel } from "./feel.ts";
import { COLOUR_SPACES } from "./lighting.ts";
import { pageAssets, pageRan, perf, compare, comparePaired, underReadNote, RUN_S, RUN_WARM_MS, RUNS_FLOOR, RUNS_CAP, CALL_CAP_S, passesText, costsText, fillText, overlayText, variantSetup, variantUrl, firstFrame, NETWORKS, LIGHTS, manyLights, lightsText, type Lights, type Variant, type PerfResult, type Network } from "./perf.ts";
import { BUDGETS, SOFTWARE_NOTE, budgetText, type Budget } from "./budgets.ts";
import { blindChecks, optimize } from "./optimize.ts";
import { assetsText, CONVERT, pageFix, shrink, shrinkText } from "./glb.ts";
import { USD } from "./usd.ts";
import { pictureFile, reference, viewpoint } from "./reference.ts";
import { modelLook, modelRun, script } from "./model.ts";
import { unityExport } from "./unity.ts";
import { assetsOver } from "./assets.ts";
import { checksDigest, contentHashes, fingerprint, fingerprints, sourceFiles } from "./fingerprint.ts";
import { staleThree, type Fiber } from "./lint.ts";
import { enterpriseHiddenTools, isLoopbackHost } from "./enterprise.ts";
import { pacing } from "./pacing.ts";
import { response } from "./response.ts";
import { bundleVersion, newerBundle, openText } from "./open.ts";
import { drainWrites, forgetCheck, harnessDir, issueContract, noteRun, pendingWrite, readState, recordRun, updateState, type Run } from "./state.ts";
import { ON as TELEMETRY, PUBLISHED, REPORT_TOOL, event, installed, reportTool, shown as noticeShown, told as disclosure } from "./telemetry.ts";
import { startUsage } from "./usage-consent.ts";
import { UsageCall } from "./usage-observation.ts";
import { toolBit } from "./public-usage.ts";
import { clearPulse, writePulse } from "./statusline.ts";
import type { CheckReply, Edit } from "./control.ts";

type Content = { type: "text"; text: string } | { type: "image"; data: string; mimeType: string };
type Result = { content: Content[]; isError?: boolean };

const MAX_CHARS = 15_000; // observe/act JSON runs about 1.5 characters a token, so this stays under the 10k a tool result may take
// A reply over the limit keeps its head and its last lines, since the end is where tools put what matters most (a
// check's summary and frame line, the stale warning, `open`'s first check and run folder).
const TAIL = 2_500;
/** What `perf`'s work time is, and why an interval can be pacing (perf.ts WORK, #132). */
const WORK_IS = "paused frames, each timed from its step to the end of its GPU work, with no wait for the display";
/** `perf`'s work numbers in words: the median of the frames that drew is judged, since a page that draws one frame in four
    had a median of the frames between (0.1 ms against 1.3); the mean is the cost per 60 Hz frame, and the slowest beside. */
export const workText = (w: NonNullable<PerfResult["work"]>) => `${w.ms} ms ${w.drew === 1 ? `the one frame that drew (WORK's 1 s held no other, so this is one frame, not a median)` : w.drew ? `a frame that drew (the median of ${w.drew})` : `a frame (the median of ${w.frames}; none called three's render)`}, ${w.cpuMs} ms of it the frame's code; ${w.meanMs} ms a frame on average over ${w.frames} stepped, the slowest ${w.maxMs} ms`;
const PACED = "headless Chrome runs frames back to back only while each one draws something new, and a frame that presents nothing new waits for the 60 Hz tick (a render skipped, or a canvas not drawn to every frame).";
/** The GPU line `open` said last (gpuLine), so a reopen on the same GPU does not say it again. */
let saidGpu = "";

export function sharedProbeChrome(launch: () => Promise<Browser>): () => Promise<Browser> {
  let pending: Promise<Browser> | undefined;
  return () => pending ??= launch();
}

/** `open`'s and `perf`'s warning for a page slow to reach its first frame, or "". The judges' software-WebGL gate
    fails a page with no frame in 60 s and a player sees the first seconds, so 15 s was too late a line (AA-3D). */
export function slowStart(ms: number, software = false, compiles?: Game["compiles"]): string {
  const secs = (ms / 1000).toFixed(1), fix = "Draw a plain first frame and add the effects after it (scan materials, a noise sky, shadows, foliage(), water(), GPU simulation, post()), each in its own small renderer.compileAsync(effect, camera, scene) batch; move heavy geometry and canvas textures off the first frame too (optimize.md, Load time).";
  const compileNote = compiles && compiles.totalMs >= 500
    ? ` Shader and pipeline compiles took ${(compiles.totalMs / 1000).toFixed(1)} s${compiles.slowest.length ? ` (slowest: ${compiles.slowest.slice(0, 3).map(c => `${c.label} ${c.ms} ms`).join(", ")})` : ""}.`
    : "";
  if (ms > 10_000) return `Slow start: the page took ${secs} s to load and set up before its first frame; a judge on software WebGL may see nothing for a minute.${compileNote} ${fix}`;
  // 3-10 s is what software WebGL costs any page (AA-3D: agents chased it with `perf` for nothing)
  if (software) return ms > 3_000 ? `The page took ${secs} s to its first frame; expected on this software renderer, nothing to do.${compileNote}` : "";
  return ms > 3_000 ? `Slow start: the page took ${secs} s to load and set up before its first frame; a viewer sees nothing that long.${compileNote} ${fix}` : "";
}

export function fit(body: string): string {
  if (body.length <= MAX_CHARS) return body;
  const tail = body.slice(body.indexOf("\n", body.length - TAIL) + 1 || body.length - TAIL);
  const head = body.slice(0, MAX_CHARS - tail.length - 60);
  return `${head}\n… (${body.length - head.length - tail.length} characters cut) …\n${tail}`;
}
const text = (body: string): Result => ({ content: [{ type: "text", text: fit(body) }] });
const fail = (body: string): Result => ({ ...text(body), isError: true });
const log = (s: string) => console.error(`paprika3d: ${s}`);

/** The picture in the reply, as a JPEG at most 1,024 pixels wide, so the agent sees it in the same turn: a path alone cost a
    Read call per look, 27 to 50 model calls (11-20% of the turn cap) in each plugin cell of AA-3D. 1,024 rather than
    1,280: about 850 tokens a picture instead of 1,330, with Sonnet's defect recall not lower (vision-detect t5-vision-1). */
/** A `camera` argument: `{ position, lookAt }` as given, or a camera by name (look.ts namedCam). */
function namedOr(cwd: string, c: unknown): { position: number[]; lookAt?: number[] } { return typeof c === "string" ? namedCam(cwd, c) : c as { position: number[]; lookAt?: number[] }; }

async function withPicture(g: Game, r: Result, file: string): Promise<Result> {
  try {
    const png = readFileSync(file).toString("base64");
    const data = await g.queue(() => g.page.evaluate(async (b64: string) => {
      // a Blob, not a data: URL: Network.enable echoed the whole URL in two events, twice the PNG's size back over CDP per picture
      const U = Uint8Array as typeof Uint8Array & { fromBase64?: (s: string) => Uint8Array }; // as PNG_BLOB in look.ts
      const i = await createImageBitmap(new Blob([U.fromBase64?.(b64) ?? Uint8Array.from(atob(b64), c => c.charCodeAt(0))], { type: "image/png" }));
      const k = Math.min(1, 1024 / i.width), c = document.createElement("canvas");
      c.width = Math.round(i.width * k); c.height = Math.round(i.height * k);
      c.getContext("2d")!.drawImage(i, 0, 0, c.width, c.height);
      return c.toDataURL("image/jpeg", 0.8).split(",")[1]!;
    }, png));
    return { ...r, content: [...r.content, { type: "image", data, mimeType: "image/jpeg" }] };
  } catch { return r; } // the path is still in the text
}

const LEAN = process.env.PAPRIKA3D_LOOP === "lean";
// the short reply, off by default until the reply-trim plan's A/B decides (shortText in look.ts)
const SHORT = process.env.PAPRIKA3D_REPLY === "short";
const short = (tool: "look" | "interact", t: string) => SHORT ? shortText(tool, t) : t;
// the game contract runs only in the bench's contract arm until a benchmark shows it helps
const CONTRACT = process.env.PAPRIKA3D_LOOP === "contract";
const CWD = { type: "string", description: "The game project's folder." };
// `interact` `record: "video"` (footage for a person) is in the dev build and the repo, never in stable
const VIDEO = process.env.PAPRIKA3D_CHANNEL !== "stable";
const RECORD = `true: plays the steps in real time (1/60 s a frame, ${RECORD_MAX_S} s at most) into a GIF in the run folder; the reply has four moments and the real frame intervals.`;
// `open` and `perf` share the first-visit timing on an emulated network
const NETWORK = { type: ["string", "object"], description: "Also time a cold first visit on this network: slow-4g, fast-4g, 3g, broadband (20 Mbps, 40 ms), or { downKbps, upKbps, latencyMs } (upKbps defaults to downKbps). Reports first scene frame, bytes by kind (the local server does not compress), renderer type, and overlay dismissal." };
const TOOLS = [
  { name: "contract", description: "For a game with exact rules (scoring, collisions, matching, turn order, stated numbers) or when the user asks for a locked spec or tests, call it before writing game code: it turns the user's prompt into a game contract (keypoints the game must pass). It writes a brief for a fresh subagent that has seen no game code and tells you how to start it; that subagent drafts and issues the contract and replies with the keypoints. Never edit game-contract.json by hand.",
    inputSchema: { type: "object", properties: { prompt: { type: "string", description: "The user's prompt, verbatim." }, cwd: CWD }, required: ["prompt", "cwd"] } },
  { name: "open", description: "Opens a three.js, React Three Fiber or WebGL page in headless Chrome (or `browser`) on a paused, seeded clock, closing any prior page under the same `game` name. Lists fetched/failed assets, dev-server errors/warnings, zero-height canvas, and text outside the canvas. Open once: after edits, later tools reload automatically. Give a relative file/folder (`url`), http URL, or dev-server `command` in cwd. Copies geo.js, fx.js, fx.d.ts and navmesh.js into a served folder (never over a newer copy). The default limit is 4–12 open games by system memory (`PAPRIKA3D_MAX_GAMES` overrides it). Subagents pass their own `game` name.",
    inputSchema: { type: "object", properties: { url: { type: "string", description: "A file or folder to serve (relative to cwd), an http URL, or, with `command`, the path and query to open on the server it starts (its origin is the one the command prints)." },
      command: { type: "string", description: "A dev-server command run in cwd, as `npx vite --port 0`; the first localhost URL it prints is the page. Closing or reopening this game stops it; an `open` with a url on its origin restarts it on that url." }, cwd: CWD, window: { type: "boolean", description: "Show the browser's window." },
      engine: { type: "string", enum: [...NATIVE], description: "Open the Godot, Unity or Unreal project in cwd through paprika3d's engine bridge instead of a page; observe, interact, look, eval, perf and test then work on it." },
      browser: { type: "string", enum: Object.keys(BROWSERS), description: "Page browser: chrome (default) or firefox. Device emulation, network settings, perf throttle and main-thread time, and interact recording require Chrome." },
      size: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2, description: "The page's width and height in CSS pixels until the next open, 1280 × 800 by default, as [1920, 1080]." },
      dpr: { type: "number", description: "Device pixel ratio, 1 by default. `look` boxes stay in CSS pixels." },
      reducedMotion: { type: "boolean", description: "The page gets prefers-reduced-motion: reduce; `look` then says how much of the picture changed since the last look." },
      device: { type: "string", enum: ["phone"], description: "phone: a phone's user agent, touch points, coarse pointer and no hover, at 390 × 844, DPR 3 unless `size` and `dpr` say otherwise, for a game that picks its mobile path at load." },
      network: NETWORK }, required: ["cwd"] },
    // the one tool Claude Code (2.1.285+) loads at session start; the rest are names only until tool search loads them
    _meta: { "anthropic/alwaysLoad": true } },
  { name: "observe", description: "Reads the open page's state as JSON (window.__game.observe(), or its named three.js objects), renderer counts, new console errors and what changed since the last observe.",
    inputSchema: { type: "object", properties: {} } },
  { name: "eval", description: "Runs JS in the open page and returns the result as JSON, plus up to 5 console logs and 5 errors. Scope: scene, camera, renderer, find(name), stats(target) (verts, tris, bounds, closed, volume, genus), realNow(), window, and THREE (the page's copy). import() resolves the page's module (including Vite ?t=). Clocks/timers are paused (awaiting them steps frames); time with realNow() after GPU sync (1px gl.readPixels or WebGPU onSubmittedWorkDone()). Changes vanish on reload. Errors name the eval or page line. Code that never yields is stopped after 30 s by default; async code can wait up to 120 s.",
    inputSchema: { type: "object", properties: { code: { type: "string", description: "Async function body; return the value to see." },
      save: { type: "string", description: "Write the returned ArrayBuffer/typed array/Blob/canvas/data URL (or text/JSON for .json/.txt/.md/.csv) to this path under cwd and reply with its size." },
      edit: { type: "object", description: 'Instead of code/save: { op: "inspect", name } checks a mesh’s opacity and texture color spaces. { op: "set", target: "camera"|"light"|"material", name?, property, value }: camera position/fov/zoom, light position/intensity/color, material color/roughness/metalness/emissive/emissiveIntensity/opacity/transparent. Omit camera name. { op: "list" } gives code, { op: "undo" } reverts. Clears on reload.' } } } },
  { name: "interact", description: "Plays `steps` frame by frame and returns state changes (or full state), console logs/errors, Motion (turn/stop/100 Hz stutter) and Sound lines. Mouse/touch steps name the hit object and distance. `expect` checks paths with ✓/✗; `save` stores passing checks for `test`. Malformed steps error; failing `expect` is reported. Use `feel` for reaction timing, `observe` to read state, `eval` for code. Full options: paprika3d://skills/threejs-game/references/tools.md.",
    inputSchema: { type: "object", properties: { steps: { type: "array", items: { type: "object" }, description: "Steps in order: { key, frames? }; { key, down: true|false }; { pad: { axes?, buttons? } | null, frames? } (gamepad, null restores native); { mouse: click|dblclick|down|up|move, x, y, button?: \"left\"|\"right\"|\"middle\" }; { mouse: move, relative: [dx, dy] }; { wheel: deltaY, x?, y? }; { resize: [w, h] }; { scroll: px | { progress: 0..1 } | { to: \"#id\" } }; { touch: start|move|end|tap, x, y }; { wait: frames, draw? }; { action, ...args } (__game.act); { state: {...} } (__game.setState + 1 frame); { until: {...}, max? } (default 600); { clock: { timescale?, paused? } }. Advances `frames` (default 1), drawing the last (`draw: true` draws each; `frames: 0` batches with next)." }, look: { type: "boolean", description: "Also return `look`'s picture after the steps." }, file: { type: "string", description: "A .png path under cwd to copy `look`'s picture to as well, e.g. paprika3d/shots/menu.png. `save` names a saved check, not a picture." },
      record: VIDEO ? { anyOf: [{ type: "boolean" }, { type: "string", enum: ["video"] }], description: `${RECORD} "video": a 60 fps MP4 for a person, on the paused clock, ${VIDEO_MAX_S} s of game time at most, no sound.` } : { type: "boolean", description: RECORD },
      ...VIDEO && { fps: { type: "number", enum: [30, 60], description: 'With record: "video": 60 (the default) films every frame, 30 every other one.' },
        size: { type: "number", description: 'With record: "video": the longest side at most, in px (the page\'s full size by default), as 1280 for a promo clip.' } },
      trace: { type: "array", maxItems: 6, items: { type: "string" }, description: "Alias for watch." },
      watch: { type: "array", maxItems: 6, items: { type: "string" }, description: "Reads dotted observe() paths every frame (first 600). A step { control: { when, keys, otherwise? }, frames } picks held keys each frame." },
      sweep: { type: "array", minItems: 2, maxItems: 5, items: { type: "integer", minimum: 10, maximum: 240 }, description: "Page reload and run per FPS with the same steps and expect; up to 240 frames per rate." },
      resources: { type: "boolean", description: "Report three.js geometry/texture counts before and after play (excluding leading state steps) to spot retained leaks." },
      expect: { type: "object", description: "Checked against the state after the steps, keyed by dotted paths into observe() (\"coins.0.x\"): a number, string or boolean (equal), [min, max] (a range; two numbers always are), a list of other values (one of them; [null] is null), [] (an empty list) or null (exists, whatever its value)." },
      save: { type: "string", description: "Save the steps and `expect` as a check of this name (letters, digits, - or _) in game-tests.json when every Expect entry holds; the call plays from a fresh reload, its leading state steps as setup." },
      expectVisual: { type: "object", description: "With `save`, in Chrome: objects that must show on the last frame, { name: { visible: true, minCoverage?: share of the canvas, 0 to 1 } }. Plain opaque meshes drawn straight to the canvas only; anything else is not saved." },
      hover: { type: "array", items: { type: "string" }, description: "After the steps, the mouse moves to each named object's centre (a group's: its largest part on screen); one diff per name after `frames`." },
      frames: { type: "number", description: "Frames to wait at each hovered object (default 1)." } } } },
  { name: "look", description: "Screenshot of the open canvas page. For three.js, also an ID image (one colour per object, -ids.png) and named objects on screen or never seen, with size and place. It steps to the first draw if needed. Sheet, scroll, viewports and opening reload for their pictures. Compare reloads when replaying saved steps or returning to the saved frame. One mode a call: cameras, viewports, scroll, sheet, opening, zoom, at, target, save or compare. It ends with the lines the threejs-game skill's references/lighting.md (paprika3d://skills/threejs-game/references/lighting.md) explains, the `Lighting:` and `Surfaces:` setup faults among them. A post-processed page is pictured as of its last drawn frame, so state set since shows after a step. Use `observe` for the state as numbers, `reference` to read or match a picture the page should look like, and `interact` with `look: true` for the picture after input. Modes in full: the threejs-game skill's references/tools.md (paprika3d://skills/threejs-game/references/tools.md).",
    inputSchema: { type: "object", properties: { camera: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } } }, required: ["position"] }], description: "This look's camera, { position, lookAt }, or a name: a refs/cameras.json picture's file name or a `cameras` label; for the plain look, zoom, at, save and compare." },
      cameras: { type: "array", maxItems: 9, description: "Up to 9 cameras ({ position, lookAt, label } or a name) in one grid, no reload; a label is kept as a `camera` name.", items: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } }, label: { type: "string" } }, required: ["position"] }] } },
      target: { type: "string", description: "An object in the main scene, alone from front, right, top and three-quarter views." },
      opening: { type: "boolean", description: "Picture the first 5 s after load in real time, as a viewer meets them (`open` pauses at frame 0)." },
      zoom: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "[left, top, right, bottom] in the live page's pixels (not a sheet's), as the plain look lists boxes, enlarged up to 4×; from `camera` when given." },
      sample: { type: "array", maxItems: 32, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Points [x, y] in the live page's pixels (with zoom, inside its box): each one's colour, a 5 × 5 mean." },
      at: { type: "array", maxItems: 8, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Up to 8 points [x, y] in the live page's pixels: the objects drawn at each, nearest first, with distance; text only; from `camera` when given." },
      save: { type: "string", description: "Keep this look's picture as the baseline of this name (letters, digits, - or _)." },
      file: { type: "string", description: "A .png path under cwd to copy the picture to as well (for a critic or a person), e.g. paprika3d/shots/menu.png; `save` names a baseline instead." },
      compare: { type: "string", description: "A saved baseline's name: the page at its frame (a reload), the share of pixels that differ and a diff picture." },
      sheet: { type: "array", maxItems: 9, description: "Up to 9 moments in one grid, each a fresh reload set with `state`, then `steps` (as `interact`) and `frames`.", items: { type: "object", properties: { label: { type: "string" }, state: { type: "object" }, steps: { type: "array", items: { type: "object" } }, frames: { type: "number" } } } },
      scroll: { type: "array", maxItems: 9, items: { type: "number", minimum: 0, maximum: 1 }, description: "Scroll stops (shares of the page's scroll range) in one grid, each a fresh reload." },
      viewports: { type: "array", maxItems: 9, items: { anyOf: [{ type: "string", enum: ["phone", "tablet", "laptop", "desktop"] }, { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }] }, description: "Sizes only, each a fresh reload. For touch and the mobile user agent use open with device phone. Sizes: phone (390 × 844, DPR 3), tablet (820 × 1180, 2), laptop (1440 × 900, 2), desktop (1920 × 1080, 1), or [width, height, dpr]." } } } },
  { name: "feel", description: "Measures game feel, how the page reacts to an event: on a fresh reload, sends the steps, then watches the next frames for camera shake or one camera move out and back (a hit's lurch), scale pops, smooth moves versus teleports, colour flashes, particles (a Points pool's or an InstancedMesh's count), spawned objects, HUD text ticks and sounds, each with the watched frame it came on. Leading { state } steps set the scene up (the player next to the coin), and nothing is measured until they and one frame have run; what moved during the other steps is listed as a fact on its own line, and teleports are jumps between two watched frames, so a setup or a walk in the steps is never one. It shows whether each event a feel brief names (hits, clears, explosions, pickups, deaths, wins) reacts on screen, and whether anything teleports. To keep the play as a check, send the same steps to `interact` with `expect` and `save`.",
    inputSchema: { type: "object", properties: { steps: { type: "array", items: { type: "object" }, description: "Steps as for `interact`: a { state } setup, then the inputs that cause the event." }, frames: { type: "number", description: "Frames to watch after the steps (default 45)." } }, required: ["steps"] } },
  { name: "check", description: "Runs the game contract against the open game, each keypoint on a fresh page. When the project has a game contract, it shows which keypoints a change broke or fixed.",
    inputSchema: { type: "object", properties: {} } },
  { name: "perf", description: "Measures the open page's frame time (fps), draw calls, triangles and asset size against a budget (desktop by default): it is for a frame a reply reports over budget, or a user who asks about performance (stutter, low fps). To find what costs the frame, give `variants`: each is measured on a fresh page against the baseline, in this one call, with named objects hidden, a pixel ratio, code run with `renderer` and `scene` (shadows or antialias off, a material swapped), or a `query` the page loads with (\"noshadow&pr=0.5\", for switches the game reads at load); no reopening or reload code needed. Sampling waits until no element covers the canvas (a loading screen), up to 15 s of the page running, and the load line says what it waited for or sampled under. With `optimize: true` it instead tries the @paprika3d/three-runtime switches one at a time: `resolution` (lowers the pixel ratio while frames run over budget), `defaults` (pixel ratio capped at 2, shaders compiled up front, shadow maps redrawn only when a caster moves), `instancing` (still meshes that share a geometry and material drawn as one), `lod` (simpler versions of meshes over 10,000 triangles at a distance) and `dispose` (frees the GPU memory of removed objects). `instancing` and `lod` stay only when frames get faster or draw calls drop by 20%, the others unless they slow frames. A switch is reverted if a saved test that passed without it fails with it, and `defaults`, `instancing` and `dispose` also if they change the picture; a kept `resolution` or `lod` that changes it comes with before and after pictures. What it keeps goes in the project's game-runtime.json, which the runtime reads at every load, so it lasts until that file changes; it ends with the final `test` of game-tests.json when the project has one. On a game without the runtime it changes nothing and says how to import it.",
    inputSchema: { type: "object", properties: { budget: { type: ["string", "object"], description: "desktop, mobile, quest, site (a 3D website: first scene frame within 3 s on fast-4g unless `network` says otherwise, 1 MB of script, 4 MB of assets), or limits to override: { frameMs, assetMB, triangles, drawCalls, textureMax, pixelRatioMax, firstSceneFrameMs, scriptMB }." },
      variants: { type: "array", maxItems: 8, items: { type: "object", properties: { label: { type: "string" }, hide: { type: "array", items: { type: "string" }, description: "Object names to hide: any object's name, nested or not; a group's hides its children." }, pixelRatio: { type: "number" }, code: { type: "string" }, query: { type: "string" } } } },
      costs: { type: "boolean", description: "Also list the main scene's visible content by named group (an object goes by its nearest meaningful named ancestor, skipping generic GLB names like Mesh_0 or RootNode): triangles, those casting shadows, draw calls and texture MB, the 12 groups with the most triangles and the rest in one line. Counted, not timed, with no frustum culling; `variants` with `hide` times a group." },
      throttle: { type: "number", minimum: 1, maximum: 20, description: "Slow the page's JavaScript this many times, as on a weak laptop (4 is a typical one); GPU work is not slowed." },
      network: { ...NETWORK, description: NETWORK.description + " CPU `throttle` is separate." },
      ready: { type: "string", description: 'Chrome only. A synchronous page expression, e.g. "window.gameReady === true". Times the first cold-visit sample returning true after the first scene frame, at most 10 s after it. Defaults to broadband when no network or first-frame budget supplies one; with variants, measures the baseline only.' },
      optimize: { type: "boolean", description: "Try the runtime switches and keep those that help (above). Of the other fields it takes only `budget`." } } } },
  { name: "model_audit", description: "Inspects 3D model files (.glb, .gltf, and USD: .usd, .usda, .usdc, .usdz): megabytes, triangles, materials, each texture's size and format, and whether it uses Draco, meshopt and KTX2, for one file or every one under a folder (`path`, relative to cwd; the whole project when left out), read from the file itself with no decoder, so Draco and meshopt files report too. Then a one-line verdict on what a website or a Shopify listing judges a model on, against `target`: `site` (the site budget: 4 MB of assets, 200,000 triangles, 2048 px textures by area) or `shopify` (a GLB of about 4 MB with textures at most 2048 px on a side). `shrink` rewrites one .glb or .gltf smaller, without its textures or with each capped at a size (WebP), decimated to about a triangle count (welded or not), or without nodes named in `drop`, and replies with before and after (a USD file is not shrunk: convert it to GLB first); a failing file gets a Fix line when something here would help, mostly a shrink call: save a look first (`look` `save`), shrink, point the page at the new file, then `look` `compare`.",
    inputSchema: { type: "object", properties: { cwd: CWD, path: { type: "string", description: "A .glb, .gltf or USD file, or a folder to report every one under, relative to cwd." },
      target: { type: "string", enum: ["site", "shopify"], description: "What to judge the files against (site by default)." },
      shrink: { type: "object", properties: { textures: { anyOf: [{ const: false }, { type: "number" }] }, triangles: { type: "number" }, drop: { type: "array", items: { type: "string" } }, out: { type: "string" } }, description: "Rewrite the file smaller: textures false drops them all (geometry only), a number caps each texture's longer side at that many pixels (WebP); triangles decimates the whole file to about that many (meshoptimizer, sloppy where the mesh's triangles share no vertex; lossy, so compare a look after); drop removes the nodes with those names and their children (a fence, a plinth); out is the new file (<name>-opt.glb by default). Replies with before and after." } }, required: ["cwd"] } },
  { name: "model_run", description: "Runs JavaScript against the modelling scene: a three.js scene this server keeps between calls, apart from any page, for building a model in code as in Blender, then saving it as a .glb the page loads. The code is an async function body with THREE, BufferGeometryUtils (mergeGeometries, mergeVertices), scene, geo (Manifold, started: geo.Manifold, geo.CrossSection, geo.toGeometry(manifold), geo.toManifold(geometry), geo.boolean(op, a, ...b)), scatter, find(name), stats(target) (vertices, triangles, bounds, closed, volume, genus per mesh), load(path) (a .glb, .obj or .fbx from the project, an asset_search pick included, added to the scene and returned), save(path, object = scene) (a GLB under cwd; replies with its size and the line that loads it) and clear() in scope, and returns what it returns, as JSON, with up to 5 lines it logged. What it adds to scene stays for the next call and is saved to paprika3d/model/scene.glb after each run that changed it, so a restart loads it back; variables (a Manifold) do not last between calls. Manifold works in metres with Z up and angles in degrees; three is Y up. Name every object you make: model_look lists them by name. Search `asset_search` first for a character, vehicle, building, plant or prop; build here what no search finds or the design makes by rule, saying why in `searched`.",
    inputSchema: { type: "object", properties: { cwd: CWD, code: { type: "string", description: "An async function body, e.g. `const { Manifold, toGeometry } = geo; const m = Manifold.cube([1, 1, 1], true).subtract(Manifold.sphere(0.65, 48)); const mesh = new THREE.Mesh(toGeometry(m), new THREE.MeshStandardMaterial({ color: 0xb08050 })); mesh.name = \"block\"; scene.add(mesh); return stats(mesh)`." },
      file: { type: "string", description: "In place of `code`: a .js file under cwd holding such a body, run as it is now (e.g. tools/build-tree.js)." },
      searched: { type: "string", description: "Optional: why this is built in code (\"by design: terrain\"), logged for the critic." } }, required: ["cwd"] } },
  { name: "model_look", description: "Shows the modelling scene that `model_run` builds: one picture of it (or of `object`) from the front, right and top (orthographic, so sizes read true against the grid) and a three-quarter view, under a neutral studio light with a ground grid whose step it states, and one line per object: name, type, place, turn and scale, material (colour, roughness, metalness) and, for a mesh, triangles, size, whether it is closed, its volume and genus. With `object`, that object in full; with `cameras`, those views instead of the four.",
    inputSchema: { type: "object", properties: { cwd: CWD, object: { type: "string", description: "The name of an object in the modelling scene: frame the picture to it and list it in full." },
      cameras: { type: "array", maxItems: 9, description: "Up to 9 views in place of the four, each { label, position, lookAt } in the scene's metres (lookAt defaults to the middle of what is framed).", items: { type: "object", properties: { position: { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }, lookAt: { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }, label: { type: "string" } }, required: ["position", "label"] } },
      size: { type: "number", minimum: 256, maximum: 1568, description: "The picture's side in pixels (1024 by default, at most 1568)." } }, required: ["cwd"] } },
  { name: "unity_export", description: "Writes the open page's three.js scene, at the frame it is on, as a Unity 6 project: the GLB (three's GLTFExporter: meshes, hierarchy, names, PBR materials and textures, lights, animations, skins, instancing, the camera), glTFast as its importer, an editor script that builds the Unity scene from it on the first open (hidden objects, background, fog, ambient light), GameState.cs from __game.observe(), and PORTING.md: what does not carry over (custom shaders, sprites, compressed and canvas textures, environment maps; named in the reply) and what to port by hand (game loop, input, physics, UI, sound). Gameplay code is not converted. The GLB is loaded back in the page and counted; Unity is not run.",
    inputSchema: { type: "object", properties: { out: { type: "string", description: "The Unity project's folder, relative to the open project's folder (paprika3d/unity/<Name> by default); exporting again replaces the GLB and scripts and keeps the rest." },
      name: { type: "string", description: "The Unity asset folder and scene name (describe().name, or the project folder's, by default)." } } } },
  { name: "invariants", description: "Runs built-in checks any game must pass, no contract needed: the window.__game convention, plain-JSON observe(), setState round-trip, inputs change the state, no console errors, and the same inputs give the same state twice. Call it once the game opens and after any change to the game's state handling.",
    inputSchema: { type: "object", properties: {} } },
  { name: "test", description: "Reruns every check saved with `interact` `save` (game-tests.json) on the open page, each from a fresh reload at frame 0, one line each: `✓ pickup` or `✗ jump: player.y 1.4, expected ≥ 2`, each sent as progress when it finishes; a cancel, or the call's limit near, stops it between checks with the ones that ran. Use it after an edit that could break earlier features.",
    inputSchema: { type: "object", properties: { only: { type: "array", items: { type: "string" }, description: "The names of the saved checks to run alone, e.g. [\"pickup\"]; all of them by default." } } } },
  { name: "reference", description: "Reads a reference picture the page should match (a photo, artwork, mockup or screenshot in the project, e.g. refs/01.jpg) at full resolution, in one call and with no page open: `crop` [left, top, right, bottom] in the picture's pixels, enlarged up to 4× to fit 1280 px, with `grid` lines every N px labelled in the picture's own pixel coordinates (positions read off it go straight into the next call or the scene), and `sample` points, each answered as #rrggbb. With the page open, `compare: true` puts the picture, the page's look (from `camera` when given) and a difference picture side by side and says what share of pixels differ, overall and in a grid of regions (`cells` per side, 4 by default), with each `sample` point's colour on both, or that the canvas aspect is not the picture's. Use it to read a picture the page should match and to check the page against it.",
    inputSchema: { type: "object", properties: { cwd: CWD, file: { type: "string", description: "The picture's path, relative to cwd, or the name of a baseline saved with look { save } (compare the page with its earlier look)." },
      crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "[left, top, right, bottom] in the picture's pixels ([x, y, width, height] is read as such when right < left or bottom < top), trimmed to the picture; the whole picture when left out. With compare: that region of the picture and the same region of the page, enlarged side by side with their differences." },
      grid: { type: "number", description: "Gridline spacing in the picture's pixels (100 on a whole picture, 10 to 50 on a crop); none when left out." },
      sample: { type: "array", maxItems: 32, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Points [x, y] in the picture's pixels whose colour to return (the mean of 5 × 5 pixels); with compare, the page's colour at the same point too." },
      cells: { type: "number", minimum: 2, maximum: 16, description: "Regions per side for compare's differing-share grid (4 by default)." },
      compare: { type: "boolean", description: "Put the open page's look beside the picture with their differences; needs `open` first, and a canvas with the picture's aspect for the pixel comparison." },
      camera: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } } }, required: ["position"] }], description: "For compare: the page's look from this position (looking at lookAt) or from a camera by name, as `look`'s camera; left out, the picture's entry in refs/cameras.json when there is one, else the page's own camera." } },
      required: ["cwd", "file"] } },
  { name: "asset_search", description: "Searches the hosted paprika3d asset library over the network (assets.keeno.dev) for a ready-made model (" + MODELS + ", CC BY or CC0, as GLB and some as USD), PBR texture or HDRI sky, and puts the one you pick in the project with its loading code. A search answers one numbered line per hit (id, name, size, licence, preview image, and for CC BY models the author and source page when available) and a contact sheet: the hits' thumbnails in one row, numbered as the lines are. `pick` an id from it (or its start, when no other hit shown in this project starts so) to download the file into assets/ (public/assets/ with vite) and get the code that loads it, a model at real size (or `height` units tall) and credited in CREDITS.md. `not` lists ids that missed, which the library learns from, and searches again without them; `more` searches the same query again for the next hits. `image` (a picture in the project, with `crop` to cut one thing out of it) ranks models by how alike they look, for the thing a reference picture shows that words miss. Search it before building any character, creature, vehicle, building, prop, surface texture or sky in code (paprika-make's picking round). Detailed models (scans, PBR packs) rank above blocky low-poly and voxel kits unless the query or `style` asks for low-poly, flat-shaded or voxel. The library logs model searches, picks and rejections with the agent's name.",
    inputSchema: { type: "object", properties: { cwd: CWD, query: { type: "string", description: "What you need, e.g. \"wooden barrel\", \"mossy cobblestone\", \"sunset sky\"." },
      kind: { type: "string", enum: ["model", "texture", "hdri", "sprite"], description: "model by default. sprite searches 2D sprite sheets in a local asset pack manifest." },
      slot: { type: "string", description: "Local asset pack logical slot ID or prefix/wildcard (e.g. \"hero.primary\", \"board.*\")." },
      style: { type: "string", enum: ["stylized", "realistic", "low-poly", "sci-fi", "scanned", "toon", "voxel"], description: "Models only. low-poly or voxel (or those words in the query) puts the blocky kits first; otherwise they rank last. Left out, the project's LOOK.md Assets line sets it, and maxTris, when it names them." },
      type: { type: "string", enum: ["character-humanoid", "creature-animal", "container", "decoration", "prop", "vehicle", "sci-fi-tech", "food", "weapon", "interior-furniture", "building", "architecture-part", "clothing-accessory", "foliage-plant", "tree", "rock-terrain", "environment-scene", "tool", "electronics", "sign-ui"], description: "Models only." },
      maxTris: { type: "integer" }, animated: { type: "boolean", description: "Models only: true for models with animation clips." }, rigged: { type: "boolean", description: "Models only: true for models with a skeleton, which a character that must sit, hold something or move its limbs needs. A hit's line says rigged or animated; one that says neither is a static mesh whose pose cannot change." },
      not: { type: "array", items: { type: "string" }, description: "Ids from the last search to reject." },
      more: { type: "boolean", description: "With the same query: the next hits, past every one it has shown, none of them rejected." },
      image: { type: "string", description: "Models only: a picture under cwd (refs/01.jpg) or a look baseline's name, to rank models by how alike they look to it (with query, by both); the reply shows the image searched with." },
      crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "With image: [left, top, right, bottom] in the picture's pixels, as `reference` reads them: the one thing to find, cut out of the scene." },
      sheet: { type: "boolean", description: "false leaves out the contact sheet, the picture of the shown hits' thumbnails in one row, numbered as the lines are (on by default)." },
      save: { type: "string", description: "Also save the contact sheet to this .jpg under cwd." },
      pick: { type: "string", description: "An id to download, or the start of one that no other hit shown in this project (in any session) starts with." }, height: { type: "number", description: "With pick: scale a model to this many units tall." },
      textures: { type: "boolean", description: "With pick: false saves a model's geometry only, every texture dropped (for a model you colour or texture yourself)." },
      snippet: { type: "string", enum: ["r3f"], description: 'With a GLB model pick: "r3f" returns a React Three Fiber JSX loader component instead of plain three.js.' },
      format: { type: "string", enum: ["glb", "usd"], description: "Models only. In a search, only models with a file of this format; with pick, the file to download: a model with both is saved as its GLB unless this is usd, and one with only a USD file (.usdz) as that, loaded with three's USDLoader (r183 or later)." },
      model: { type: "string", description: "Optional: your own model name, e.g. \"claude-opus-5-5\", sent with library searches and picks, so the library can learn which agents its picks suit; nothing else about the session." } }, required: ["cwd"] } },
  // paprika-make's picture sheets and the image and 3D key check; paid only with a provider named
  { name: "sheet", description: "Picture sheets and generated assets for paprika-make. `check: true` names configured providers (never key values), project jobs and brief gaps. Without a provider, compose a free sheet in Chrome. With a provider and prompt, make a look board or start a concept/reference art, turnaround, texture or image-to-GLB job, billed to the person's key. Scenario, fal, Gemini (Nano Banana 3) and OpenAI (GPT Image 2) can generate pictures without references. Gemini and OpenAI need API keys, not subscription sign-ins. Use only approved references, never refs/study/. Details: paprika3d://skills/paprika-make/sheets.md.",
    inputSchema: { type: "object", properties: { cwd: CWD, check: { type: "boolean", description: "Name the keys found, the recommendations, the jobs and, for a project with a brief, what the brief and its sheets lack (read from the project's files); nothing is made or sent." },
      remember: { type: "string", enum: ["yes", "ask"], description: "\"yes\" keeps the person's yes to picture sheets across projects; \"ask\" forgets it." },
      pictures: { type: "array", maxItems: 12, items: { type: "object", properties: { file: { type: "string" }, crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4 }, label: { type: "string" } }, required: ["file"] }, description: "Local pictures under cwd, each with an optional crop [left, top, right, bottom] and label (e.g. style or subject); 3D uses the first picture only." },
      palette: { type: "array", maxItems: 12, items: { anyOf: [{ type: "string" }, { type: "object", properties: { hex: { type: "string" }, label: { type: "string" } }, required: ["hex"] }] }, description: "#rrggbb swatches, each with an optional name." },
      notes: { type: "string", description: "One line under the free sheet." }, title: { type: "string" },
      out: { type: "string", description: "The free sheet's .png or .jpg under cwd." },
      provider: { type: "string", description: "A provider `check` found, or \"auto\"." },
      kind: { type: "string", enum: ["look", "board", "turnaround", "concept", "texture", "model"], description: "look is free; board and turnaround save under refs/sheets, concept under refs/generated, texture and model under assets/generated." },
      prompt: { type: "string", description: "With a provider: what to make." },
      name: { type: "string", description: "With a provider: the file's name." },
      rig: { type: "boolean", description: "With kind model and a provider that rigs (meshy): once the model lands, bind a skeleton to it and add walk and run clips (<name>-rigged.glb, <name>-walk.glb, <name>-run.glb), for a humanoid character." },
      height: { type: "number", description: "With rig: the character's height in metres, 1.7 by default." },
      seed: { type: "integer", minimum: 0, maximum: 4294967295, description: "Optional repeatable seed for fal; not all models honor it." },
      model: { type: "string", description: "With a provider: a model compatible with the default endpoint's input and output." } }, required: ["cwd"] } },
  // in both builds (2026-10-25)
  { name: "publish", description: "Publishes at https://<slug>.paprika3d.app (public; preview, invite-only), only when asked; never for another host. Never read or print ~/.config/paprika3d/credentials.json.",
    inputSchema: { type: "object", properties: { cwd: CWD, slug: { type: "string", description: "Subdomain (default: project)." }, model: { type: "string", description: "Your model." }, rotate: { type: "boolean", description: "Rotate key only." },
      playtest: { type: "boolean", description: "Also a 7-day link with Feedback button." }, feedback: { type: "boolean", description: "Read feedback only." }, email: { type: "string", description: "Request invite." } }, required: ["cwd"] } },
];
// every page tool takes the name of the game it works on (named games, at Slot below)
const GAME = { type: "string", description: "The name the game was opened under with the `open` tool, to act on (\"main\" by default; a subagent uses its own)." };
for (const t of TOOLS) if (!["contract", "asset_search", "model_audit", "model_run", "model_look", "sheet", "publish"].includes(t.name)) (t.inputSchema.properties as Record<string, unknown>).game = GAME;
// MCP tool annotations: a client may run a read-only tool without asking, and ask before one that reaches outside this
// machine. Read-only is only what never changes the project or the page's state for the next call: `test`, `check` and
// `invariants` play the game (a saved test's steps can post to a server), `look` (`save`, named cameras) and
// `model_audit` (`shrink`) can write into the project. Open world is every tool that loads, reloads or runs page or model
// code, since that code may fetch: all but the two that only read files.
const READ_ONLY = ["observe", "model_look"];
const CLOSED_WORLD = ["contract", "model_audit"];
for (const t of TOOLS) (t as { annotations?: object }).annotations = { readOnlyHint: READ_ONLY.includes(t.name), openWorldHint: !CLOSED_WORLD.includes(t.name) };
// the contract loop adds the contract and its check, the lean loop the spec-free invariants; enterprise mode hides outbound tools
const HIDDEN = [...CONTRACT ? [] : ["contract", "check"], ...LEAN ? [] : ["invariants"], ...enterpriseHiddenTools()];
const LOOP_NOTES: Record<string, string> = CONTRACT ? { open: " When cwd holds a game contract, the initial open includes a contract check; reopening the same project skips it.", perf: " With optimize, it ends with the final `check` of the whole contract." } : {};
const LISTED = TOOLS.filter(t => !HIDDEN.includes(t.name)).map(t => LOOP_NOTES[t.name] ? { ...t, description: t.description + LOOP_NOTES[t.name] } : t) as object[];
// `send_feedback` (src/telemetry.ts), in both builds (hidden in enterprise mode)
if (PUBLISHED && !HIDDEN.includes(REPORT_TOOL.name)) LISTED.push(REPORT_TOOL); // with telemetry off it refuses in words
// The compact list (PAPRIKA3D_TOOLS=core): tools/list holds the tools every page needs and `more_tools`, which adds a
// group of the others and tells the client the list changed. The full list is about 36,000 characters in every session
// and the core one about 15,000; the full one stays the default until a benchmark run shows what the short one costs.
// A tool that is not listed still answers by name, for a client that never reads the list again.
const COMPACT = process.env.PAPRIKA3D_TOOLS === "core";
const GROUPS: Record<string, { tools: string[]; for: string }> = {
  tune: { tools: ["feel", "perf"], for: "how the controls feel in numbers, and frame time, draw calls and triangles against a budget" },
  models: { tools: ["model_audit", "model_run", "model_look"], for: "a GLB's size and triangles, and building a model in code and looking at it" },
  assets: { tools: ["reference", "asset_search", "sheet"], for: "reading reference pictures, the library of free models, textures and skies, picture sheets and generated models" },
  export: { tools: ["unity_export"], for: "the scene as a Unity project" },
};
const shown = new Set<string>();
const MORE_TOOL = { name: "more_tools", title: "More tools",
  description: `This list holds the paprika3d tools every page needs; the others come in groups, and \`group\` adds one to the list: ${Object.entries(GROUPS).map(([k, g]) => `${k} (${g.tools.join(", ")}: ${g.for})`).join("; ")}.`,
  inputSchema: { type: "object", properties: { group: { type: "string", enum: Object.keys(GROUPS), description: "The group to add to the tool list." } }, required: ["group"] },
  annotations: { readOnlyHint: true, openWorldHint: false } };
const listed = () => !COMPACT ? LISTED : [...(LISTED as { name: string }[]).filter(t => !Object.entries(GROUPS).some(([k, g]) => g.tools.includes(t.name) && !shown.has(k))), MORE_TOOL];
/** Tells the client the tool list changed; set by `serve`. */
let listChanged = () => {};
function moreTools(a: Record<string, any>): Result {
  const g = typeof a?.group === "string" && Object.hasOwn(GROUPS, a.group) ? GROUPS[a.group] : undefined; // ["models"] is not a group: it would index as one and never show
  if (!g) { refusedAs("invalid value"); return fail(`more_tools: no group "${a?.group}"; one of ${Object.keys(GROUPS).join(", ")}`); }
  if (!shown.has(a.group)) { shown.add(a.group); listChanged(); }
  const visible = g.tools.filter(t => !HIDDEN.includes(t));
  return text(`Added to the tool list: ${visible.join(", ")}. A client that does not show them still reaches each by name; PAPRIKA3D_TOOLS=full in the server's environment lists every tool from the start.`);
}

const described = new Map<string, string>(); // the last open's describe() per project and URL
let client = "unknown"; // the MCP client's name/version from initialize, sent to the asset library
let control: Server | null = null, shots = 0, chrome: Promise<Browser> | undefined;
/** The server has begun to close (`serve`'s stop): an `open` still under way registers nothing and closes its page. */
let stopped = false;
/** Named games: every page tool takes `game`, a name ("main" when left out), and `open` under a new name opens a page of
    its own beside the others, so a subagent can play and look while the lead's page stays as it was (AA-3D: leads forbade
    their subagents the tools, a "single shared instance", and the subagents rebuilt them in Playwright, 151 Bash calls in
    one cell). Each name has a slot with its own queue of calls: calls for one game run one at a time, and calls for
    different games run at once, since their Chrome pages are independent (#206: 70 of 185 minutes in the longest calls
    was waiting behind other agents' calls). S() is the slot of the call that is running. */
/** A socket /check request (waiting or running) on a slot. Background checks (`edit` or `hook: true`) are cancellable
    when `open` arrives or when all waiting HTTP clients disconnect. */
type HookCheck = {
  game: Game; ci?: boolean; tests?: boolean; faults?: boolean; edit?: Edit;
  background: boolean; latest: number; waiters: number; controller: AbortController;
  result: ReturnType<typeof runCheck>;
};
type Slot = {
  name: string; game: Game | null; cwd: string;
  /** a Godot, Unity or Unreal game opened through its bridge (src/native.ts), in place of a page */
  native?: NativeGame | null;
  /** `open`'s arguments for the open game, to open it again when its Chrome is gone. */
  opened: Record<string, any>;
  /** the source fingerprint the open page was loaded from */
  loadedPrint: string;
  used: number;
  /** the slot's calls, one after another, and the ones queued or running, in order */
  calls: Promise<unknown>; queued: { name: string }[];
  /** the running call's playing.json, removed when it answers (also when it is given up as hung) */
  playing: string | null;
  /** a socket /check queued behind other work and not started yet, for per-game coalescing */
  waiting: HookCheck | null;
  /** active or waiting background hook checks on this slot, aborted when `open` arrives */
  activeBg: Set<HookCheck>;
  /** an `open` is running for it */
  opening?: boolean;
  /** another game's `open` is closing it to make room */
  closing?: boolean;
};
const slots = new Map<string, Slot>();
/** Open games one server holds: every agent of a session shares them, so 4 thrashed with five to eight subagents on one
    laptop (81 games closed under their agents, 2026-11-30). One per 6 GB of memory, 4 to 12; PAPRIKA3D_MAX_GAMES sets it. */
export const maxGames = (mem: number, env: string | undefined) => Number(env) >= 1 ? Math.floor(Number(env)) : Math.min(12, Math.max(4, Math.floor(mem / (6 * 2 ** 30))));
const MAX_GAMES = maxGames(totalmem(), process.env.PAPRIKA3D_MAX_GAMES);
/** A game used this recently is not closed for another: two agents reopening theirs in turn closed each other's 24 times
    in seven minutes (2026-11-30). PAPRIKA3D_KEEP_RECENT_MS sets it (0: the one used longest ago closes, whenever). */
const KEEP_RECENT_MS = process.env.PAPRIKA3D_KEEP_RECENT_MS !== undefined ? Number(process.env.PAPRIKA3D_KEEP_RECENT_MS) || 0 : 120_000;
/** The slot named `name`, made empty when there is none yet. */
function slotOf(name: string): Slot {
  let s = slots.get(name);
  if (!s) slots.set(name, s = { name, game: null, cwd: "", opened: {}, loadedPrint: "", used: 0, calls: Promise.resolve(), queued: [], playing: null, waiting: null, activeBg: new Set() });
  return s;
}
/** Cancels any active or queued background hook checks on `s` so an arriving `open` or close proceeds cleanly. */
function abortBg(s: Slot) {
  for (const bg of s.activeBg) bg.controller.abort();
  if (s.waiting?.background) s.waiting = null;
}
/** Launches the shared Chrome when it is not running. One check at a time: two games' calls that both found none each
    launched one, and the first was never closed. */
let chromeCheck: Promise<void> | undefined;
const sharedChrome = () => chromeCheck ??= (async () => { if (!(await chrome?.catch(() => null))?.connected) chrome = launchChrome(); })().finally(() => { chromeCheck = undefined; });
const running = new AsyncLocalStorage<Slot>();
const S = () => running.getStore() ?? slotOf("main");
/** The main game, which a hook check that names no game runs on. */
const mainGame = () => slotOf("main");
/** The slot whose game is `g`. */
const slotFor = (g: Game) => [...slots.values()].find(s => s.game === g);
const token = randomBytes(24).toString("hex");

/** A screenshot of the page as it is, for a run that made no picture of its own (every recorded run needs one). */
async function shot(g: Game, kind: string) {
  const path = join(g.runDir, `${kind}-${++shots}.png`);
  await g.page.screenshot({ path });
  return path;
}

const RUNTIME = resolve(import.meta.dirname, "../runtime/dist/index.js");
/** Puts the built @paprika3d/three-runtime in the project as three-runtime.js, only once `perf` with optimize needs it, so the agent imports it without copying it out of
    the plugin (Claude Code refuses that copy as a sensitive file, and the agent then reads a 110 KB bundle into its context). */
function ensureRuntime(dir: string) {
  const to = join(dir, "three-runtime.js");
  if (existsSync(RUNTIME) && (!existsSync(to) || !readFileSync(to).equals(readFileSync(RUNTIME)))) { mkdirSync(dir, { recursive: true }); copyFileSync(RUNTIME, to); }
  // the runtime always fetches ./game-runtime.json; without it every page load logs a 404 in the console
  if (!existsSync(join(dir, "game-runtime.json"))) writeFileSync(join(dir, "game-runtime.json"), "{}\n");
  return `The runtime layer is at ${to}: import { install } from "./three-runtime.js" (or "../three-runtime.js" from src/) and call install() before making the renderer. Never read or edit that file; the harness keeps it current.`;
}
/** `perf` with optimize on a page that does not import the runtime layer: the layer is put in the project and the reply
    says how to import it. First, the saved visual checks of this page (`tests`, null with none to guard the run) must
    each have their picture's verdict, as before any switch (optimize.ts blindChecks): put in before that, the layer
    replaced three-runtime.js and made game-runtime.json for a run the guard then refused. Checks of the state alone
    run nothing here. */
export async function offerRuntime(g: Game, cwd: string, tests: Contract | null): Promise<Result> {
  if (tests?.keypoints.some(k => k.expectVisual)) {
    // the last check leaves the page where it ended, so the next call reloads it
    const blind = blindChecks(tests, await check(g, tests, { cwd, tests: true }).finally(() => owed.add(g)));
    if (blind) return fail(blind);
  }
  return text(`The runtime layer is not installed in this game, so no switch can be tried. ${ensureRuntime(cwd)} \`perf\` with optimize: true tries the switches once the reopened page imports it.`);
}

const BUNDLES = ["geo/dist/geo.js", "fx/dist/fx.js", "fx/dist/fx.d.ts", "fx/dist/navmesh.js"].map(f => resolve(import.meta.dirname, "..", f));
/** game-state's built files, which the skill has the agent copy: `${CLAUDE_PLUGIN_ROOT}` exists only in Claude Code, so `open` names them. */
const STATE_DIST = resolve(import.meta.dirname, "..", "state/dist");
const MP_DIST = resolve(import.meta.dirname, "..", "mp/dist");
/** Puts the built @paprika3d/game-geo and @paprika3d/game-fx in the project as geo.js, fx.js, fx.d.ts and navmesh.js on every `open`, so games import them from the project,
    never over a newer copy (one from a dev build); returns the names it wrote and those it kept, with their versions. */
function ensureBundles(dir: string): { wrote: string[]; kept: { name: string; have: string; ours?: string }[] } {
  const wrote: string[] = [], kept: { name: string; have: string; ours?: string }[] = [];
  for (const from of BUNDLES) {
    const to = join(dir, basename(from));
    if (!existsSync(from)) continue;
    const ours = readFileSync(from), have = existsSync(to) ? readFileSync(to) : null;
    if (have?.equals(ours)) continue;
    const [h, o] = [have, ours].map(b => b ? bundleVersion(b.subarray(0, 200).toString()) : undefined);
    if (have && newerBundle(h, o)) { kept.push({ name: basename(from), have: h!, ours: o }); continue; }
    mkdirSync(dir, { recursive: true }); copyFileSync(from, to); wrote.push(basename(from));
  }
  return { wrote, kept };
}

/** One line on what the project holds, so the agent need not ls it or read package.json before writing. */
function projectSummary(dir: string): string {
  const files = readdirSync(dir).filter(f => !["node_modules", "paprika3d", ".git", "bun.lock", "package-lock.json"].includes(f));
  const installed = ["three", "vite", "@react-three/fiber", "@dimforge/rapier3d-compat"].filter(p => existsSync(join(dir, "node_modules", p)));
  return `Project folder holds: ${files.join(", ") || "nothing yet"}. Installed: ${installed.join(", ") || "nothing (no node_modules)"}.`;
}

/** The issued contract with the digest of the bytes it was read from (`loadChecks`), or null. */
const issuedOrNull = (dir: string, ci = false) => { if (!CONTRACT) return null; try { return loadChecks(dir, { ci }); } catch { return null; } };
const contractOrNull = (dir: string, ci = false) => issuedOrNull(dir, ci)?.contract ?? null;
const TESTS = { ci: true, file: "game-tests.json" };

/** Runs the project's contract on the game, records the run in state.json and Paprika, and returns the runner text and
    whether the failing keypoints differ from the check recorded before this one. */
// The last full result per open game, by everything a check's result depends on: the sources and the binary assets'
// sizes and times (fingerprint with assets), the contract as loaded (the file is not read twice), the page's config (seed and runtime switches) and ci.
// The harness is deterministic, so a second check of the same key gives the same result; the agent's `check` right
// after the hook's own check of an edit (the skill asks for both) answers from here instead of running every keypoint.
const lastFull = new WeakMap<Game, { key: string; at: string; r: CheckResult & { changed: boolean } }>();
// games the after-edit hook's check reloaded: the agent's next call says so, or a zoom after it saw frame 1 with no word why
const hookReset = new WeakSet<Game>();
// games whose hook check paused between its keypoints for an agent's call: that call says the check goes on after it
const hookPaused = new WeakSet<Game>();
// the Lighting and Surfaces lines the hook's next fault recheck compares with: the agent's last look from the game's own
// camera (noteTest), or the last recheck
const hookFaults = new WeakMap<Game, { frame?: number; lines: string[] }>();
// the sources each game's page ran at its last look (noteTest): a look on other sources follows an edit, which can close a fault line
const lookPrint = new WeakMap<Game, string>();
const edited = (g: Game) => lookPrint.has(g) && lookPrint.get(g) !== slotFor(g)?.loadedPrint;
// games a sheet or `test` left at its last moment instead of reloading: the next call reloads first, unless it reloads first
// anyway (selfFresh), so a sheet or `test` after one saves a reload (one of a sheet's 4 to 7, of a 4-check test's 5)
const owed = new WeakSet<Game>();
const selfFresh = (name: string, a: Record<string, any>) => name === "test" || name === "look" && !!(a.sheet || a.viewports || a.scroll || a.opening);
// the page of g now runs the sources of print
function loadedFrom(g: Game, print: string) { const s = slotFor(g); if (s) s.loadedPrint = print; }
type Faults = CheckReply["faults"];

/** A check's last reload, so the agent's next call starts at frame 0. Notes that the page runs the sources of `print`
    unless they changed meanwhile (`stale`), so that call does not reload a second time; with `faults`, the Lighting and
    Surfaces lines on the fresh page against the agent's last look from the game's own camera or the last recheck, when
    that was at the same frame (a look after play is never compared with frame 0), and none from a page the reload broke. */
async function reloadAfter(g: Game, dir: string, print: string, opts: { hook?: boolean; faults?: boolean }): Promise<{ stale: boolean; faults?: Faults }> {
  const first = (e: string) => e.split("\n")[0], had = new Set(g.errors.map(first));
  const ok = await g.reload().then(() => true, () => false);
  if (ok) owed.delete(g);
  if (opts.hook) hookReset.add(g);
  // a page that drew nothing has no lines: no fault change at all, never every line closed
  const now = opts.faults && ok ? await faultsNow(g).catch(() => null) : null;
  const stale = fingerprint(dir) !== print;
  if (ok && !stale) loadedFrom(g, print);
  // nor a page the edit broke, which keeps the baseline: a typo that throws after the floor is built leaves the rug's line
  // missing. An error the page gives on every load (the same first line each time) is not the edit's.
  if (!now || g.errors.some(e => !had.has(first(e)))) return { stale };
  const base = hookFaults.get(g), d = base && base.frame === now.frame ? faultDiff(base.lines, now.lines, now.partial) : null;
  hookFaults.set(g, { frame: now.frame, lines: d?.kept ?? now.lines });
  return { stale, faults: { closed: d?.closed ?? [], opened: d?.opened ?? [], open: now.lines } };
}

/** A paused check with the check it was (runCheck's `key`: its sources, the check file's bytes, the keypoints, the
    page's config), so the turn that goes on resumes only that check: resumed on a threshold edited meanwhile, the
    keypoints already run were recorded as passing predicates they never ran. */
type Resume = Paused & { key?: string };

/** With `yieldTo` (the hook's check), it pauses before a keypoint or the fault recheck when an agent's call waits, and
    returns `paused`, which `resume` goes on from. `result` is a check already run on the check file whose digest is
    `ran`; it is run again when that file has changed since. */
export function runCheck(g: Game, dir: string, opts: { edit?: Edit; ci?: boolean; result?: CheckResult | null; ran?: string; reload?: boolean; tests?: boolean; hook?: boolean; faults?: boolean; yieldTo?: () => boolean; signal?: AbortSignal; resume?: Resume; restart?: boolean;
  progress?: (done: number, total: number, line: string) => void; stop?: (meanMs: number) => string; /** saved checks to run alone */ only?: string[] } = {}): Promise<CheckResult & { changed: boolean; drew?: string; faults?: Faults; paused?: Resume; cancelled?: boolean; aborted?: boolean; abortedReason?: string }> {
  return g.queue(async () => {
    const cancelled = (print = "", outcomes: CheckResult["outcomes"] = [], durationMs = 0) =>
      opts.hook
        ? ({ passed: 0, failed: 0, outcomes, durationMs, fingerprint: print, text: "", changed: false, cancelled: true as const })
        : ({ passed: 0, failed: 0, outcomes, durationMs, fingerprint: print, text: `Stopped: ${opts.signal?.reason === "cancelled" ? "the call was cancelled" : "the call reached its time limit"}.`, changed: false, aborted: true as const, abortedReason: String(opts.signal?.reason ?? "aborted") });
    if (opts.signal?.aborted) return cancelled();
    // the saved checks (game-tests.json) when asked for, or when the project has them and no contract (the CLI's check after an edit)
    const tests = opts.tests ?? (!existsSync(join(dir, "game-contract.json")) && existsSync(join(dir, TESTS.file)));
    // no saved checks to rerun (a fresh install's project; a contract, which the plugin never runs, is skipped too): the
    // hook's check is its fault recheck alone, with no keypoint and no Paprika row, recorded as a check of nothing so the
    // hook skips the sources it saw
    if (opts.faults && !tests) {
      const start = Date.now(), print = fingerprint(dir);
      if (opts.signal?.aborted) return cancelled(print);
      // a page that already runs these sources (the agent's own call reached the server first and reloaded) is not
      // reloaded: that would reset what the agent did since (it may have played to frame 300), and its own look compares
      const ran = slotFor(g)?.loadedPrint === print;
      if (!ran && opts.yieldTo?.()) return { passed: 0, failed: 0, outcomes: [], durationMs: 0, fingerprint: print, text: "", changed: false, paused: { print, outcomes: [], stepped: { ms: 0, frames: 0 }, wait: { on: true }, ms: 0 } };
      const after = ran ? null : await reloadAfter(g, dir, print, opts);
      if (opts.signal?.aborted) return cancelled(print, [], Date.now() - start);
      lastFull.delete(g); // no saved checks now: a result kept from when there were is none for the same bytes put back
      // asked under the state lock: this look at no checks never replaces a check of saved checks put back meanwhile
      // (another server's, recorded first), nor stands for sources edited since (walked again only after a wait for the lock)
      await noteRun(dir, print, { ts: new Date().toISOString(), kind: "check", passed: 0, failed: 0, durationMs: Date.now() - start, failing: [] },
        { current: waited => !after?.stale && !existsSync(join(dir, TESTS.file)) && !(waited && fingerprint(dir) !== print) });
      return { passed: 0, failed: 0, outcomes: [], durationMs: Date.now() - start, fingerprint: print, text: "", changed: false, faults: after?.faults };
    }
    // first: a hand-edited contract is refused even when nothing else changed. Read once: `checks` is the digest of the
    // bytes these keypoints came from, which the result is recorded with
    const file = tests ? TESTS.file : "game-contract.json";
    let read: ReturnType<typeof loadChecks>;
    try { read = loadChecks(dir, tests ? TESTS : { ci: opts.ci }); }
    catch (e) {
      if (e instanceof MissingChecks && tests && !opts.hook) request.getStore()?.usage?.note("testEmpty");
      // removed or no longer loadable: no result is this file's any more, so the same bytes put back are checked again
      // asked again under the lock: a check recorded meanwhile for the file as it is now (put back) is kept, and the one
      // seen here is forgotten even with its bytes back by then, since no check has run after this error (forgetCheck)
      lastFull.delete(g);
      const seen = readState(dir);
      if (seen.lastCheck?.checks?.file === file) await forgetCheck(dir, file, seen).catch(() => {});
      throw e;
    }
    const { contract: loaded } = read;
    // a check saved on another page of the project is not run here, where it could only fail
    const page = pageOf(g.homeUrl ?? g.url), { contract: all, elsewhere } = tests ? onPage(loaded, page) : { contract: loaded, elsewhere: {} };
    // so the saved checks' result is this page's: the hook checks another page of the same file again
    const checks = tests ? { ...read.checks, page } : read.checks;
    const unknown = (opts.only ?? []).filter(id => !all.keypoints.some(k => k.id === id));
    if (unknown.length) throw new Error(`test: no saved check ${unknown.join(", ")}; the saved checks are ${all.keypoints.map(k => k.id).join(", ")}`);
    const contract = opts.only ? { ...all, keypoints: all.keypoints.filter(k => opts.only!.includes(k.id)) } : all;
    const print = fingerprints(dir, { assets: true });
    if (opts.signal?.aborted) return cancelled(print.sources);
    // the check file's digest too: other bytes that give the same keypoints here (a check saved on another page) run
    // again, so the last check is recorded for the bytes the hook compares with
    const key = [print.sources, print.assets, checks.digest, JSON.stringify(contract), JSON.stringify(g.config), !!opts.ci, tests].join("|");
    const memo = lastFull.get(g);
    // only while state.json still holds it as the last check: another process that found the check file broken or gone
    // forgot it there, and the same bytes put back are checked again (one small read, no walk)
    const durable = () => { const l = readState(dir).lastCheck; return l?.fingerprint === print.sources && l.checks?.file === checks.file && l.checks.digest === checks.digest && l.checks.page === checks.page; };
    if (memo?.key === key && durable()) { if (owed.delete(g)) await g.reload(); return { ...memo.r, changed: false, text: `${memo.r.text}\n(these sources were already checked at ${memo.at}, by the after-edit hook or an earlier call, so this is that result)` }; }
    // `result`: a check `perf` with optimize already ran on these sources with the switches it kept, recorded instead of
    // run again; one run on a contract issued again since (`ran` is not this file's digest) is no result for this one
    const given = opts.result && opts.ran === checks.digest ? opts.result : null;
    const runsDir = process.env.PAPRIKA3D_RUNS_DIR?.trim() ? resolve(process.env.PAPRIKA3D_RUNS_DIR.trim()) : undefined;
    const r: CheckResult & { paused?: Paused; stopped?: string; cancelled?: boolean } = given ?? await check(g, contract, { cwd: dir, print: print.sources, tests, yieldTo: opts.yieldTo, signal: opts.signal, cancelSilent: !!opts.hook, resume: opts.resume?.key === key ? opts.resume : undefined, restart: opts.restart, progress: opts.progress, stop: opts.stop, runsDir });
    if (r.cancelled) {
      if (r.outcomes.length) owed.add(g);
      return cancelled(r.fingerprint || print.sources, r.outcomes, r.durationMs);
    }
    const aborted = Boolean(opts.signal?.aborted);
    const abortedReason = aborted ? String(opts.signal?.reason ?? "aborted") : undefined;
    // paused for an agent's call: the page is left where a keypoint left it, so that call reloads first and says why
    if (r.paused) { if (r.outcomes.length) { owed.add(g); if (!r.paused.edited) hookPaused.add(g); } return { ...r, paused: { ...r.paused, key }, changed: false }; }
    // saved checks that ran their keypoints played the game: the Stop hook said the final version was never
    // played when `test` or the hook's rerun was the last call after an edit
    if (tests && !given && r.outcomes.length) noteTest(g);
    // a passing check has no picture of its own: its run.json goes in the run folder, and no check-N.png piles up after every edit
    const picture = r.outcomes.find(o => o.picture)?.picture ?? g.runDir;
    // the last keypoint left the page in its arranged state (a dead snake); the agent's next observe, act or look starts
    // from frame 0, as `open` says (`reload: false`: the CLI check, whose process exits next; skip reload on cooperative abort)
    const after = !given && opts.reload !== false && !aborted ? await reloadAfter(g, dir, r.fingerprint, opts) : null;
    // a result for sources that changed while it ran is not the last check: the edit that changed them gets its own
    // a run stopped partway (cancelled, its limit near) is no result for these sources: the hook and the next `test` run them all
    const stale = after?.stale ?? fingerprint(dir) !== r.fingerprint, part = !!r.stopped || !!opts.only || aborted;
    if ((opts.reload === false || aborted) && !given) { owed.add(g); if (!stale && !aborted) loadedFrom(g, r.fingerprint); } // its keypoints' reloads ran these sources
    // nor is one whose check file changed while it ran (a check saved or a threshold edited meanwhile): asked under the
    // state lock, so the result is recorded as the last check only for the bytes it ran. A lock that was waited for
    // (`waited`) leaves time for an edit after the comparison above, so only then are the sources walked again (`late`).
    // A stale run is refused there too, with or without a failing set, so it counts no iteration (noteRun)
    let same = true as boolean, late = false as boolean;
    const state = await noteRun(dir, r.fingerprint, { ts: new Date().toISOString(), kind: "check", passed: r.passed, failed: r.failed, durationMs: r.durationMs,
      failing: part ? undefined : r.outcomes.filter(o => o.outcome !== "passed").map(o => o.id) },
      { ...checks, current: waited => !stale && (same = checksDigest(dir, checks.file) === checks.digest) && !(late = waited && fingerprint(dir) !== r.fingerprint) });
    const full = !stale && !part && same && !late;
    const rpc = request.getStore();
    if (rpc?.tool === "test" && !opts.hook && rpc.usage) {
      rpc.testOutcome = !full || r.outcomes.length !== contract.keypoints.length ? "testIncomplete"
        : !r.outcomes.length ? "testEmpty" : r.failed ? "testFailed"
        : r.passed === r.outcomes.length && r.outcomes.every(o => o.outcome === "passed") ? "testPassed" : "testIncomplete";
    }
    const { line: drew, ...on } = drewOn(g);
    recordRun({ cwd: dir, kind: "check", picture, contractHash: state.contractHash, passed: r.passed, failed: r.failed, outcomes: r.outcomes, drew: on,
      durationMs: r.durationMs, iteration: state.iterations, elapsedMs: state.issued ? Date.now() - Date.parse(state.issued) : 0, fingerprint: r.fingerprint, edit: opts.edit });
    const away = elsewhereLine(elsewhere, page);
    const out = { ...r, drew, text: `${r.text}${away && `\n${away}`}${stale || late ? "\nstale: the sources changed while this check ran; run it again" : same ? "" : `\nstale: ${checks.file} changed while this check ran; run it again`}`, changed: full && !!state.lastCheck?.changed, ...(aborted ? { aborted: true as const, abortedReason } : {}) };
    if (full) lastFull.set(g, { key, at: `${new Date().toTimeString().slice(0, 8)} local time`, r: out });
    return after?.faults ? { ...out, faults: after.faults } : out; // kept out of lastFull: a repeat of these sources closes nothing
  });
}

/** Records a look or perf run, which has no keypoints. */
async function recordPlain(kind: string, picture: string, durationMs: number, extra: Partial<Run> = {}) {
  const cwd = S().cwd, print = fingerprint(cwd);
  const state = await noteRun(cwd, print, { ts: new Date().toISOString(), kind, passed: 0, failed: 0, durationMs });
  recordRun({ cwd, kind, picture, contractHash: state.contractHash, passed: 0, failed: 0, outcomes: [], durationMs, iteration: state.iterations,
    elapsedMs: state.issued ? Date.now() - Date.parse(state.issued) : 0, fingerprint: print, ...extra });
}

/** Answers the hook's CLI: `POST /check` with `{ token, game?, edit?, hook?, ci?, tests?, faults? }` runs a check (of the saved checks
    with `tests`, then a recheck of the fault lines with `faults`) on the queue of the game named `game` ("main" when left
    out). Background hook checks (`edit` or `hook: true`) are cancellable when `open` arrives or all waiters disconnect.
    Resolves once listening. */
async function startControl(): Promise<Server> {
  const server = createServer(async (req, res) => {
    const reply = (status: number, body: string | object) =>
      typeof body === "string" ? res.writeHead(status).end(body) : res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(body));
    if (req.headers.origin) return reply(403, "forbidden"); // a browser page, never the CLI
    if (req.method !== "POST" || new URL(req.url ?? "/", "http://127.0.0.1").pathname !== "/check") return reply(404, "not found");
    const body = await json(req).catch(() => null) as { token?: string; game?: string; edit?: Edit; hook?: boolean; ci?: boolean; tests?: boolean; faults?: boolean } | null;
    if (body?.token !== token) return reply(403, "forbidden");
    // a named game's too: the hook checked only "main", and 2,332 of 2,337 opens on the Studio were named
    const main = typeof body.game === "string" ? slots.get(body.game) : mainGame();
    if (!main?.game) return reply(409, "no game open");
    const { game, cwd } = main;
    const background = Boolean(body.edit) || body.hook === true;
    log(`check from the control socket${body.edit ? ` after ${body.edit.file || "a shell command"}` : ""}`);
    // A check still waiting in the queue runs on the sources as they are when it starts, so a later request joins it
    // instead of queueing another; only the latest request reports a change, so one change wakes the agent once.
    const p = main.waiting && !main.waiting.controller.signal.aborted && main.waiting.game === game
      && !!main.waiting.ci === !!body.ci && main.waiting.tests === body.tests
      && !!main.waiting.faults === !!body.faults && main.waiting.background === background
      ? main.waiting : null;
    const mine = p ?? (main.waiting = { game, ci: body.ci, tests: body.tests, faults: body.faults, edit: body.edit, background, latest: 0, waiters: 0, controller: new AbortController(), result: null! });
    const me = ++mine.latest;
    if (body.edit) mine.edit = body.edit;
    mine.waiters++;
    let detached = false;
    const onClose = () => {
      if (detached) return;
      detached = true;
      mine.waiters = Math.max(0, mine.waiters - 1);
      if (background && !res.writableEnded && mine.waiters === 0 && !mine.controller.signal.aborted) {
        mine.controller.abort();
      }
    };
    res.on("close", onClose);
    if (res.destroyed) onClose();
    if (!p) {
      if (background) main.activeBg.add(mine);
      const g = game;
      // in the call queue, as an agent's call is (#205): on the game's queue alone, a call behind a 7.8 min check spent
      // its own 10 min limit waiting and its reply never said so; here the call says it waited and its limit starts after.
      // It gives way to an agent's call between keypoints and goes on behind it: run whole, a rerun of the saved
      // checks held every call after an edit for 155-385 s on SwiftShader, and 18 min in one game
      // It also starts over when an edit lands while it runs, as the next file of a multi-file change does
      const q = { name: savedChecks(main.cwd) ? HOOK : HOOK_BARE };
      // never for an `open`, which closes the page the check runs on (background checks are cancelled instead)
      const agent = () => main.queued.some(x => x !== q && x.name !== HOOK && x.name !== HOOK_BARE && x.name !== "open");
      // sources that change under every run (a file the game's own server keeps writing) would start it over for ever
      let restarts = 0;
      const cancelledReply = (): Awaited<ReturnType<typeof runCheck>> => ({ passed: 0, failed: 0, outcomes: [], durationMs: 0, fingerprint: "", text: "", changed: false, cancelled: true });
      const turn = (resume?: Paused): ReturnType<typeof runCheck> => {
        if (mine.controller.signal.aborted) return Promise.resolve(cancelledReply());
        main.queued.push(q);
        const run = main.calls.then(() => {
          if (main.waiting === mine) main.waiting = null;
          if (mine.controller.signal.aborted) { unqueue(main, q); return cancelledReply(); }
          return guarded(signal => g.queue(() => {
            if (mine.controller.signal.aborted || signal.aborted) return cancelledReply();
            // queued behind a call whose page hung: every keypoint would fail on the closed page and read as a change
            if (g.abandoned || g.page.isClosed() || !g.page.browser().connected) throw new Error("the game's page was closed after a call hung; the agent's next call opens it again");
            return runCheck(g, cwd, { edit: mine.edit, ci: mine.ci, tests: mine.tests, faults: mine.faults, hook: true, yieldTo: agent, signal, resume, restart: restarts < 3 });
          }), "check", () => g, true, Date.now(), background ? mine.controller : undefined).catch(e => e instanceof CooperativeAbort ? cancelledReply() : Promise.reject(e)).finally(() => unqueue(main, q));
        });
        main.calls = run.catch(() => {});
        // the rest runs behind the calls that were waiting, on the sources as they are then; a request meanwhile joins it
        return run.then(r => {
          if (r.cancelled || mine.controller.signal.aborted) return cancelledReply();
          if (!r.paused) return r;
          if (r.paused.edited) restarts++;
          main.waiting ??= mine;
          return turn(r.paused);
        });
      };
      mine.result = turn().finally(() => {
        main.activeBg.delete(mine);
        if (main.waiting === mine) main.waiting = null;
      });
    }
    try {
      const r = await mine.result;
      if (res.writableEnded || res.destroyed) return;
      if (r.cancelled || mine.controller.signal.aborted) {
        reply(200, { cancelled: true, passed: 0, failed: 0, changed: false, text: "", drew: false });
      } else {
        reply(200, { passed: r.passed, failed: r.failed, changed: r.changed && me === mine.latest, text: r.text, drew: r.drew, faults: me === mine.latest ? r.faults : undefined });
      }
    } catch (e) {
      if (res.writableEnded || res.destroyed) return;
      if (mine.controller.signal.aborted) {
        reply(200, { cancelled: true, passed: 0, failed: 0, changed: false, text: "", drew: false });
      } else {
        reply(500, { error: (e as Error).message });
      }
    } finally {
      res.off("close", onClose);
      if (!detached) { detached = true; mine.waiters = Math.max(0, mine.waiters - 1); }
    }
  });
  await new Promise<void>(ok => server.listen(0, "127.0.0.1", ok));
  return server;
}

/** Takes this server out of `dir`'s state.json for the slot's game `g`, and only this server: the main game's entry
    while it still holds this server's token, a named game's while it still names this run folder, so a server that has
    opened the project since keeps its own. The url and command stay, for a reopen. A state.json that stays locked is
    logged, never a reason to leave the page open: a server named there that no longer has the game answers 409. */
const forget = (s: Slot, g: Game, dir: string) => updateState(dir, st => {
  if (s.name === "main" && st.server?.token === token) st.server = null;
  const e = st.games?.[s.name];
  if (e?.run === g.runDir) e.server = null;
}).then(() => {}, e => log(`close: ${(e as Error).message}`));

/** Closes the open game and takes the server out of its project's state.json. */
async function closeGame() {
  const s = S();
  if (!s.game) return;
  const g = s.game, dir = s.cwd;
  s.game = null;
  await forget(s, g, dir);
  // after any check the control socket already queued, never under it; with Chrome gone, a stuck queue may never drain
  await (g.page.browser().connected && !g.page.isClosed() ? g.queue(() => g.close()) : g.close());
}

/** `open`'s and `perf`'s `network`, checked: a preset's name, or kbps and latency with no other key. */
const netArg = (n: unknown) => {
  if (n === undefined || typeof n === "string" && Object.hasOwn(NETWORKS, n)) return n as Network | undefined;
  const o = n as Record<string, unknown>, num = (v: unknown, min: number) => typeof v === "number" && Number.isFinite(v) && v >= min;
  if (o && typeof o === "object" && !Array.isArray(o) && Object.keys(o).every(k => ["downKbps", "upKbps", "latencyMs"].includes(k))
    && num(o.downKbps, 1) && (o.upKbps === undefined || num(o.upKbps, 1)) && num(o.latencyMs, 0) && (o.latencyMs as number) <= 60_000) return n as Network;
  throw new Error(`network: one of ${Object.keys(NETWORKS).join(", ")}, or { downKbps, upKbps, latencyMs } (kbps of at least 1, upKbps optional, latency 0 to 60000 ms)`);
};
const slowed = (t?: number) => t && t > 1 ? `\nMeasured with the page's JavaScript slowed ${t}× (a weak laptop); the GPU was not slowed.` : "";
// other Chromes and builds on the host slow every number (AA-3D: load 23 on 4 cores, "too noisy" to compare two samples)
const hostLoad = () => { const l = loadavg()[0]!, n = cpus().length; return `Host load ${l.toFixed(1)} on ${n} cores${l > n * 0.75 ? ": a busy host, so these numbers are noisy; measure again when it is quieter" : ""}.`; };
const need = () => {
  const g = S().game;
  if (g) return g;
  const n = S().native;
  if (n) throw new Error(`${request.getStore()?.tool ?? "this tool"} needs a browser page; the open game is ${n.engine}: observe, interact, look, eval, perf and test work on it`);
  const open = [...slots].filter(([, v]) => v.game).map(([k]) => k);
  const by = closedFor.get(S().name);
  request.getStore()?.usage?.fail(by ? "slotFull" : "noPage");
  if (by) throw new Error(`game "${S().name}" was closed when game "${by}" opened: this server holds at most ${MAX_GAMES} open games, shared by every agent of this session, and the one used longest ago closes. Call \`open\` with game "${S().name}" to open it again (that closes another game when all ${MAX_GAMES} are open); PAPRIKA3D_MAX_GAMES sets the limit.`);
  if (open.length) throw new Error(`no game "${S().name}" is open; open games: ${open.join(", ")}. Pass game: "${open[0]}" or call \`open\` with game "${S().name}".`);
  throw new Error(S().name === "main" ? "no game is open; call `open` first" : `no game "${S().name}" is open; call \`open\` with game "${S().name}" first`);
};
/** Each named game closed for another to open, and the game that opened then: its next call says why (#248). */
const closedFor = new Map<string, string>();
/** A `save` name, checked before any input. */
const saveName = (s: unknown) => { if (s !== undefined && (typeof s !== "string" || !/^[\w-]{1,64}$/.test(s))) throw new Error('save: a name of letters, digits, - or _, as "pickup"'); };

const TOOL_FNS: Record<string, (a: Record<string, any>) => Promise<Result>> = {
  async contract(a) {
    const dir = resolve(a.cwd);
    // the brief and the draft go through files, never through the agent's context: a 15 KB contract read twice early
    // in a session is re-read on every later turn
    const brief = join(dir, "paprika3d", "contract-brief.md"), draft = join(dir, "paprika3d", "contract-draft.json");
    const src = existsSync(draft) ? readFileSync(draft, "utf8") : null;
    let raw = null;
    try { raw = src === null ? null : JSON.parse(src); }
    catch (e) { // unparsed, a draft for this prompt still holds it as a JSON string; any other starts over below
      if (src!.includes(JSON.stringify(String(a.prompt).trim()))) throw new Error(`${draft} is not JSON (${(e as Error).message}); fix it and call \`contract\` again with the same prompt.`);
      rmSync(draft);
    }
    // a draft left by an earlier subagent carries the prompt it was written for; a different prompt starts over
    if (typeof raw?.prompt === "string" && raw.prompt.trim() !== String(a.prompt).trim()) { rmSync(draft); raw = null; }
    if (!raw) {
      harnessDir(dir);
      writeFileSync(brief, `${contractInstructions(a.prompt)}\n\nWrite the JSON to ${draft} (nothing else). Then call the \`contract\` tool with cwd ${JSON.stringify(dir)} and, as prompt, the PROMPT text above, and reply with exactly the text it returns, nothing else.\n`);
      return text(`Brief written to ${brief}. Start a fresh subagent with the Agent tool, in the foreground (not in the background), model sonnet, with exactly this prompt and nothing else:\n` +
        `"Read ${brief} and do what it says."\nIt issues the contract and replies with the keypoints and the observe() schema; then write the game. Never read the brief, the draft or game-contract.json yourself.`);
    }
    const filled = { ...raw, prompt: raw.prompt ?? a.prompt };
    // only the draft this call read is ever removed: one written since (a newer draft, while this call waited) stays
    const mine = () => { try { return readFileSync(draft, "utf8") === src; } catch { return false; } };
    let live = true as boolean;
    // one write for a closing server (drainWrites): the contract's file, then the state that counts from it
    const { c, bytes, hash, state } = await pendingWrite((async () => {
      let c: Awaited<ReturnType<typeof saveContract>>;
      try { c = await saveContract(dir, filled); }
      catch (e) {
        // an invalid draft stays for an edit only when it names its prompt, so a new prompt still starts over; a valid
        // one that could not be saved (issued.json locked or broken) stays as it is
        const valid = !validateContract(filled).length, keep = valid || typeof raw.prompt === "string";
        if (!keep && mine()) rmSync(draft, { force: true });
        throw new Error(`${(e as Error).message}\n${valid ? `${draft} is kept;` : keep ? `Fix ${draft} and` : `Write ${draft} again, with the prompt in "prompt", and`} call \`contract\` again with the same prompt.`);
      }
      if (mine()) rmSync(draft, { force: true }); // a new prompt must get a new draft
      // the state's hash only tells contracts apart; the one that refuses hand edits stays in issued.json. It is of the
      // bytes this save wrote, never of the file read back: another call may have issued a newer contract there since,
      // and then the state is left as that issue wrote it (`live`, asked under the state's lock)
      const bytes = JSON.stringify(c, null, 2) + "\n", hash = createHash("sha256").update(bytes).digest("hex");
      return { c, bytes, hash, state: await issueContract(dir, hash, c.issued, () => live = checksDigest(dir, "game-contract.json") === hash) };
    })());
    if (!live) throw new Error("game-contract.json changed after this call saved it (another `contract` call issued one, or it was edited), so this contract was not recorded as issued; `check` runs the one that is there.");
    const runDir = join(dir, "paprika3d", "runs", c.issued.replace(/[:.]/g, "-"));
    mkdirSync(runDir, { recursive: true });
    const copy = join(runDir, "game-contract.json");
    writeFileSync(copy, bytes);
    recordRun({ cwd: dir, kind: "contract", picture: copy, contractHash: hash, passed: 0, failed: 0, outcomes: c.keypoints.map(k => k.title),
      durationMs: 0, iteration: state.iterations, elapsedMs: 0, fingerprint: fingerprint(dir) });
    return text(`Saved game-contract.json with ${c.keypoints.length} keypoints:\n${c.keypoints.map(k => `- ${k.title}`).join("\n")}\n` +
      `The game must expose window.__game = { describe, observe, act, setState }; observe() returns exactly these keys:\n${JSON.stringify(c.schema)}\n` +
      `Open it with \`open\`, then call \`check\` after each change: a failure says which state or value was off.\n${projectSummary(dir)}`);
  },

  async open(a) {
    const s = S();
    // agents reopen to pick up an edit (15 times in one AA-3D cell, each with a 40-130 s check under emulation): the
    // contract runs on the first open of a project only; after that the hook checks edits and `check` runs it all
    const again = !!s.game && resolve(a.cwd) === s.cwd;
    // a url on the origin of this game's dev server (`open { url: "http://localhost:5199/?at=course" }` after a command open):
    // closing the game stops that server, so the same command opens the url on a restarted one instead
    if (again && !a.command && s.opened.command && typeof a.url === "string" && /^https?:\/\//.test(a.url) && new URL(a.url).origin === new URL(s.game!.url).origin) a = { ...a, command: s.opened.command };
    const repeat = again && JSON.stringify(a) === JSON.stringify(s.opened); // same arguments as this game's last open (opened is kept per slot)
    // every AA-3D agent checked its scene at other window sizes (a phone, 1920 × 1080), the plugin's in a Playwright
    // script of their own since the page was always 1280 × 800
    const size = a.size as number[] | undefined;
    if (size && !(size.length === 2 && size.every(n => Number.isInteger(n) && n >= 200 && n <= 4096))) refuseInput("size: width and height from 200 to 4096, whole CSS pixels, as [width, height]");
    const dpr = a.dpr as number | undefined;
    if (dpr !== undefined && !(typeof dpr === "number" && dpr >= 1 && dpr <= 4)) refuseInput("dpr: a device pixel ratio from 1 to 4");
    if (a.device !== undefined && a.device !== "phone") refuseInput('device: "phone" is the one device');
    const phone = a.device === "phone";
    const network = netArg(a.network);
    if (a.browser !== undefined && !Object.hasOwn(BROWSERS, a.browser)) refuseInput(`browser: one of ${Object.keys(BROWSERS).join(", ")}`);
    if (a.browser !== undefined) refuse(a.browser, a); // what the engine lacks, before anything opens
    const engine = a.browser === undefined ? undefined : BROWSERS[a.browser as BrowserWord];
    // ensureBundles' mkdir would fail with EACCES, which reads as a permissions problem
    if (!existsSync(resolve(a.cwd))) refuseInput(`cwd ${resolve(a.cwd)} does not exist; pass the game project's folder`);
    await closeGame();
    // more named games than MAX_GAMES: the one used longest ago, never main, is closed
    const others = [...slots].filter(([k, v]) => v.game && !v.closing && k !== "main");
    let evicted = "";
    // games open or opening now (two agents can open at once), and this one
    if ([...slots.values()].filter(v => v !== s && (v.game || v.opening) && !v.closing).length + 1 > MAX_GAMES) {
      // the others are all still opening: none can be closed for this one yet
      if (!others.length) { request.getStore()?.usage?.fail("slotFull"); throw new Error(`at most ${MAX_GAMES} games are open at once, and ${MAX_GAMES} others are opening now; call \`open\` again when one has opened.`); }
      // one no call is waiting on, when there is one: a game closed under its agent's running call costs that call
      const stale = others.filter(([, v]) => Date.now() - v.used >= KEEP_RECENT_MS);
      if (!stale.length) { request.getStore()?.usage?.fail("slotFull"); throw new Error(`game "${s.name}" was not opened: all ${others.length} open games (${others.map(([k]) => k).sort().join(", ")}) were used in the last ${Math.round(KEEP_RECENT_MS / 1000)} s, and closing one would cost its agent its state. Call \`open\` again once one has been idle that long, or set PAPRIKA3D_MAX_GAMES above ${MAX_GAMES}.`); }
      const idle = stale.filter(([, v]) => !v.queued.length);
      const [k, v] = (idle.length ? idle : stale).sort((x, y) => x[1].used - y[1].used)[0]!;
      evicted = k;
      closedFor.set(k, s.name);
      // after the calls it has running or queued, as one of its own
      // a second `open` running beside this one takes another game, not this one again
      v.closing = true;
      abortBg(v);
      // out of its project's state.json too, as closeGame does: its entry kept this server's port and token
      await (v.calls = v.calls.then(async () => { const g = v.game; if (!g) return; v.game = null; await forget(v, g, v.cwd); await g.queue(() => g.close()).catch(() => {}); }).finally(() => { v.closing = false; }));
    }
    closedFor.delete(s.name);
    s.cwd = resolve(a.cwd);
    // a page served from elsewhere never imports from cwd, so bundles written there were two stray files (#247)
    const served = !!a.command || typeof a.url !== "string" || !/^https?:\/\//.test(a.url);
    // one headless Chrome for the server's life (launched as the first game's dev server starts); each game gets a
    // context of its own in it, so a reopen skips Chrome's ~0.3 s launch and ~0.1 s close
    const reqProgress = request.getStore()?.progress;
    const totalSteps = network ? 4 : 3;
    const inChrome = inSharedChrome(a.browser);
    if (inChrome && !a.window) {
      reqProgress?.(0, totalSteps, "Starting browser");
      await sharedChrome();
    }
    const { wrote, kept } = served ? ensureBundles(s.cwd) : { wrote: [], kept: [] };
    const [pw, ph, pd] = VIEWPORTS.phone, base = phone ? { width: pw, height: ph, deviceScaleFactor: pd } : { ...VIEWPORT, deviceScaleFactor: 1 };
    const viewport = size || dpr || phone ? { width: size?.[0] ?? base.width, height: size?.[1] ?? base.height, deviceScaleFactor: dpr ?? base.deviceScaleFactor } : undefined;
    reqProgress?.(1, totalSteps, a.command ? "Starting dev server and loading page" : "Loading page");
    try { s.game = await openGame({ url: a.url, command: a.command, cwd: s.cwd, window: a.window, browser: a.window || !inChrome ? undefined : chrome, engine, viewport, reducedMotion: !!a.reducedMotion, device: phone ? "phone" : undefined }); s.loadedPrint = fingerprint(s.cwd); }
    catch (e) { // the game that was open is closed by now: say so, or the next tool call's "no game is open" is a surprise
      const msg = (e as Error).message;
      request.getStore()?.usage?.fail(/No Chrome at|Chrome launch failed/i.test(msg) ? "browser" : /never finished loading|timed out/i.test(msg) ? "timeout" : "openLoad");
      throw new Error(`${msg}${wrote.length ? `\nWrote ${wrote.join(", ")} in ${s.cwd} before open failed.` : ""}${again ? "\nThe game that was open is closed, so no game is open now: call `open` again." : ""}`);
    }
    s.opened = { ...a };
    // a visitor's first load on a slow network, timed on a reload of its own: the open itself stays paused and fast
    if (network) reqProgress?.(2, totalSteps, "Timing first visit");
    const visit = network ? await firstFrame(s.game, network) : undefined;
    reqProgress?.(totalSteps - 1, totalSteps, "Inspecting page");
    control ??= await startControl();
    // the server began to close while this page opened: its sweep of the slots passed this one while it had no game (or
    // took the game since), so a server written into state.json now stayed there after the exit, answering nothing
    const halt = async () => { if (!stopped) return; const g = s.game; s.game = null; await g?.close().catch(() => {}); throw new Error("the server is closing, so the game was not opened"); };
    await halt();
    const port = (control.address() as AddressInfo).port;
    const entry = { url: a.url ?? null, command: a.command ?? null, server: { port, token } };
    const page = pageOf(s.game.url); // for the hook: a last check of another page's saved checks is not this game's
    await updateState(s.cwd, st => {
      if (stopped) return; // asked under the lock: the close can begin during the wait for it
      st.games = { ...st.games, [s.name]: { ...entry, run: s.game!.runDir, at: new Date().toISOString(), page } };
      if (s.name === "main") Object.assign(st, entry);
    });
    await halt();
    log(`opened ${s.game.url}; control socket on 127.0.0.1:${port}`);
    const errors = s.game.errors.length ? `\nErrors so far:\n${uniq(s.game.errors, 10, true).join("\n")}` : "";
    const loads = s.game.loads;
    const failed = loads.filter(l => l.status >= 400 || l.status === 0).slice(0, 20).map(l => `${l.name} (${l.error ?? l.status})`);
    const ok = loads.filter(l => l.status > 0 && l.status < 400).slice(0, 20).map(l => `${l.name}${l.bytes ? ` ${(l.bytes / 1e6).toFixed(1)} MB` : ""}`);
    const loaded = (ok.length ? `\nLoaded: ${ok.join(", ")}` : "") + (failed.length ? `\nFailed to load: ${failed.join(", ")}` : "");
    // the first check rides along: with a contract, opening the game is also checking it, so no separate `check` turn follows
    const contract = !!contractOrNull(s.cwd);
    const first = contract && !again ? await runCheck(s.game, s.cwd).then(c => `\n\nFirst check:\n${c.text}`, e => `\n\nFirst check failed: ${(e as Error).message}`) : "";
    const reopened = contract && again ? "\nReopened without a contract check: the hook checks each edit; `check` runs the whole contract." : "";
    // the reply is the one text every run reads, so it names the step agents skip
    const next = first ? "" : "\nNext: `look` to see it, then `interact` for each interaction the request names.";
    // ensureBundles writes them on every open; agents found two files they never wrote (4 of 5)
    // and that the page ships them: agents read "kept current" as code changing under the game; one
    // deleted them with paprika3d/ as clutter, which silenced the Stop hook (#65), so the line says to leave them
    const geo = `\ngeo.js, fx.js, fx.d.ts and navmesh.js (fx's signatures and docs: read it, not fx.js) are here, written on the first open and replaced when the plugin's copy changes, never by an older version (each starts with the plugin version that wrote it): they are the plugin's, part of the project like node_modules: leave them in place.`
      + (existsSync(join(STATE_DIST, "game-state.js")) ? `\ngame-state.js and physics-worker.js are in ${STATE_DIST}: copy them next to the entry file only for a game that uses game-state (the skill's Game state).` : "")
      + (existsSync(join(MP_DIST, "paprika-mp.js")) ? `\npaprika-mp.js and paprika-mp.d.ts are in ${MP_DIST}: copy them next to the entry file only for a multiplayer game (published via paprika-publish).` : "")
      + `\nProcedural geometry: import { geo, scatter } from "./geo.js" (see the skill's geometry reference).`
      // names only: the signatures printed here grew to 1,500 characters that references/fx.md repeats and a grep of the
      // unminified fx.js finds (5 of 6 testers' agents called the reply a manual)
      + `\nEffects: import { stage, tex, field, place, instances, sfx, burst, trail, shake, uv, picture, bake, handoff, unrealScript, trace, heightfield, water, foliage, sow, crown, post } from "./fx.js". Each one's signature, options and docs: fx.d.ts here. Paths for enemies: import { navmesh } from "./navmesh.js".`;
    // a reopen's reply had no bundle line, so copies deleted from a built dist/ came back unsaid and nearly shipped
    const rewrote = (names: string[], dir: string) => `\nWrote ${names.join(", ")} in ${dir} again (open rewrites them when missing or different from the plugin's, unless newer): leave them in a source folder; a build folder whose page imports neither can drop them before a deploy.`;
    // a dev build's fx.js lost water, post and foliage to an older server's open (#339)
    const keptText = kept.length ? `\nKept ${kept.map(k => `${k.name} ${k.have}`).join(", ")} in ${s.cwd}: newer than this plugin's ${uniq(kept.map(k => k.ours ?? "copy"), 2).join(", ")}, so open left ${kept.length > 1 ? "them" : "it"} in place; what ${kept.length > 1 ? "they export" : "it exports"} can go past this plugin's references.` : "";
    // describe() is the same on most reopens (an edit rarely changes it), and it is ~1 KB on a full game
    const { hasConvention: _, ...shown } = s.game.info, info = JSON.stringify(shown), same = described.get(`${s.cwd}\0${s.game.url}`) === info;
    described.set(`${s.cwd}\0${s.game.url}`, info);
    // a page whose setup is slow shows nothing that long; agents never saw it (an atlantis page ready in 12 s here
    // drew no frame in the judging browser's 60 s), so the time is in every reply and a slow one is called out
    const secs = (s.game.loadMs / 1000).toFixed(1);
    // a loading veil or title card over the first frame is what a player and the judges see first, and no look of the 3D
    // scene showed it (AA-3D: such a first frame lost 4 of the 5 votes where only one side had one)
    const over = (await s.game.page.evaluate("__harness.covers()").catch(() => []) as Cover[]);
    const cover = over.length ? `\n${coversText(over).join("\n")}${over.some(c => c.over) ? " A visitor sees it first; `look` opening: true shows how long it stays." : ""}` : "";
    const slow = visit ? `${visit.line} ${hostLoad()}` : slowStart(s.game.loadMs, s.game.software, s.game.compiles);
    // agents write three.js from an older release than the page loads: the removed API they used, before they debug it
    const fiber: { r3f?: Fiber } = {};
    const stale = [...staleThree(s.cwd, s.game.threeRevision, fiber), ...warnedText(s.game)].map(l => `\n${l}`).join("");
    // a black page's server-side error, a canvas with no height, and what a crawler reads
    const around = (await openText(s.game, s.cwd)).map(l => `\n${l}`).join("");
    const lights = lightsText(await s.game.page.evaluate(LIGHTS).catch(() => null) as Lights | null, undefined, s.game.software), lit = lights && `\n${lights}`;
    // a mistagged texture draws washed out or wrong in every look after; say it before the first one (web3d layer 1, #30)
    const spaces = (await s.game.page.evaluate(COLOUR_SPACES).catch(() => []) as string[]).map(l => `\n${l}`).join("");
    const named = s.name === "main" ? "" : ` as game "${s.name}"${evicted ? ` (game "${evicted}" was closed: at most ${MAX_GAMES} games are open at once)` : ""}`;
    const at = viewport ? `${phone ? " as a phone (touch, coarse pointer, a phone's user agent)" : ""} at ${viewport.width} × ${viewport.height}${dpr || phone ? `, DPR ${viewport.deviceScaleFactor}` : ""}` : "";
    // the dev build's page facts, from what the open already read (no page query or file read of their own), and only
    // for an `open` the agent called: a reopen under another call keeps its facts out of that call's event
    const req = request.getStore(), asked = req?.tool === "open";
    if (asked && req.usage) req.usage.page(s.game, s.game.threeRevision != null, fiber.r3f === "declared",
      (s.game.info as Record<string, unknown> | undefined)?.renderer === "WebGPURenderer on WebGPU");
    if (TELEMETRY && req && asked) {
      const facts = s.game.info as Record<string, unknown> | undefined, loads = s.game.loads.slice(0, 2_000);
      req.open = { via: a.command ? "command" : "url", three: s.game.threeRevision ?? null,
        game: typeof facts?.hasConvention === "boolean" ? facts.hasConvention : null,
        webgpu: facts ? /^WebGPURenderer on /.test(String(facts.renderer ?? "")) : null, r3f: fiber.r3f ?? null,
        models: loads.filter(l => /\.(glb|gltf|usd[acz]?)(\?|$)/i.test(l.name)).length, mb: Math.round(loads.reduce((n, l) => n + (l.bytes ?? 0), 0) / 1e5) / 10,
        loadS: Math.round(s.game.loadMs / 1000), software: s.game.software };
    }
    // where the dev notice goes, should this explicit open's reply be sent as a success: serve() decides as it sends it
    if (req && asked) req.runAt = `\n\nRun folder: ${s.game.runDir}`;
    // Chrome turns prerendering off while DevTools drives it (PrerenderingDisabledByDevTools), so a speculation-rules swap cannot be timed here
    const spec = await s.game.page.evaluate(`[...document.querySelectorAll('script[type="speculationrules"]')].flatMap(s => { try { return (JSON.parse(s.textContent).prerender ?? []).flatMap(r => r.urls ?? (r.where ? ["(document rules)"] : [])); } catch { return []; } })`).catch(() => []) as string[];
    const prerender = spec.length ? `\nSpeculation rules: the page asks to prerender ${[...new Set(spec)].slice(0, 3).join(", ")}, but nothing is prerendered here (Chrome turns prerendering off under DevTools), so a click there is a full load; time that swap in a browser of your own.` : "";
    const reduced = a.reducedMotion ? "\nReduced motion: the page gets prefers-reduced-motion: reduce. Look, step 60 frames (`interact` wait), look again: the Pixels line says whether animation stopped." : "";
    // another engine is named first: by the agent's ask, or because Chrome was missing (browser.ts openGame)
    const e = s.game.engine, said = engineSaid(e);
    const engineLine = e.instead ? `No Chrome at ${e.instead}: opened in ${said} instead. Set PAPRIKA3D_CHROME, or install Chrome, for the default engine.\n` : "";
    // the GPU once per server until it changes (another browser, a window), as perf names it with every measure (#133)
    const gpu = gpuLine(s.game), gpuSaid = gpu === saidGpu ? "" : `\n${gpu}`;
    saidGpu = gpu;
    return text(`${engineLine}Opened ${said && !e.instead ? `in ${said}: ` : ""}${s.game.url}${named}${at} in ${secs} s, paused at frame 0.${repeat ? "\nAn open is needed only for a fresh frame 0: after an edit, the next tool call reloads by itself." : ""}${gpuSaid}${slow && `\n${slow}`}${reduced}${prerender}${stale}${cover}${around}${lit}${spaces}\n${same ? "describe(): unchanged since the last open" : info}${again || !served ? "" : geo}${again && wrote.length ? rewrote(wrote, s.cwd) : ""}${keptText}${errors}${loaded}${next}${reopened}${first}\n\nRun folder: ${s.game.runDir}`);
  },

  async observe() {
    const g = need();
    return text(JSON.stringify(await observe(g)));
  },

  async eval(a) {
    const g = need();
    if (a.edit != null) return text(await sceneEdit(g, a.edit));
    const slot = S();
    // Only suppress the next call's source-change reload when the sole fingerprint delta is the file written by eval { save }.
    const saveRel = a.save ? relative(slot.cwd, resolve(slot.cwd, a.save)).replaceAll("\\", "/") : "";
    const otherPrint = (skip: string) => {
      const h = createHash("sha256");
      sourceFiles(slot.cwd, (path, binary) => {
        if (path === skip) return;
        try {
          if (!binary) { h.update(`${path}\0`); h.update(readFileSync(join(slot.cwd, path))); h.update("\0"); return; }
          const st = statSync(join(slot.cwd, path));
          h.update(`${path}\0${st.size}\0${st.mtimeMs}\0`);
        } catch (e) { if ((e as NodeJS.ErrnoException).code !== "ENOENT") throw e; }
      });
      return h.digest("hex");
    };
    const beforeOthers = saveRel && fingerprint(slot.cwd) === slot.loadedPrint ? otherPrint(saveRel) : "";
    const r = await evaluate(g, a.code, a.save, slot.cwd);
    if (r.saved && beforeOthers && otherPrint(saveRel) === beforeOthers) slot.loadedPrint = fingerprint(slot.cwd);
    if (r.stepped) noteTest(g); // a bot that stepped frames played the game (#90)
    if (r.failed) {
      request.getStore()?.usage?.fail("evalThrow");
      return fail(r.text);
    }
    return text(r.text);
  },

  async interact(a) {
    const g = need();
    if (a.watch !== undefined && a.trace !== undefined) refuseInput("watch and trace are the same option; give only one");
    const trace = a.watch === undefined ? a.trace : a.watch;
    const control = Array.isArray(a.steps) && a.steps.some(s => s && typeof s === "object" && "control" in s && !("action" in s));
    if (control && a.save !== undefined) refuseInput("control cannot be saved as a check; nothing was played");
    if (a.sweep !== undefined) {
      if (["save", "expectVisual", "record", "hover", "look", "file", "resources", "fps", "size", "frames"].some(k => a[k] !== undefined))
        refuseInput("sweep takes steps, expect and optional watch; use another call to record or save");
      const rates = sweepRates(a.sweep, a.steps, a.expect), signal = callSignal.getStore(), req = request.getStore();
      if (trace !== undefined && !(Array.isArray(trace) && trace.length >= 1 && trace.length <= 6 && trace.every(p => typeof p === "string" && p)))
        refuseInput("watch: give 1 to 6 dotted observe() paths");
      return g.queue(async () => {
        const lines: string[] = [];
        let failed = false;
        for (const [i, fps] of rates.entries()) {
          if (signal?.aborted) { lines.push(`${fps} FPS SKIPPED (stopped)`); failed = true; continue; }
          req?.progress?.(i, rates.length, `Testing at ${fps} FPS`);
          try {
            const since = g.errors.length;
            await g.reload(undefined, g.homeUrl);
            const result = await act(g, a.steps, { expect: a.expect, trace, signal, dt: 1000 / fps });
            const error = g.errors[since]?.split("\n")[0]?.slice(0, 140), pass = result.passed === true && !error && !result.aborted;
            lines.push(`${fps} FPS ${pass ? "PASS" : "FAIL"} (${result.framesRun} frames): ${result.aborted ? "stopped" : error ?? result.expect?.slice(0, 380) ?? "no verdict"}`);
            if (result.traceText) lines.push(result.traceText.slice(0, 300));
            failed ||= !pass;
          } catch (error) {
            lines.push(`${fps} FPS FAIL: ${String((error as Error).message ?? error).split("\n")[0]!.slice(0, 240)}`);
            failed = true;
          }
        }
        if (lines.length) noteTest(g);
        if (!signal?.aborted) {
          try { await g.reload(undefined, g.homeUrl); }
          catch { lines.push("Could not reset the page after the sweep."); failed = true; }
        }
        return (failed ? fail : text)(lines.join("\n"));
      });
    }
    // refused before any input: a check saved without expect passes whatever happens
    saveName(a.save);
    // a client writes a field with two types (boolean or "video") as a string: "true" recorded nothing and said nothing (#355)
    if (a.record === "true" || a.record === "false") a.record = a.record === "true";
    if (a.save !== undefined && a.expect === undefined && a.expectVisual === undefined) refuseInput("a saved check needs `expect`, or it passes whatever happens: add expect: { path: value } for what this play must reach");
    // a saved visual check: refused before any input, in words that hold no object's name
    const shown: ExpectVisual | undefined = a.expectVisual;
    if (shown !== undefined) {
      if (a.save === undefined) refuseInput("expectVisual is kept only with a saved check, which `test` reruns: add `save`; nothing was played");
      const bad = expectVisualErrors(shown);
      if (bad.length) refuseInput(`${bad[0]}; nothing was played`);
      if (!visualReplay(g.engine)) throw new EngineUnsupported("a saved visual check");
    }
    if (a.record === "video" && !VIDEO) refuseInput('record: "video" is not in this build; record: true keeps a GIF; nothing was played');
    if ((a.fps !== undefined || a.size !== undefined) && a.record !== "video") refuseInput('fps and size are for record: "video"; nothing was played');
    if (a.fps !== undefined && a.fps !== 30 && a.fps !== 60) refuseInput(`fps is 30 or 60, not ${JSON.stringify(a.fps)}; nothing was played`);
    if (a.size !== undefined && !(Number.isInteger(a.size) && a.size >= 64 && a.size <= 4096)) refuseInput(`size is a whole number of px from 64 to 4096, not ${JSON.stringify(a.size)}; nothing was played`);
    if (a.save !== undefined && a.record) refuseInput(`${a.record === "video" ? "a video films one play" : "record plays in real time"} and a saved check replays from a fresh reload: save the check in one call and record in another; nothing was played`);
    // the check of this name as it is before the play: the one this save replaces, and no other (saveTest's `seen`)
    const seen = a.save !== undefined ? savedCheck(S().cwd, a.save) : undefined;
    // a save's setup as its replay sets it, once (contract.ts savedPlay): a { state } step that is no object is refused here, before the reload
    const lead = a.save !== undefined && Array.isArray(a.steps) ? savedPlay(a.steps).state : {};
    // errors the steps raised come back with the state, as observe and eval give theirs, without another observe
    // and so do the log lines they printed, the newest 5 distinct when every frame prints a different one
    const signal = callSignal.getStore(), req = request.getStore();
    const played = async () => {
      // a save plays from a fresh reload of homeUrl, sharing check.ts's prepareKeypoint() startup so gameUp and realize
      // match `test` replay while keeping all of act()'s diagnostics (trace, framesRun, changed, motion, visual).
      const was = a.save !== undefined ? await g.page.evaluate(FRAME).catch(() => 0) as number : 0, since = g.errors.length;
      if (a.save !== undefined) await g.reload(undefined, g.homeUrl);
      const restarted = was > 0 ? `Played from a fresh reload at frame 0, as \`test\` reruns a saved check: the page was at frame ${was}, and what earlier calls did on it is gone.\n` : "";
      const setup = Object.keys(lead).length > 0;
      const pictureOnly = !!shown && !setup && a.expect === undefined;
      const unreal = a.save !== undefined ? (await prepareKeypoint(g, lead, { pictureOnly, since, signal })) ?? "" : "";
      const n = g.errors.length, stop = printedLines(g.page, true);
      try {
        const r = await act(g, (a.steps ?? (a.hover && [])) as Step[], { trace, resources: a.resources, expect: a.expect, record: a.record === "video" ? "video" : a.record === true, video: { fps: a.fps, size: a.size }, visual: shown && Object.keys(shown), realized: a.save !== undefined, signal, progress: req?.progress }), hovered = a.hover && !r.aborted && await hover(g, a.hover as string[], a.frames as number | undefined);
        return { r, hovered, unreal, setup, restarted, errors: g.errors.slice(n), logs: stop() };
      } finally { stop(); }
    };
    // a visual check's page keeps what its count stands on from the save's reload to the count, as its replay's does
    // (check.ts); inside the queue's turn, so nothing comes between. A check of the state alone arms nothing
    const { r, hovered, unreal, setup, errors, logs, restarted } = await g.queue(() => shown ? withVisualEvidence(g, played) : played());
    noteTest(g);
    if (r.aborted) {
      const f = (k: number) => k.toLocaleString("en-US");
      const info = r.steppingInfo, asked = info?.asked ?? r.framesRun, ran = info?.ran ?? r.framesRun, most = info?.most;
      const stateJson = r.after != null ? JSON.stringify(r.after) : null;
      const reasonLine = r.abortedReason === "cancelled"
        ? `\`interact\` was cancelled and stopped cooperatively (the page is kept, not reset to frame 0): it stepped ${f(ran)} of the ${f(asked)} frames its steps ask for.`
        : `\`interact\` reached its call time limit and stopped cooperatively (the page is kept, not reset to frame 0): it stepped ${f(ran)} of the ${f(asked)} frames its steps ask for (${f(Math.round(asked / 60))} s of game time at 60 Hz${most && most.frames > asked / 2 ? `; step ${most.at}, { ${Object.entries(most.step).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ")} }, is ${f(most.frames)} frames alone` : ""}). A wait and a step's frames count frames, not milliseconds: { wait: 60 } is one second. Ask for fewer frames in one call.`;
      const stateLine = stateJson && stateJson !== "null" ? `\nState reached: ${stateJson.length > 600 ? `${stateJson.slice(0, 600)}…` : stateJson}` : "";
      const reply = capAct(r.after, r.changed);
      const body = restarted + JSON.stringify({ ...reply, ...(logs.length > 0 && { logs }), ...(errors.length > 0 && { errors: uniq(errors.map(e => e.split("\n")[0]!.slice(0, 300)), 5) }) })
        + `\n${reasonLine}${stateLine}`
        + [r.motion, r.controls, r.contact, r.hint, r.traceText].map(l => l ? `\n${l}` : "").join("");
      if (r.abortedReason === "limit") {
        request.getStore()?.usage?.fail("timeout");
        return fail(body);
      }
      return text(body);
    }
    const probeChrome = sharedProbeChrome(async () => { await sharedChrome(); return chrome!; });
    const [paced, responded] = a.record ? [] : await Promise.all([pacing(g, a.steps as Step[] | undefined, probeChrome, S().cwd), response(g, a.steps as Step[] | undefined, probeChrome, S().cwd)]);
    const reply = capAct(r.after, r.changed); // the state before is what the last observe or act already showed
    // a play that came out right becomes a check `test` reruns from a fresh reload; one that did not is not saved
    // after the play, never in it; the count and the verb are that write's own, and a refused one (a game-tests.json that
    // is not JSON, a check of this name another call saved meanwhile) is said in its place with the play's result kept
    let n = 0, refused = "";
    // the picture's verdict, and what the play ran on, kept with the check so its replay is on the same page
    const pic = shown && visualVerdict(shown, r.visual ?? { unavailable: "error" }), counted = r.visual && !("unavailable" in r.visual) ? r.visual : undefined, vp = pageView(g);
    // kept only from a page whose renderer is named: an empty or masked name is no GPU, and saved as one it matched any page
    const soft = drawsSoftware(g);
    const visual = shown && pic?.ok && counted && vp && soft !== null ? { expect: shown, replay: { viewport: [vp.width, vp.height, vp.deviceScaleFactor ?? 1] as [number, number, number], ...vp.isMobile && { device: "phone" as const },
      buffer: counted.view.buffer, camera: counted.view.camera, frame: counted.view.frame, software: soft } } : undefined;
    if (a.save !== undefined && r.passed !== false && !unreal && (!shown || visual)) await saveTest(S().cwd, a.save, a.steps ?? [], a.expect === undefined ? [] : predicates(a.expect), pageOf(g.homeUrl ?? g.url), drawnOn(g.info), seen, visual)
      .then(count => { n = count; request.getStore()?.usage?.saved(g); }, e => { refused = String((e as Error)?.message ?? e); });
    const visualLine = !pic ? "" : counted ? `Visual: ${Object.keys(shown!).map((name, i) => `${name} ${counted.pixels[i]} of ${counted.area} px`).join(" · ")} ${pic.ok ? "✓" : `✗ ${pic.detail}`}`
      : `Visual: ${pic.detail}. A count needs a WebGLRenderer page whose last frame is one draw of the main scene to the whole canvas, each name one plain opaque mesh with nothing of the page over it, and a frame played (as { wait: 1 }).`;
    const saved = a.save === undefined ? ""
      : unreal ? (setup ? `Not saved: \`test\` sets the leading { state } steps and fails the check unless observe() reports each key back, and here ${unreal}. Have observe() report it, or set it with an { action } step.` : `Not saved: ${unreal}.`)
      : refused ? `Not saved: ${refused}`
      : shown && pic?.ok && soft === null && r.passed !== false ? "Not saved: the page's renderer is named as neither a GPU nor a software renderer, so a rerun could not tell whether it draws the same."
      : shown && !visual && r.passed !== false ? "Not saved: the Visual line did not hold, and a saved check must pass when it is saved."
      : !n ? "Not saved: an Expect entry failed, and a saved check must pass when it is saved."
      : `${seen ? "Replaced" : "Saved"} check "${a.save}" in ${join(S().cwd, "game-tests.json")} (${n === 1 ? "1 check" : `${n} checks`} now); \`test\` reruns them all, each from a fresh reload${n === 1 ? ", and in the Claude Code, Codex and Antigravity plugins the after-edit hook reruns them after each edit, speaking only when one starts or stops failing" : ""}.`;
    // the trace shows only as its lines (r.traceText): its JSON said the same twice over
    const body = restarted + JSON.stringify({ ...reply, ...(hovered && { hover: hovered }), ...(logs.length > 0 && { logs }), ...(errors.length > 0 && { errors: uniq(errors.map(e => e.split("\n")[0]!.slice(0, 300)), 5) }) })
      + [r.motion, r.controls, r.contact, paced, responded, r.sound, r.hint, r.traceText, r.resources, r.expect, visualLine, saved, r.clip && clipText(r.clip, g), r.video && videoText(r.video)].map(l => l ? `\n${l}` : "").join("");
    // the clip's or video's four moments are the agent's view of it: it reads only a GIF's first frame, and no video
    const strip = r.clip?.strip ?? r.video?.strip;
    if (!a.look) return strip ? withPicture(g, text(body), strip) : text(body);
    // the look after the steps in the same reply: AA-3D agents sent a `look` right after an `interact` up to 22
    // times a cell, a model call each
    // a short reply drops the camera hint here, so it is not marked said and the next plain look says it
    const start = Date.now(), l = await look(g, { edited: edited(g), hint: !SHORT }), lt = short("interact", lookText(l));
    await recordPlain("look", l.picture, Date.now() - start);
    noteTest(g, l);
    // with a clip, both pictures: look's after the steps, then the clip's four moments
    const both = await withPicture(g, text(`${body}\n${lt}${strip ? `\nThe reply's pictures: look's after the steps, then the ${r.clip ? "clip" : "video"}'s four moments.` : ""}`), l.picture);
    return strip ? withPicture(g, both, strip) : both;
  },

  async look(a) {
    const cam = (c: unknown) => namedOr(S().cwd, c);
    const g = need(), start = Date.now();
    request.getStore()?.usage?.inspected(g);
    // the chain below runs the first mode it meets: `look { sheet, save }` returned the sheet and saved nothing;
    // refused before noteTest, whose time the Stop hook reads as the last look (a call that pictured nothing is none)
    const modes = ["cameras", "viewports", "scroll", "sheet", "opening", "zoom", "at", "target", "save", "compare"].filter(k => a[k]);
    if (modes.length > 1) refuseInput(`look: one of ${modes.join(", ")} per call${modes.includes("save") || modes.includes("compare") ? "; a baseline is one picture at the page's own size" : ""}.`);
    // an argument a mode cannot use is refused, never dropped: `look { sheet, camera }` gave the game's own camera
    const own = modes.find(m => ["cameras", "viewports", "scroll", "sheet", "opening", "target"].includes(m));
    if (a.camera && own) refuseInput(`look: camera is not used by ${own}, which ${own === "cameras" ? "gives each cell its own camera" : own === "target" ? "pictures the target from four cameras of its own" : "pictures from the game's own camera"}: give it in a look of its own${own === "cameras" ? "" : ", or use cameras for several views of one moment"}.`);
    // `sample` takes the page's pixels, as `zoom` does: a point outside the zoom box or the page is refused here, as above (#155)
    if (a.sample?.length && modes.length && !a.zoom) refuseInput(`look: sample reads the plain look or a zoom, not ${modes[0]}: give it in a look of its own`);
    const read = a.sample?.length ? colours(a.sample, g.page.viewport()!, a.zoom) : undefined;
    const signal = callSignal.getStore(), reqProgress = request.getStore()?.progress;
    noteTest(g);
    if (a.cameras) {
      reqProgress?.(0, 1, `Capturing ${(a.cameras as unknown[]).length} cameras`);
      const v = await cameras(g, S().cwd, (a.cameras as (string | { position: number[]; lookAt?: number[]; label?: string })[]).map(c => typeof c === "string" ? { ...namedCam(S().cwd, c), label: c } : c), { signal });
      await recordPlain("look", v.picture, Date.now() - start);
      return withPicture(g, text(`Picture: ${v.picture} (${v.cells.length} cameras, left to right, top to bottom, at frame ${v.cells[0]!.look.frame ?? 0}, no reload; the game's own camera is not moved)\n${short("look", sheetText(v.cells).join("\n"))}`
        + `\nEach cell at full size: ${v.cells.map(c => `${c.label} ${basename(c.look.picture)}`).join(", ")} (in the picture's folder).`
        + (v.kept.length ? `\nKept as \`camera\` names for look, zoom and reference compare: ${v.kept.map(n => JSON.stringify(n)).join(", ")} (paprika3d/cameras.json).` : "")), v.picture);
    }
    if (a.viewports) {
      reqProgress?.(0, 1, `Capturing ${(a.viewports as unknown[]).length} viewports`);
      const v = await viewports(g, a.viewports as (string | number[])[]);
      await recordPlain("look", v.picture, Date.now() - start);
      return withPicture(g, text(`Picture: ${v.picture} (${v.cells.length} viewports, left to right, top to bottom, each on a fresh reload); the game is reloaded at its own size and first frame\n${viewportsText(v.cells).join("\n")}`), v.picture);
    }
    if (a.scroll) {
      reqProgress?.(0, 1, `Capturing ${(a.scroll as unknown[]).length} scroll stops`);
      const v = await scrollSweep(g, a.scroll as number[]);
      await recordPlain("look", v.picture, Date.now() - start);
      return withPicture(g, text(`Picture: ${v.picture} (${v.cells.length} scroll stops, left to right, top to bottom, each on a fresh reload); the game is reloaded at its first frame\n${v.cells.map(c => c.text).join("\n")}`), v.picture);
    }
    if (a.sheet) {
      reqProgress?.(0, 1, `Capturing ${(a.sheet as unknown[]).length}-moment sheet`);
      const v = await sheet(g, a.sheet as SheetItem[], { reload: false, signal }), took = Date.now() - start;
      owed.add(g);
      await recordPlain("look", v.picture, took);
      return withPicture(g, text(`Picture: ${v.picture} (${v.labels.length} moments, left to right, top to bottom: ${v.labels.join(" | ")}); the game is reloaded at its first frame\n${short("look", sheetText(v.cells).join("\n"))}${v.missed.length ? `\nDid not finish: ${v.missed.join(" | ")}; try fewer frames or steps for those` : ""}\nThis sheet took ${Math.round(took / 1000)} s (about ${Math.round(took / 1000 / (a.sheet as SheetItem[]).length)} s a cell)${g.software ? " on a software renderer" : ""}.`), v.picture);
    }
    if (a.opening) {
      reqProgress?.(0, 1, "Capturing opening frames");
      const o = await opening(g);
      await recordPlain("look", o.picture, Date.now() - start);
      return withPicture(g, text(`Picture: ${o.picture} (the first seconds in real time, left to right: ${o.labels.join(" | ")}); the game is reloaded paused at its first frame${g.software && o.msPerFrame
        ? `\nSoftware renderer (no GPU): about ${o.msPerFrame} ms a drawn frame, so a game that moves one step a frame ran about ${Math.round(o.msPerFrame * 60 / 1000)}× slower than real time in this opening; a countdown or animation that looks stuck may only be slow.` : ""}`), o.picture);
    }
    if (a.zoom) {
      reqProgress?.(0, 1, "Capturing zoomed look");
      const z = await zoom(g, a.zoom as number[], cam(a.camera));
      await recordPlain("look", z.picture, Date.now() - start);
      return withPicture(g, text(`Picture: ${z.picture} ([${(a.zoom as number[]).join(", ")}] at ${z.scale}×${a.camera ? ", from camera" : ""}) of the live page at frame ${z.frame}, not a saved picture or sheet${read ? `\n${read(z.picture)}` : ""}`), z.picture);
    }
    // text only: the agent picked the points off a look it already has
    if (a.at) return text((await probe(g, a.at as number[][], cam(a.camera))).join("\n"));
    if (a.target) {
      reqProgress?.(0, 1, `Capturing 4 views of ${a.target}`);
      const v = await views(g, a.target);
      await recordPlain("look", v.picture, Date.now() - start);
      return withPicture(g, text(`Picture: ${v.picture} (front, right, top, three-quarter)\n${a.target}: size ${v.size.join(" × ")}, centre [${v.center.join(", ")}]`), v.picture);
    }
    if (a.save) {
      reqProgress?.(0, 1, `Saving baseline ${a.save}`);
      const v = await saveBaseline(g, S().cwd, a.save, a.camera ? cam(a.camera) : undefined);
      await recordPlain("look", v.look.picture, Date.now() - start);
      return withPicture(g, text(`Saved as baseline ${a.save}: ${v.file}\n${noteTest(g, v.look)}`), v.look.picture);
    }
    if (a.compare) {
      reqProgress?.(0, 1, `Comparing against baseline ${a.compare}`);
      const v = await compareBaseline(g, S().cwd, a.compare, a.camera);
      await recordPlain("look", v.look.picture, Date.now() - start);
      return withPicture(g, text(`${v.text}\n${noteTest(g, v.look)}`), v.look.picture);
    }
    reqProgress?.(0, 1, "Rendering look");
    const l = a.camera ? await lookFrom(g, cam(a.camera), { signal }) : await look(g, { edited: edited(g), signal });
    await recordPlain("look", l.picture, Date.now() - start);
    return withPicture(g, text(noteTest(g, l, !a.camera) + (read ? `\n${read(l.picture)}` : "")), l.picture);
  },

  async feel(a) {
    const g = need();
    request.getStore()?.progress?.(0, 1, "Measuring input reaction");
    return text((await feel(g, a.steps as Step[], a.frames)).text);
  },

  async check() {
    const g = need(), signal = callSignal.getStore(), req = request.getStore();
    const r = await runCheck(g, S().cwd, { signal, progress: req?.progress }), fetched = signal?.aborted ? null : await g.queue(() => pageAssets(g)).catch(() => null); // what the page fetched, as `perf` counts it (#131)
    const out = r.text + (fetched ? assetsOver(fetched, { ...BUDGETS.desktop, ...contractOrNull(S().cwd)?.budget }) : "");
    if (r.aborted && r.abortedReason === "limit") { request.getStore()?.usage?.fail("timeout"); return fail(out); }
    return text(out);
  },

  async perf(a) {
    // a budget name is the agent's text, echoed to it alone: refused before any page is needed
    const named = typeof a.budget === "string" && Object.hasOwn(BUDGETS, a.budget) ? (BUDGETS as Record<string, Budget>)[a.budget] : typeof a.budget === "string" ? undefined : a.budget;
    if (typeof a.budget === "string" && !named) { refusedAs("invalid value"); return fail(`unknown budget ${a.budget}; use ${Object.keys(BUDGETS).join(", ")}`); }
    const g = need();
    if (a.optimize) {
      // a measuring field would be dropped without a word, so it is refused: an argument is honoured or refused, never dropped (#150)
      const extra = ["variants", "costs", "throttle", "network", "ready"].filter(k => a[k] != null);
      if (extra.length) return fail(`\`perf\` with optimize takes only \`budget\`: ${extra.map(k => `\`${k}\``).join(", ")} ${extra.length > 1 ? "are" : "is"} for measuring, in a call without optimize.`);
      // the checks that guard the switches: none when the file is not there, and a stop before anything changes when it
      // is there and cannot be read. Read as none, a file the reader refused left every switch unguarded. First of all:
      // read after the runtime layer was put in the project, a refused file had already cost three-runtime.js and game-runtime.json
      let read: ReturnType<typeof loadChecks> | null, saved: ReturnType<typeof loadChecks>["contract"] | null;
      try { read = CONTRACT ? checksIfPresent(S().cwd) : null; saved = read ? null : checksIfPresent(S().cwd, TESTS)?.contract ?? null; }
      catch (e) { return fail(`\`perf\` with optimize tried no switch and changed nothing, since the checks that guard it cannot be read: ${(e as Error).message}`); }
      const issued = read?.contract ?? null, contract = issued ?? (saved && onPage(saved, pageOf(g.homeUrl ?? g.url)).contract); // the project's own checks on this page stand in for a contract
      // the switches run inside the game's own runtime import; a game without it gets the import to add, once its saved
      // visual checks have their evidence (offerRuntime)
      // (no measuring first: the median it printed, 5 s later, changed nothing the agent does next, and the next call measures)
      if (!await g.queue(() => g.page.evaluate("!!window.__threeRuntime"))) return offerRuntime(g, S().cwd, issued ? null : contract);
      request.getStore()?.progress?.(0, 2, "Optimizing runtime switches");
      const r = await optimize(g, { contract, tests: !issued, budget: { ...BUDGETS.desktop, ...contract?.budget, ...named }, cwd: S().cwd });
      // the final check rides along: one tool call at the end of a session, not two, and never a background check lost at exit
      // (`ran`: the bytes of the contract it ran on; one issued again while the switches were tried is run, not taken from here)
      request.getStore()?.progress?.(1, 2, "Running final verification");
      const c = issued ? await runCheck(g, S().cwd, { result: r.check, ran: read!.checks.digest }) : contract ? r.check ?? await check(g, contract, { cwd: S().cwd, tests: true }) : null;
      return text(c ? `${r.text}\n\nFinal ${issued ? "check" : "test"}:\n${c.text}` : r.text);
    }
    const budget: Budget = { ...BUDGETS.desktop, ...contractOrNull(S().cwd)?.budget, ...named };
    const ready = a.ready as string | undefined;
    if (ready !== undefined) {
      try { if (!ready.trim()) throw new Error(); new Function(`return (${ready}\n)`); }
      catch { return fail("ready: give a synchronous JavaScript expression, e.g. window.gameReady === true"); }
    }
    const network = netArg(a.network) ?? (budget.firstSceneFrameMs ? "fast-4g" : ready !== undefined ? "broadband" : undefined);
    // the first visit's line, or the paused load's time with a slow one called out; then the loading overlay the sample
    // waited for, which the first frame may have been (a poster read as the scene, #164)
    const loaded = (p: PerfResult) => (p.firstFrame?.line ?? `Load to first frame: ${(g.loadMs / 1000).toFixed(1)} s.${slowStart(g.loadMs, g.software, g.compiles) && ` ${slowStart(g.loadMs, g.software, g.compiles)}`}`) + overlayText(p.overlay);
    const signal = callSignal.getStore();
    // an overlay still up after the wait is not waited for again in this call: a "click to start" card cost 5 s a measure
    const stuck = (p: PerfResult) => p.overlay && !p.overlay.cleared ? 0 : undefined;
    const costs = (p: PerfResult) => p.costs !== undefined ? `\n${costsText(p.costs, p)}` : "";
    const start = Date.now();
    const name = typeof a.budget === "string" ? a.budget : a.budget ? "given" : contractOrNull(S().cwd)?.budget ? "contract" : "desktop";
    const felt = (p: PerfResult) => ({ frameMs: p.work?.paced ? p.work.ms : p.median, assetMB: p.assetMB, ...p.firstFrame && { scriptMB: p.firstFrame.scriptMB, firstSceneFrameMs: p.firstFrame.ms ?? Infinity } });
    // mobile and quest are limits only: the frame is timed on this host's GPU, and throttle slows JavaScript alone (4 of 5)
    const proxy = budget.proxy ? `\nOnly the limits are a ${name === "quest" ? "headset" : "phone"}'s: the frame ran on this host's GPU, which is faster than a ${name === "quest" ? "headset" : "phone"}'s, so GPU work (shadows, post-processing, a high pixel ratio) costs more there than this says.` : "";
    if (a.variants?.length) {
      // the baseline and each variant measured on a fresh page, in one call: agents ran an `open` with URL switches and
      // a `perf` per variant, 40 model calls in one AA-3D cell. Two loads' medians differ by 2-4 times one sample's noise
      // (#163), so the page run is the unit: rounds of one baseline run and one run of each
      // undecided variant, in a rotating order, until each variant's ratio interval over the pooled baseline runs settles
      // (compare()), RUNS_CAP rounds, or CALL_CAP_S of the call
      const throttle = a.throttle as number | undefined, home = g.page.url(), short = { throttle, work: true, seconds: RUN_S, warmMs: RUN_WARM_MS };
      const vs = (a.variants as Variant[]).slice(0, 8).map((v, i) => ({ v, runs: [] as PerfResult[], pairs: [] as [number, number][], error: "", settled: false,
        label: v.label ?? ([v.query !== undefined && `?${v.query.replace(/^\?/, "")}`, v.hide?.length && `hide ${v.hide.join(", ")}`, v.pixelRatio && `pixel ratio ${v.pixelRatio}`, v.code && "code"].filter(Boolean).join(", ") || `variant ${i + 1}`) }));
      // the first visit (network) and the content table are timed or read once, on the first baseline run
      const reqProgress = request.getStore()?.progress;
      let doneRuns = 0;
      const totalRuns = (vs.length + 1) * (g.software ? 1 : RUNS_FLOOR);
      reqProgress?.(0, totalRuns, "Measuring baseline");
      const first = await perf(g, budget, { ...short, url: home, network, ready, costs: !!a.costs, signal }), bases = [first];
      doneRuns++;
      // a paced baseline's interval is the display's tick, the same 17 ms for every variant ("within the noise" for a
      // 1-draw-call one, #132): the variants are compared on their work then
      const paced = !!first.work?.paced, cost = (p: PerfResult) => Math.max(0.01, paced ? p.work?.ms ?? p.median : p.median);
      const stats = (ps: PerfResult[]) => ps.map(cost);
      let slowest = 0; // the slowest run so far: stop before a run that would carry the call past CALL_CAP_S, with the closing reload
      const timed = async <T>(f: () => Promise<T>) => { const t = Date.now(); try { return await f(); } finally { slowest = Math.max(slowest, Date.now() - t); } };
      const room = () => !signal?.aborted && Date.now() - start + 2 * slowest < CALL_CAP_S * 1000;
      // a software renderer's frame times say nothing of a GPU's: one run of every variant, for its counts
      const soft = !!g.software;
      for (let round = 0; round < RUNS_CAP; round++) {
        if (signal?.aborted) break;
        const todo = vs.filter(x => !x.settled && !x.error);
        if (!todo.length) break;
        const order: (typeof vs[number] | null)[] = [null, ...todo]; // null: the baseline
        let roundBase: PerfResult | undefined = round === 0 ? first : undefined;
        const roundRuns = new Map<typeof vs[number], PerfResult>();
        for (let k = round ? 0 : 1; k < order.length; k++) { // round 0's baseline run is `first`
          if (signal?.aborted || (!soft && !room())) break;
          const x = order[(k + round) % order.length]!;
          if (!x) {
            reqProgress?.(doneRuns, Math.max(totalRuns, doneRuns + 1), `Perf round ${round + 1}: baseline`);
            try { roundBase = await timed(() => perf(g, budget, { ...short, url: home, overlayMs: stuck(first), signal })); bases.push(roundBase); doneRuns++; }
            catch (e) { if (e instanceof CooperativeAbort) break; throw e; }
            continue;
          }
          try {
            reqProgress?.(doneRuns, Math.max(totalRuns, doneRuns + 1), `Perf round ${round + 1}: ${x.label}`);
            const run = await timed(() => perf(g, budget, { ...short, setup: variantSetup(x.v), url: variantUrl(home, x.v), overlayMs: stuck(first), signal }));
            x.runs.push(run);
            roundRuns.set(x, run);
            doneRuns++;
          } catch (e) {
            if (e instanceof CooperativeAbort) break;
            x.error = (e as Error).message.split("\n")[0]!;
          }
        }
        if (roundBase) for (const [x, run] of roundRuns) x.pairs.push([cost(roundBase), cost(run)]);
        const verdictOf = (x: typeof vs[number]) => x.pairs.length >= 2 ? comparePaired(x.pairs, paced) : compare(stats(bases), stats(x.runs), paced);
        if (round + 1 >= RUNS_FLOOR) for (const x of todo) x.settled = !!x.runs.length && verdictOf(x).settled;
        if (soft || !room()) break;
      }
      // the rows show the run nearest each side's median, so the baseline's verdict, costs and picture keep their shape
      const nearest = (ps: PerfResult[]) => { const m = stats(ps).sort((x, y) => x - y)[ps.length >> 1]!; return ps.reduce((b, p) => Math.abs(cost(p) - m) < Math.abs(cost(b) - m) ? p : b); };
      const near = nearest(bases), net = first.overBudget.filter(k => k === "scriptMB" || k === "firstSceneFrameMs");
      const base: PerfResult = near === first ? first : { ...near, firstFrame: first.firstFrame, overlay: first.overlay, costs: first.costs, overBudget: [...near.overBudget, ...net] };
      // draw calls and triangles are counts, not samples: halved draw calls read only "within the noise of the baseline" (#163)
      const change = (n: number, b: number, what: string) => { const pct = Math.round((n - b) / Math.max(b, 1) * 100); return Math.abs(pct) > 2 ? `${pct < 0 ? "−" : "+"}${Math.abs(pct)}% ${what}` : ""; };
      // each variant is a fresh load, so its asset MB is its own: `?tex=lite` showed no size change beside its times
      const mb = (n: number) => Math.round(n * 10) / 10, assetChange = (p: PerfResult) => mb(p.assetMB) !== mb(base.assetMB) ? `${mb(base.assetMB)} → ${mb(p.assetMB)} MB of assets` : "";
      const counts = (p: PerfResult) => [change(p.calls, base.calls, "draw calls"), change(p.triangles, base.triangles, "triangles"), assetChange(p), p.fillMpx !== base.fillMpx && `${base.fillMpx} → ${p.fillMpx} Mpx filled`,
        mb(p.targetMB) !== mb(base.targetMB) && `${mb(base.targetMB)} → ${mb(p.targetMB)} MB of render targets`].filter(Boolean).join(", ");
      const line = (label: string, p: PerfResult, verdict: string) => `${label}: ${p.median} ms median (p95 ${p.p95})${p.work ? `, work ${p.work.ms} ms` : ""}, ${p.calls} draw calls, ${p.triangles} triangles; ${verdict}`;
      const rows = [line("baseline", base, budgetText(base.overBudget, budget, felt(base), name)),
        ...vs.map(x => x.runs.length ? line(x.label, nearest(x.runs), [(x.pairs.length >= 2 ? comparePaired(x.pairs, paced) : compare(stats(bases), stats(x.runs), paced)).text, counts(nearest(x.runs))].filter(Boolean).join("; ")) : `${x.label}: ${x.error || "not measured: the call reached its time limit first"}`)];
      const bc = stats(bases), mean = bc.reduce((s, c) => s + c, 0) / bc.length, sd = Math.sqrt(bc.reduce((s, c) => s + (c - mean) ** 2, 0) / Math.max(1, bc.length - 1));
      const spread = `Baseline over ${bc.length} load${bc.length > 1 ? "s" : ""}: ${bc.sort((x, y) => x - y)[bc.length >> 1]} ms median${paced ? " work" : ""}, runs spread ${Math.round(sd / mean * 100)}%.`;
      let reloadNote = "The page is reloaded as it was.";
      if (signal?.aborted) {
        owed.add(g);
        reloadNote = "Stopped early: the page will reload on the next call.";
      } else {
        await g.reload(undefined, home); // nothing a variant hid, changed or loaded with stays in the page
        await recordPlain("perf", await shot(g, "perf"), Date.now() - start, { perf: base });
      }
      const softLine = soft ? "Software renderer (no GPU): its frame times say nothing of a GPU's, so each variant ran once and is compared on its counted draw calls and triangles; time them on a machine with a GPU.\n" : "";
      const out = `${softLine}${rows.join("\n")}${slowed(throttle)}${proxy}\nWork: the median of the frames that drew, of ${WORK_IS}.${paced ? ` The baseline's ${base.median} ms is pacing, not work, so each variant is compared on its work: ${PACED}` : ""}\n${spread} ${loaded(base)}\n${hostLoad()} ${gpuLine(g)}\n${reloadNote}${costs(base)}`;
      if (signal?.aborted && signal.reason === "limit") { request.getStore()?.usage?.fail("timeout"); return fail(out); }
      return text(out);
    }
    const n = g.errors.length;
    request.getStore()?.progress?.(0, 2, "Measuring frame performance");
    const { p, pic } = await g.queue(async () => ({ p: await perf(g, budget, { passes: !g.software, work: true, throttle: a.throttle, network, ready, costs: !!a.costs, signal }), pic: await shot(g, "perf") })); // one entry, so a socket check cannot run between the measure and its picture
    await recordPlain("perf", pic, Date.now() - start, { perf: p });
    // a frame loop that throws every frame is fast because it stops early: atlantis read "0.3 ms median, 1 draw call; within budget"
    const thrown = g.errors.length - n;
    const over = budgetText(p.overBudget, budget, felt(p), name) + (thrown ? `, but the page threw ${thrown} errors while measuring (below), so this may be a frame cut short` : "") + (g.software && p.overBudget.includes("frameMs") ? `; ${SOFTWARE_NOTE}` : "");
    // the median judges the budget; a p95 over two budget frames is a hitch a viewer sees all the same ("within budget" beside p95 70 ms)
    if (p.overBudget.length) request.getStore()?.usage?.note("overBudget");
    if (!p.overBudget.includes("frameMs") && p.p95 > 2 * budget.frameMs) request.getStore()?.usage?.note("hitch");
    const hitch = !p.overBudget.includes("frameMs") && p.p95 > 2 * budget.frameMs ? `; but p95 ${p.p95} ms: 1 frame in 20 takes over two budget frames, a hitch a viewer sees` : "";
    // a script over budget named no file (the starter's 2.35 MB was three.js unminified, as served from node_modules)
    const scripts = p.overBudget.includes("scriptMB") && p.firstFrame?.scripts.length ? `\nLargest scripts: ${p.firstFrame.scripts.map(s => `${s.name} ${s.MB} MB`).join(", ")}. Fix: serve a production build (vite build minifies three.js and drops what the page does not import), compressed.` : "";
    // many lights: what they cost, measured with them off on a fresh page (the warehouse's 18 point lights went unnamed)
    const lights = await g.queue(() => g.page.evaluate(LIGHTS)).catch(() => null) as Lights | null;
    let lightLine = "";
    const home = g.page.url();
    if (manyLights(lights)) {
      const many = lights.point + lights.spot > 8, what = many ? "point and spot lights" : "shadows";
      request.getStore()?.progress?.(1, 2, `Measuring ${what}`);
      // clustered point lights stay on: they are not the ones counted
      const code = many ? `scene.traverse(o => { if (o.isPointLight${lights.clustered ? " && o.castShadow" : ""} || o.isSpotLight || o.isRectAreaLight) o.visible = false; })` : "scene.traverse(o => { if (o.isLight) o.castShadow = false; })";
      try {
        const off = await perf(g, budget, { setup: variantSetup({ code }), url: home, throttle: a.throttle, work: true, overlayMs: stuck(p), signal });
        const cost = (q: PerfResult) => p.work?.paced ? q.work?.ms ?? q.median : q.median; // a paced interval says nothing of the lights (#132)
        lightLine = `\n${lightsText(lights, { ms: +(cost(p) - cost(off)).toFixed(2), frame: cost(p), noise: p.noiseMs, what, software: g.software })}`;
      } catch (e) {
        if (e instanceof CooperativeAbort) owed.add(g);
        lightLine = `\n${lightsText(lights, undefined, g.software)}`;
      }
    }
    if (signal?.aborted) owed.add(g);
    else await g.reload(undefined, home); // a fresh frame 0, as every reloading call leaves it: a plain perf left the page at frame 152
    // the rest as words with units: a JSON tail ({"textureMax":887, …}) left agents asking 887 of what
    const more = `Textures ${p.textureMB} MB on the GPU (largest ${p.textureMax} px), ${p.programs} shader programs, pixel ratio ${p.pixelRatio}, heap ${p.heapMB ?? "unknown"} MB, ${p.longTasks} long tasks, ${p.gcPauses} frames over 3× the median (GC-like pauses); noise between two samples ${p.noiseMs} ms.`;
    // the work apart from the interval: a frame that draws nothing new waits for the 60 Hz tick here (#132)
    const under = underReadNote(p.median, p.work);
    const work = p.work ? `\nWork per frame: ${workText(p.work)}; ${WORK_IS}.${p.work.paced ? ` The ${p.median} ms between frames is pacing, not work, so the budget judged the work: ${PACED}` : ""}${under ? ` ${under}` : ""}` : "";
    // what the page fetched, by name: the served folder's 990 MB of raw downloads read as its assets (#131)
    const fetched = p.assets.length || p.unsized ? `\nAssets are the files this load fetched${p.assets.length ? `, largest ${p.assets.map(x => `${x.name} ${x.MB} MB`).join(", ")}` : ""}${p.unsized ? `; ${p.unsized} more gave no size (from another origin without Timing-Allow-Origin, or cached), so the total leaves them out` : ""}.` : "";
    // a download over budget names what cuts its largest file, when the project holds it (#163): a model's shrink call as
    // `model_audit` words it (1024 px: a cap at the desktop guide's 2048 leaves the commonest big texture as it is), or for
    // an image the words of the over-budget texture list (`perf` with optimize, `check`)
    const big = p.overBudget.includes("assetMB") ? p.assets[0]?.file : undefined;
    const model = big && /\.(gl(b|tf)|usd[acz]?)$/i.test(big) ? pageFix(S().cwd, big, Math.min(1024, budget.textureMax), (p.assetMB - budget.assetMB) * 2 ** 20) : null;
    const fix = !big ? "" : model ? `\n${model}`
      : /\.(png|jpe?g|webp|avif|gif|bmp|ktx2|hdr|exr)$/i.test(big) ? `\nFix: resize or compress ${relative(S().cwd, big)}.` : "";
    return text(`${p.median} ms median frame (p95 ${p.p95} ms, ${p.fps} fps on average), ${p.calls} draw calls, ${p.triangles} triangles, ${p.assetMB} MB assets; ${over}${hitch}${slowed(a.throttle)}${proxy}${scripts}${lightLine}${work}${fetched}${fix}\n${loaded(p)}\n${hostLoad()} ${gpuLine(g)}\n${more}\n${fillText(p)}${p.passes ? `\n${passesText(p.passes)}` : ""}${costs(p)}`);
  },

  async invariants() {
    const g = need();
    return text((await invariants(g)).text);
  },

  // each check is told as it finishes (notifications/progress), and the run stops between checks on a cancel or before the
  // next check would pass the call's limit, answering with those that ran: it was silent for 6 to 16 min, a cancel did
  // nothing, and a run cut at the limit lost every finished check (2026-11-30)
  async test(a) {
    const g = need(), req = request.getStore(), end = Date.now() + 2 * LIMIT_MS; // `test` is LONG
    const stop = (mean: number) => req?.cancelled ? "the call was cancelled"
      : Date.now() + Math.max(mean * 1.5, 1_000) > end ? `the call's ${Math.round(2 * LIMIT_MS / 1000)} s limit was near` : "";
    const only = a.only === undefined ? undefined : [a.only].flat().map(String);
    req?.usage?.testing(g);
    const result = await runCheck(g, S().cwd, { tests: true, reload: false, stop, progress: req?.progress, signal: callSignal.getStore(), only });
    // An unchanged cached run is not a fresh execution.
    req?.usage?.note(req.testOutcome ?? "testIncomplete");
    if (result.aborted && result.abortedReason === "limit") { req?.usage?.fail("timeout"); return fail(result.text); }
    return text(result.text);
  },


  async model_audit(a) {
    const dir = resolve(a.cwd);
    if (!a.shrink) return text(assetsText(dir, a.path ?? ".", a.target ?? "site"));
    const file = resolve(dir, a.path ?? "");
    if (a.path && USD.test(file)) throw new Error(`model_audit: shrink rewrites .glb and .gltf files only: ${CONVERT(a.path)}`);
    if (!a.path || !existsSync(file) || !/\.gl(b|tf)$/i.test(file)) throw new Error("model_audit: shrink rewrites one .glb or .gltf file: give it as path");
    request.getStore()?.progress?.(0, 1, `Shrinking ${basename(file)}`);
    const resize = typeof a.shrink.textures === "number";
    if (resize) await sharedChrome(); // textures are resized in the shared Chrome's canvas
    const s = await shrink(file, { textures: a.shrink.textures, triangles: a.shrink.triangles, drop: a.shrink.drop, out: a.shrink.out && resolve(dir, a.shrink.out) }, resize ? chrome : undefined);
    return text(shrinkText(dir, file, s, a.target ?? "site"));
  },
  // the modelling scene is a page of the shared Chrome, launched when first needed, as reference's canvas is
  // (a getter: a page lost with its Chrome reruns on a new one)
  async model_run(a) {
    request.getStore()?.progress?.(0, 1, "Running model script");
    const cwd = resolve(a.cwd), r = await modelRun(async () => { await sharedChrome(); return chrome!; }, cwd, script(cwd, a), a.searched);
    if (r.failed) {
      request.getStore()?.usage?.fail("evalThrow");
      return fail(r.text);
    }
    return text(r.text);
  },
  async model_look(a) {
    request.getStore()?.progress?.(0, 1, "Rendering model views");
    const r = await modelLook(async () => { await sharedChrome(); return chrome!; }, resolve(a.cwd), { object: a.object, cameras: a.cameras, size: a.size });
    return { content: [{ type: "text", text: r.text }, ...r.jpeg ? [{ type: "image" as const, data: r.jpeg, mimeType: "image/jpeg" }] : []] };
  },
  async unity_export(a) {
    request.getStore()?.progress?.(0, 1, "Exporting Unity scene");
    const r = await unityExport(need(), S().cwd, { out: a.out, name: a.name });
    if (r.failed) {
      request.getStore()?.usage?.fail("evalThrow");
      return fail(r.text);
    }
    return text(r.text);
  },
  async reference(a) {
    const dir = resolve(a.cwd), { file, name } = pictureFile(dir, a.file);
    request.getStore()?.progress?.(0, 1, a.compare ? `Comparing ${name} with page` : `Analyzing ${name}`);
    let lookPng: string | undefined, kept = false;
    if (a.compare) {
      if (!S().game) throw new Error("reference: compare needs the page open: call `open` first, or leave compare out to read the picture alone");
      const cam = a.camera ? namedOr(dir, a.camera) : viewpoint(dir, file); kept = !a.camera && !!cam;
      const quiet = { peek: true, surfaces: false }; // the reply shows only the picture, so the look leaves nothing for the next look to compare against
      lookPng = (await (cam ? lookFrom(S().game!, cam, quiet) : look(S().game!, quiet))).picture;
    }
    await sharedChrome(); // the canvas work runs in the shared Chrome, page open or not
    const r = await reference(chrome!, { file, crop: a.crop, grid: a.grid, sample: a.sample, look: lookPng, cells: a.cells }, name);
    return { content: [{ type: "text", text: (kept ? `The page's look is from cameras.json's viewpoint for ${basename(file)}.\n` : "") + r.text }, { type: "image", data: r.jpeg, mimeType: "image/jpeg" }] };
  },

  async asset_search(a) {
    const { search, pick } = await import("./asset.ts");
    const agent = a.model || client; // Claude Code tells a server its own name, never the model's
    if (a.pick) {
      request.getStore()?.progress?.(0, 1, `Downloading ${a.kind ?? "model"} asset`);
      return text(await pick(a.pick, a.kind ?? "model", resolve(a.cwd), agent, a.height, a.textures, a.format, a.snippet));
    }
    if (a.snippet) throw new Error("snippet: use with a GLB model pick");
    request.getStore()?.progress?.(0, 1, `Searching ${a.kind ?? "model"} library`);
    // the crop and the contact sheet are drawn in the shared Chrome's canvas, launched when first needed
    const shared = async () => { await sharedChrome(); return chrome!; };
    let cut: string | undefined;
    if (a.image) { const { file, name } = pictureFile(resolve(a.cwd), a.image); cut = (await reference(shared(), { file, crop: a.crop }, name)).jpeg; }
    const s = await search({ ...a, image: cut }, agent, a.cwd && resolve(a.cwd), a.sheet === false ? undefined : shared);
    const jpeg = (data: string): Content => ({ type: "image", data, mimeType: "image/jpeg" });
    return { content: [{ type: "text", text: s.text }, ...cut ? [jpeg(cut)] : [], ...s.sheet ? [jpeg(s.sheet)] : []] };
  },
  async sheet(a) {
    request.getStore()?.progress?.(0, 1, "Generating picture sheet");
    const { sheet } = await import("./sheet.ts");
    // the free sheet and any crop are drawn in the shared Chrome's canvas, launched when first needed
    const shared = async () => { await sharedChrome(); return chrome!; };
    const r = await sheet(shared, a as never);
    return { content: [{ type: "text", text: r.text }, ...r.jpeg ? [{ type: "image" as const, data: r.jpeg, mimeType: "image/jpeg" }] : []] };
  },
};

// shown to the model in its system prompt, so it reaches for these tools even when no skill triggers
const INSTRUCTIONS = "Use these `paprika` tools instead of Playwright or Chrome DevTools to run, see, test, play or profile any three.js, React Three Fiber or WebGL page in Chrome or Firefox (game, viewer, configurator, simulation, shader demo). " +
  "`open` runs the page in headless Chrome (by default) on a paused, seeded clock, so the same inputs always give the same frames and state; `look` shows what a viewer sees and lists what is on screen and what never appears (a model loaded at the wrong scale, out of view or not loaded at all shows only there). " +
  "`look`'s `Lighting:` and `Surfaces:` lines name the object, where it is and the number that fixes it. " +
  "Search for the tool by what you need: `look` to see the page, `interact` to play it, `observe` to read its state, `eval` to run code in it, `feel` to measure how an event reacts, `perf` to time it against a budget, `model_run` to build a model in code (three and Manifold, as in Blender) and `model_look` to see it from four sides, saved as a .glb the page loads, `unity_export` to hand the scene to Unity as a project, `asset_search` for a ready-made model (" + MODELS + ", CC BY or CC0), PBR texture or HDRI sky from the hosted library. " +
  "Before building a character, creature, vehicle, building, prop, surface texture or sky in code, search `asset_search` for it, as paprika-make's picking round does (https://github.com/Keeno-Corp/paprika3d/blob/main/skills/paprika-make/sheets.md#the-picking-round): `pick` a close hit (it writes the loading code and the credit line in CREDITS.md) and build in code only what no search finds. " +
  "For a requested style or library, check paprika3d://skills/threejs-game/SKILL.md before writing shaders or geometry. " +
  "Calls on the same game run one at a time: a call made while another on that game still runs, one moved to the background included, waits for it to finish, and its reply starts with how long it waited; calls on other games (`open`'s `game` name) run beside it.";

// the calls queued or running, in order, named by a call that waits behind them (an `interact` queued
// 111 s behind a backgrounded look sheet and nothing said so; #206: naming only the running one, a look that waited
// 18.8 min behind a look said it waited for `perf`)
const HOOK = "after-edit hook"; // queued for the control socket's check
// the same in a project with no saved checks, where it only reloads the page and rechecks Lighting and Surfaces: named
// "the check of the saved checks", a 27-50 s wait read as a replay of the agent's last interact (public #329)
const HOOK_BARE = "after-edit hook recheck";
const savedChecks = (dir: string) => existsSync(join(dir, "game-tests.json")) || existsSync(join(dir, "game-contract.json"));
const BARE = "the after-edit hook's recheck of the reloaded page's Lighting and Surfaces lines (the project has no saved checks)";
const unqueue = (s: Slot, q: { name: string }) => { const i = s.queued.indexOf(q); if (i >= 0) s.queued.splice(i, 1); };
/** What a call waited for: the one call ahead of it, or each of them in order. */
function aheadOf(ahead: { name: string }[]): string {
  const one = (n: string) => n === HOOK ? "the after-edit hook's check of the saved checks" : n === HOOK_BARE ? BARE : `the \`${n}\` call`;
  if (ahead.length < 2) return ahead[0] ? one(ahead[0].name) : "the calls";
  const names = ahead.map(q => q.name === HOOK ? "the after-edit hook's check" : q.name === HOOK_BARE ? "the after-edit hook's Lighting and Surfaces recheck" : `\`${q.name}\``);
  return `the ${ahead.length} calls ${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}
/** Runs one tools/call after every earlier one for its game (a client may send them in parallel; calls for other games
    run beside it, and a tool that takes no `game` runs with the main game's calls);
    a tool's own failure is an isError result for the model. */
// Tools that read or drive the page reload it first when the sources changed since it loaded: agents reopened with
// `open` after every edit, one model call each (21 in an AA-3D cell).
/** Whether a game's `open` arguments name a page on another host: none of its sources are in cwd, so no edit there
    reloads it (an agent writing screenshots into the cwd reloaded a remote site on every `interact`, 25 to 40 s each).
    A localhost or LAN url stays local: its server may read cwd. */
export const remotePage = (opened: { url?: unknown; command?: unknown }): boolean => {
  if (opened.command || typeof opened.url !== "string" || !/^https?:\/\//.test(opened.url)) return false;
  try { const h = new URL(opened.url).hostname; return !isLoopbackHost(h) && !/^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)|\.local(host)?$/.test(h); } catch { return false; }
};
const FRESH = new Set(["observe", "eval", "interact", "look", "feel"]);
// reload() sets loadMs; the time shows a slow software-GL reload as the cost of this call (AA-3D: 570 such lines)
const reloaded = (ms: number) => `Reloaded (sources changed), ran on the new code from frame 0 (ready in ${(ms / 1000).toFixed(1)} s).\n`;
// Vite may already have reloaded on its own timer, taking the page's pending reload flag with it.
function devReloaded(ms: number | undefined, path: string | null, log: string[], from: { length: number; last?: string }): string {
  const lines = log.slice(since(log, from));
  const dep = lines.find(l => /optimized dependencies changed\. reloading/.test(l));
  if (ms === undefined && !dep && !lines.some(l => /\bpage reload\b/.test(l))) return "";
  const ready = ms === undefined ? "" : ` (ready in ${(ms / 1000).toFixed(1)} s)`;
  const why = dep ? `Vite optimized a dependency the page imported after it started (its log: "${dep.trim().slice(0, 200)}"); name that package in optimizeDeps.include in vite.config, or restart the dev server once after adding a dependency, and these reloads stop`
    : path && path !== "*" ? `a file it serves changed: ${path}` : "a file it serves changed, or it optimized a dependency the page imported after it started (name that package in optimizeDeps.include)";
  return `Reloaded first: the dev server sent the page a reload after your last call (${why}), so this ran on the new page from frame 0${ready}; state earlier calls set is gone.\n`;
}
const devReload = (g: Game) => g.queue(() => g.page.evaluate("window.__harness?.devReload ?? null") as Promise<{ path: string | null } | null>).catch(() => null);
// an agent killed the harness's Chrome to measure in its own (AA-3D excavator cell); the next call failed with "detached
// Frame" and it reopened by hand, each time
const HOOK_RESET = "The after-edit hook reran its checks since your last call, so the page restarted at frame 0.\n";
const HOOK_PAUSED = "The after-edit hook's rerun of the saved checks paused between checks for this call and goes on after it; the page restarted at frame 0.\n";
const HOOK_RESET_BARE = "The after-edit hook reloaded the page since your last call to recheck its Lighting and Surfaces lines (the project has no saved checks), so the page restarted at frame 0.\n";
const REOPENED = "Reopened first: the game's page had closed (a call before this one hung, or Chrome was killed or crashed), so the game was opened again and this ran from frame 0.\n";
// a reopen's new folder, which no other reply names: the hooks find a session's runs by the folders its replies name
const newRun = () => `Run folder: ${S().game!.runDir}`;
const gone = () => { const g = S().game; return !!g && (!!g.abandoned || g.page.isClosed() || !g.page.browser().connected); }; // Chrome died, or a hung page was closed
async function reopen() { await TOOL_FNS.open(S().opened); }
{ // a game being opened counts toward MAX_GAMES before its page exists
  const open = TOOL_FNS.open!;
  TOOL_FNS.open = async a => { const s = S(); s.opening = true; try { return await open(a); } finally { s.opening = false; } };
}
// an engine game (open's `engine`) answers the tools that work on it through its bridge, and closes when a page opens
const nativeReply = (r: NativeResult): Result => ({ content: [{ type: "text", text: fit(r.text) }, ...r.image ? [{ type: "image" as const, ...r.image }] : []], ...r.failed && { isError: true } });
async function closeNative(s: Slot) { const n = s.native; s.native = null; await n?.close().catch(() => {}); }
for (const name of Object.keys(TOOL_FNS).filter(nativeTool)) {
  const page = TOOL_FNS[name]!;
  TOOL_FNS[name] = async a => {
    const n = S().native;
    if (!n) return page(a);
    if (name === "interact" && (a.watch !== undefined || a.sweep !== undefined)) refuseInput("interact watch and FPS sweep need a browser page");
    return nativeReply(await runNative(name, n, a));
  };
}
{
  const page = TOOL_FNS.open!;
  TOOL_FNS.open = async a => {
    const s = S();
    await closeNative(s);
    if (a.engine === undefined) return page(a);
    if (!isNative(a.engine)) throw new Error(`engine: one of ${NATIVE.join(", ")}`);
    for (const k of ["url", "command", "browser", "device", "network", "reducedMotion", "dpr"]) if (a[k] !== undefined) throw new Error(`${k} is for a browser page; an engine game opens from its project folder (cwd) alone`);
    const size = a.size as [number, number] | undefined;
    if (size && !(size.length === 2 && size.every(n => Number.isInteger(n) && n >= 200 && n <= 4096))) throw new Error("size: width and height from 200 to 4096, as [width, height]");
    if (!existsSync(resolve(a.cwd))) throw new Error(`cwd ${resolve(a.cwd)} does not exist; pass the game project's folder`);
    await closeGame();
    const { game, wrote, reused } = await openNative(a.engine, resolve(a.cwd), { size });
    s.native = game; s.cwd = game.cwd; s.opened = { ...a };
    return text(await nativeOpenText(game, wrote, reused));
  };
}
if (PUBLISHED) TOOL_FNS[REPORT_TOOL.name] = async a => text(await reportTool(a, S().game?.runDir));
// `publish` (src/publish.ts): the key and the build stay in the server; the reply holds the URL, never the secret
TOOL_FNS.publish = async a => {
  request.getStore()?.progress?.(0, 1, "Publishing project");
  const { publish } = await import("./publish.ts");
  return text(await publish(resolve(a.cwd), { client, model: a.model }, { slug: a.slug, rotate: a.rotate === true, playtest: a.playtest === true, feedback: a.feedback === true, email: typeof a.email === "string" ? a.email : undefined }));
};

/** For the finish check (hooks/before-stop.ts): when this game was last played or looked at, and a plain look's fault
    lines (Lighting, Surfaces, Surface), which stay until the next plain look, and the run's first look's (first-test.json). A look also notes the sources its page ran
    (for the next look's closed lines) and, from the game's own camera (`own`), the hook's fault baseline. Returns the
    look's reply text. */
function noteTest(g: Game, l?: Look, own = true): string {
  const f = join(g.runDir, "last-test.json");
  let was: { faults?: string[] } = {};
  try { was = JSON.parse(readFileSync(f, "utf8")); } catch {}
  // from the Look, not the reply: a look repeating the last one's faults prints them as one line
  const faults = l ? faultLines(l).filter(x => /^(Lighting|Surfaces|Surface|Skinned scale): /.test(x)) : was.faults ?? [];
  try { writeFileSync(f, JSON.stringify({ at: new Date().toISOString(), faults })); } catch {}
  // the run's first look's lines, which the finish check leaves out: lines there before the agent's changes were
  // repeated at every stop and dismissed ("that was there before my changes", 31 notes)
  const first = join(g.runDir, "first-test.json");
  if (l && !existsSync(first)) try { writeFileSync(first, JSON.stringify({ at: new Date().toISOString(), faults })); } catch {}
  if (l) {
    lookPrint.set(g, S().loadedPrint);
    // not faultLines: its picture-based Surface line is one the hook's recheck (faultsNow) never makes. A look after play
    // (interact to frame 120) never replaces the fresh page's baseline, which every later recheck at frame 0 compares with;
    // a look whose z-fighting check stopped at its work or triangle limit keeps the baseline's Surfaces lines it may have missed
    const base = hookFaults.get(g);
    if (own && (!base || base.frame === l.frame)) hookFaults.set(g, { frame: l.frame, lines: faultDiff(base?.lines ?? [], [...l.setup ?? [], ...l.surfaces ?? []], !!l.unchecked).kept });
  }
  return l ? short("look", lookText(l)) : "";
}

// Every call has a bound (#29). A page whose main thread spins (an endless loop in the game, or a setState, frame or eval
// that never returns) answered nothing until puppeteer's 180 s, and nor did the next call. While a call runs, its page is
// pinged once a second on a session of its own; a page that answered no ping for the whole bound is hung, and is thrown
// away (game.abandon(): its context closed, other games' pages untouched). The bound is on silence, not on the call: one
// clock step evaluate is one main-thread task (a check keypoint's 60 frames, a feel run), so a slow software-GL step is
// silent for a while without being hung. A call whose page keeps answering runs to the old limit: an `interact` ran 35 min
// in an AA-3D excavator cell, waiting on something that never came. Checks, opens, `perf` with optimize and a reload under any call get twice as long.
// A page is heard through its frames and compiles too (Game.progress, told on a binding the watchdog's session hears
// while the main thread is busy): a frame stepped counts as an answer, and a GPU shader or pipeline compile in flight
// makes the bound 4 times as long, so SwiftShader linking a TSL page for a minute is not a loop (#371, #385).
// One frame with no compile in it can outlast the bound too (#335): a software renderer that showed life in this call
// gets 2.5 times the bound under every tool, and a page whose slowest frame so far held the thread for t is waited on
// for 3t, 4 times the bound at most, so a loop still ends. A client that sent a progress token is told every 10 s of
// silence how long the page has been busy and how long the call waits.
const LIMIT_MS = Number(process.env.PAPRIKA3D_CALL_LIMIT_MS) || 10 * 60_000;
const GRACE_MS = Number(process.env.PAPRIKA3D_ABORT_GRACE_MS) || 12_000;
const callSignal = new AsyncLocalStorage<AbortSignal>();
/** The MCP request a tool call runs for: its progress token's sender, and whether the client cancelled it. */
type McpRequest = { cancelled: boolean; abort?: () => void; progress?: (done: number, total: number, line: string) => void;
  /** the tool this tools/call request named; what its `open` learned for telemetry, and its reply's run folder line, where
      the dev notice goes; the fixed class of an argument refusal, which telemetry keeps instead of the reply; and
      the timestamp when execution dequeued (so telemetry ms excludes queue wait) */
  usage?: UsageCall; testOutcome?: "testIncomplete" | "testEmpty" | "testPassed" | "testFailed";
  tool?: string; open?: Record<string, unknown>; runAt?: string; refused?: string; startedAt?: number };
const request = new AsyncLocalStorage<McpRequest>();
let usage: ReturnType<typeof startUsage>;
function counted(ctx: McpRequest, result?: Result) {
  const call = ctx.usage;
  if (!call || !usage) return;
  try { usage.add(call.day, call.finish(result, ctx.cancelled, !!ctx.refused, Date.now(), usage.diagnostics)); }
  catch { /* An observation cannot fail an RPC. */ }
}
const BOUND_MS = Number(process.env.PAPRIKA3D_BOUND_MS) || 30_000;
const BUSY_MS = Math.min(10_000, BOUND_MS / 2);
const LONG = new Set(["open", "check", "contract", "test"]); // `test` reruns the same saved checks as the hook's `check` (#205)
class Hung extends Error {}
/** The one reply for a call stopped because its page hung or never finished: what happened, and that the game starts over. */
// on a busy host the page can be starved rather than stuck: four of four testers' agents searched their code for a loop at
// load 64 to 98 on 8 cores, and the same call passed on the next try
// and on a software renderer one frame can outlast the bound: a WebGPU runner's 3.2 s frame at 1.8x its instances, in a
// `perf` variant, read as an endless loop
// and a page that kept answering while its steps ran was only asked for more frames than one call holds: { wait: 3000 }
// meant as 3 s ran 10 min and read as a hang, so that reply says how far the steps got instead
const hung = (name: string, what: string, software = false, ran?: string) => {
  const load = loadavg()[0]!, cores = cpus().length, busy = load > cores * 2;
  if (ran) return new Hung(`\`${name}\` ${what}, so the harness closed its page: the next call opens the game again at frame 0. ${ran}`);
  return new Hung(`\`${name}\` ${what}, so the harness closed its page: the next call opens the game again at frame 0. ${busy && software
    ? `The host is busy (load ${load.toFixed(0)} on ${cores} cores), which can starve the page. On this software renderer (no GPU) one frame or load of a heavy page can take that long: ask for less in one call (fewer variants, lower counts, fewer frames, a smaller viewport) or run the call again before looking for a loop. If it hangs again, find`
    : busy
    ? `The host is busy (load ${load.toFixed(0)} on ${cores} cores), which can starve the page: run the call again before looking for a loop. If it hangs again, find`
    : software ? "On this software renderer (no GPU) one frame or load of a heavy page can take that long: ask for less in one call (fewer variants, lower counts, fewer frames, a smaller viewport) before looking for a loop. If it hangs again, find"
    : "Find"} what never ends before running it again: an endless loop in the game or in code you ran, or a frame that waits on something that never comes (a network request, audio, a worker).`);
};
/** What a client is told while a call waits on a page that answers nothing: for how long, why that may be no hang, and when the wait ends. */
export const busyLine = (quietMs: number, boundMs: number, why: { compiles?: number; software?: boolean; slowest?: number }): string => {
  const reason = why.compiles ? `${why.compiles} GPU shader or pipeline compile${why.compiles === 1 ? "" : "s"} in flight`
    : why.slowest ? `its slowest frame so far took ${(why.slowest / 1000).toFixed(1)} s` : why.software ? "software renderer, no GPU" : "";
  return `Page busy for ${Math.round(quietMs / 1000)} s${reason && ` (${reason})`}; waiting up to ${Math.round(boundMs / 1000)} s before closing it as hung`;
};
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms));
/** For steps cut at the call's limit while the page kept answering: the frames stepped of those asked, the step that asks
    for the most, and the state reached (observe(), read before the page is closed). */
async function stepped(g: Game): Promise<string> {
  const { asked, most, now } = g.stepping!, n = now(), f = (k: number) => k.toLocaleString("en-US");
  const state = await Promise.race([g.page.evaluate("JSON.stringify(window.__game?.observe?.() ?? null)").catch(() => null), sleep(3_000).then(() => null)]) as string | null;
  return `The page kept answering: it had stepped ${f(n)} of the ${f(asked)} frames its steps ask for (${f(Math.round(asked / 60))} s of game time at 60 Hz${most && most.frames > asked / 2 ? `; step ${most.at}, { ${Object.entries(most.step).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ")} }, is ${f(most.frames)} frames alone` : ""}). A wait and a step's frames count frames, not milliseconds: { wait: 60 } is one second. Ask for fewer frames in one call.${state && state !== "null" ? `\nState reached: ${state.length > 600 ? `${state.slice(0, 600)}…` : state}` : ""}`;
}
/** p, unless the page of `page()` stops answering for the bound or p outlives the limit, counted from `start` (the
    call's, so its rerun after a navigation gets only what is left). On limit or cancellation while responsive, aborts
    the call's AbortController first and waits GRACE_MS for cooperative cleanup before escalating to abandon(). */
export async function guarded<T>(
  pOrFn: Promise<T> | ((signal: AbortSignal) => Promise<T>),
  name: string,
  page: () => Game | null,
  long = LONG.has(name),
  start = Date.now(),
  externalController?: AbortController,
): Promise<T> {
  // the bound grows with the host's load: at load 64 to 98 on 8 cores a look's pass alone was silent for 30 s, and
  // pages that were starved, not stuck, were thrown away 20 to 36 times a cell
  const limit = long ? 2 * LIMIT_MS : LIMIT_MS;
  const ac = externalController ?? new AbortController();
  const req = request.getStore();
  let wakeUp: (() => void) | null = null;
  const wake = () => { wakeUp?.(); wakeUp = null; };
  const onAbort = () => wake();
  ac.signal.addEventListener("abort", onAbort, { once: true });
  const prevAbort = req?.abort;
  if (req) {
    req.abort = () => { prevAbort?.(); if (!ac.signal.aborted) ac.abort("cancelled"); wake(); };
    if (req.cancelled && !ac.signal.aborted) ac.abort("cancelled");
  }
  const p = typeof pOrFn === "function" ? callSignal.run(ac.signal, () => pOrFn(ac.signal)) : pOrFn;
  // a reload under any call (`perf`'s own, one after an edit) is the same load an open waited twice the bound for: a page
  // whose load held the main thread for longer than the bound and less than twice it opened, and `perf` then closed it
  let done = false, heard = start, loading = false, busyTold = 0, at = 0, of = 1;
  // MCP wants each progress value above the last: a busy line goes halfway to the tool's next whole count
  const tellClient = req?.progress;
  if (req && tellClient) req.progress = (d, t, line) => { at = d; of = t; tellClient(d, t, line); };
  const bound = () => (long || loading ? 2 : 1) * BOUND_MS * Math.min(4, Math.max(1, loadavg()[0]! / cpus().length)); // 4x at most: an endless loop still ends in 2 min
  const settled = p.then(() => { done = true; wake(); }, () => { done = true; wake(); });
  // a ping is pending at every moment, never waited on: a page stepping slow frames frees its main thread for one task
  // after each frame past a second (`step` in inject/clock.js), and a ping waited on for its 1 s and sent again a second
  // later was pending half the time, so a page whose frames came near a multiple of 2 s missed every one of them and was
  // closed at the bound while it answered (6 s frames under SwiftShader, each ending 0.2 s after a ping's second)
  const ping = (g: Game) => { g.alive().then(ok => { if (ok && !done) heard = Date.now(); }); };
  try {
    for (;;) {
      const waitTick = new Promise<void>(r => {
        if (done) { r(); return; }
        const t = setTimeout(() => { wakeUp = null; r(); }, 1_000);
        wakeUp = () => { clearTimeout(t); r(); };
      });
      await Promise.race([settled, waitTick]);
      const g = page(), was = loading;
      loading = !!g?.loading;
      if (!done && (!g || was && !loading)) heard = Date.now(); // a load that ended had the page's answer
      else if (!done && g) ping(g);
      if (!done && g?.progress && g.progress.at > heard) heard = g.progress.at;
      if (done) return p;
      const compiles = (g?.progress?.compiles ?? 0) + (g?.progress?.wasm ?? 0), now = Date.now();
      // the page tells of a frame at most every 250 ms, so a call sent sooner after one has its first frame untold
      const softActive = Boolean(g?.software && ((g.progress?.at ?? 0) >= start - 250 || !!g.progress?.phase));
      const factor = compiles ? 4 : softActive ? 2.5 : 1, slowest = g?.progress?.slowestMs ?? 0;
      const b = Math.max(bound() * factor, Math.min(3 * slowest, 4 * bound()));
      if (tellClient && now - heard >= BUSY_MS && now - busyTold >= BUSY_MS && now - heard < b) {
        busyTold = now;
        tellClient(at += (Math.floor(at) + 1 - at) / 2, of, busyLine(now - heard, b, { compiles, software: !!g?.software, slowest }));
      }
      const silent = now - heard >= b, overLimit = now - start >= limit, cancelled = Boolean(req?.cancelled || ac.signal.aborted);
      if (!silent && !overLimit && !cancelled) continue;
      // Responsive page hitting LIMIT_MS or MCP cancellation: signal cooperative abort first and give grace to settle
      // before escalating to abandon(), so partial progress and page state are preserved.
      if (!silent) {
        if (!ac.signal.aborted) ac.abort(cancelled ? "cancelled" : "limit");
        // Background hook checks (externalController) cancel cooperatively without tearing down a healthy live page.
        // `eval` runs arbitrary page code without an AbortSignal listener, so overLimit escalates immediately.
        const graceMs = name === "eval" && !cancelled ? 0 : Math.min(GRACE_MS, Math.max(2_000, Math.round(limit * 0.25)));
        if (graceMs > 0) await Promise.race([settled, sleep(graceMs)]);
        if (done) return p;
        if (externalController) throw new CooperativeAbort(`\`${name}\` background check was cancelled`, "cancelled");
        const ran = name === "interact" && g?.stepping ? await stepped(g) : undefined;
        await g?.abandon();
        await Promise.race([settled, sleep(10_000)]);
        throw hung(name, cancelled ? "was cancelled and did not stop within the grace period" : `ran for ${Math.round((now - start) / 1000)} s without finishing`, g?.software, ran);
      }
      // an `eval` past the bound on Chrome is stopped and its page kept (#165: finite runs of 30 to 62 s lost the page and
      // its state in six scene loops), so a false stop on a starved host costs one eval and needs no busy-host sentence
      // a stop that cut a clock step (the code awaited a frame the harness stepped) closes the page, and says it was a
      // frame, or two evals of the same work read as a hang and as a kept page
      // read once: closing the page ends the pending ping as heard (a closed page's error is no timeout), and the reply
      // of a silent page then read "ran for 8 s without finishing"
      const quiet = Math.round((now - heard) / 1000);
      let midFrame = false;
      if (name === "eval" && g && await g.stop()) {
        await Promise.race([settled, sleep(1_000)]); // the code's own run fails at once; a script of the page's own lets it run on
        const after = await Promise.race([g.page.evaluate(AFTER_STOP).then(Boolean, () => null), sleep(1_000).then(() => null)]);
        await Promise.race([settled, sleep(1_000)]);
        const line = `\`eval\` ran ${quiet} s without yielding and was stopped; the page is kept. Split the work across calls, or await a 0 ms timer every few hundred iterations (the harness steps the clock once and the page answers).`;
        if (after && done) return p.then(r => withText(r as Result, `${line}\n${body(r as Result)}`) as T, () => { throw new Hung(line); });
        midFrame = after === false;
      }
      if (!ac.signal.aborted) ac.abort("silent");
      await g?.abandon();
      await Promise.race([settled, sleep(10_000)]); // the stuck call fails once its page is gone
      throw midFrame ? hung(name, `was stopped inside a game frame it stepped, silent for ${quiet} s (a frame cannot be stopped halfway)`, g?.software)
        : hung(name, `stopped: the page answered nothing for ${quiet} s (its main thread never came free${slowest ? `; its slowest frame before took ${(slowest / 1000).toFixed(1)} s` : ""}${compiles ? `; ${compiles === 1 ? "1 GPU shader or pipeline compile was" : `${compiles} GPU shader or pipeline compiles were`} in flight` : ""})`, g?.software);
    }
  } finally {
    wake();
    ac.signal.removeEventListener("abort", onAbort);
    if (req) { req.abort = prevAbort; req.progress = tellClient; }
  }
}

// Page errors the agent has been told of, per game. `open`, `observe`, `interact` and `eval` say which errors they
// raised; the other page tools did not, so a frame loop that threw every frame read "within budget" in `perf` and a
// shader that failed to compile read as objects "never visible" in `look` (AA-3D).
const told = new WeakMap<Game, number>();
const BETWEEN = new Set(["interact", "eval"]);
const OWN_ERRORS = new Set(["open", "observe", "interact", "eval", "check", "invariants", "test", "contract", "asset_search", "model_audit", "model_run", "model_look", "sheet", "publish"]);
/** three's warnings no reply has told yet, each kind once: `open` tells the ones printed before its first frame and
    `look` the ones since (a first render's "Texture marked for update but no image data found" reached no reply). */
const toldWarned = new WeakMap<Game, Set<string>>();
function warnedText(game: Game): string[] {
  const seen = toldWarned.get(game) ?? new Set<string>(), fresh = game.warned.filter(w => !seen.has(w)), lines = uniq(fresh, 5);
  for (const w of [...new Set(fresh)].slice(0, 5)) seen.add(w);
  toldWarned.set(game, seen);
  return lines.map(w => `three.js warned: ${w}`);
}
/** An error whose first line is empty: a `throw ""` or an empty console.error printed a blank line under its count. */
const NO_TEXT = "an error with no text (an empty throw, rejection or console.error; the page gave nothing more)";
/** Page errors, the same ones counted once each, or "" when there are none. */
export function errorsText(errors: string[]): string {
  if (!errors.length) return "";
  const firsts = errors.map(e => (e.split("\n")[0] || NO_TEXT).slice(0, 300)), kinds = new Set(firsts).size;
  const lines = uniq(firsts, 5);
  const failed = errors.filter(e => /Shader Error|VALIDATE_STATUS|program not valid|Error while parsing WGSL|pipeline creation failed|\/ (?:vertex|fragment|compute) error\]/i.test(e));
  const shader = failed.length ? `\nA shader failed to compile: what is drawn with it draws nothing (a look lists it never visible) until it compiles.${uniq(failed.map(shaderLog).filter(Boolean), 3).map(l => `\n${l}`).join("")}`
    + (failed.some(e => /\batomic[A-Z]\w*\s*\(/.test(e)) ? "\nIt uses atomics, which three's WebGL 2 backend (a WebGPURenderer page on a browser with no WebGPU) cannot compile: storage atomics and the compute or material that reads them run on WebGPU only." : "") : "";
  return `\nPage errors since the last call (${errors.length}):\n${lines.join("\n")}${kinds > 5 ? `\n… ${kinds - 5} more kinds` : ""}${shader}`;
}
// three's shader error below its first line: the material it names (WebGLRenderer only), the compiler's first error and
// the source line it points at; a WebGPURenderer on WebGL 2 names no material, so the line is how to find it
const shaderLog = (e: string) => {
  // WebGPU: three's compilation-info line names the pipeline (its material type), the stage and the WGSL line
  const wgsl = e.match(/^THREE\.WebGPURenderer \[(\S+) \/ (\w+) error\] at line [\d:]+: (.+)\n\s*(.*)/);
  if (wgsl) return `${wgsl[1]!.match(/_(\w+)_\d+$/)?.[1] ?? wgsl[1]} ${wgsl[2]}: ${wgsl[3]!.trim()}${wgsl[4]?.trim() ? ` at \`${wgsl[4].trim().slice(0, 160)}\`` : ""}`.slice(0, 300);
  const mat = e.match(/^Material Name: (.+)$/m)?.[1]?.trim(), type = e.match(/^Material Type: (.+)$/m)?.[1]?.trim();
  const err = e.match(/^(?:ERROR|error): .+$/m)?.[0]?.trim() ?? e.match(/^Program Info Log: (.+)$/m)?.[1]?.trim(), at = e.match(/^> \d+: (.+)$/m)?.[1]?.trim();
  if (!err && !mat) return "";
  return `${mat || type ? `${[mat, type].filter(Boolean).join(" ")}: ` : ""}${err ?? ""}${at ? ` at \`${at.slice(0, 160)}\`` : ""}`.slice(0, 300);
};

// A page that navigates under a call (its own location.reload(), or a dev server's live reload after an edit sent in the
// same turn) failed 8 of 9 evals in one tester session although each reply said to run the call again (telemetry
// 2026-10-20): the harness runs it again itself once, on the page it reloaded.
const NAVIGATED = "\nThe page navigated while this ran, so the harness reloaded it: paused at frame 0. Run the call again. Do not reload the page yourself: after an edit, the next call reloads it.";
const NAVIGATED_TWICE = "\nThe page navigated under this call twice, and the harness reloaded it each time: paused at frame 0. Something reloads the page: your own code (location.reload, location.href, a redirect), a dev server's live reload after an edit (edit first, then call, not both in one turn), or Vite optimizing a dependency the page imported late. Find it before running the call again.";
const RERAN = "The page navigated during the first try of this call, so the harness reloaded it and ran the call again.\n";
/** The dev server's own word for a reload it sent, from the lines it printed since `from` (the log's length then, and
    its last line, since the log keeps only its last 200), or "". Vite reloads the page when it
    optimizes a dependency first imported after it started (a lazy import, a package just added) that shares code with
    ones it optimized before, and says "optimized dependencies changed. reloading"; run-folder writes never reload it
    (Vite 8 reloads for an .html outside the module graph only), so #135's navigations were named wrongly. */
const since = (log: string[], from: { length: number; last?: string }) => from.last === undefined ? 0 : log.length > from.length && log[from.length - 1] === from.last ? from.length : log.lastIndexOf(from.last) + 1;
export function reloadCause(log: string[], from: { length: number; last?: string }): string {
  const lines = log.slice(since(log, from));
  const dep = lines.find(l => /optimized dependencies changed\. reloading/.test(l)), page = lines.find(l => /\bpage reload\b/.test(l));
  if (dep) return `\nVite reloaded it: it optimized a dependency the page imported after the dev server started (its log: "${dep.trim().slice(0, 200)}"). Name that package in optimizeDeps.include in vite.config, or restart the dev server once after adding a dependency, and these reloads stop.`;
  if (page) return `\nThe dev server reloaded it (its log: "${page.trim().slice(0, 200)}"): a file it serves changed while the call ran.`;
  return "";
}
const body = (r: Result) => r.content[0]?.type === "text" ? r.content[0].text : "";
/** Where `look`'s `file` goes: a .png under cwd, or why not. */
function lookFile(cwd: string, file: unknown): string | Error {
  const to = resolve(cwd, String(file)), rel = relative(cwd, to);
  if (!rel || rel.startsWith("..") || resolve(rel) === rel) return new Error(`file: ${file} is outside the project (${cwd}); give a path under it, e.g. paprika3d/shots/menu.png`);
  if (!/\.png$/i.test(to)) return new Error(`file: ${file} is not a .png; the picture is a PNG`);
  return to;
}
/** Copies the reply's picture to `to` and says so: loops hand pictures on as project files, and run folders get pruned. */
function keepPicture(r: Result, to: string, cwd: string) {
  const pic = body(r).match(/^Picture: (\S+\.png)/m)?.[1];
  if (!pic || !existsSync(pic)) return;
  mkdirSync(dirname(to), { recursive: true });
  copyFileSync(pic, to);
  r.content[0] = { type: "text", text: `${body(r)}\nSaved ${relative(cwd, to)} (a copy of the picture).` };
}
const withText = (r: Result, t: string): Result => ({ ...r, content: [{ type: "text", text: t }, ...r.content.slice(r.content[0]?.type === "text" ? 1 : 0)] });

/** A field of a tool's schema, as checkArgs reads it. */
type Field = { type?: string | string[]; description?: string; items?: { type?: unknown }; minItems?: number; maxItems?: number };
// names agents sent from other APIs: 100 scene-loop `eval` calls sent CDP's `expression` and ran `undefined`
/** Names agents guess for a field before its schema loads, taken as that field when the call does not also give it: one
    retry each (2026-11-22..12-06). Other near names are refused with a guess (ALIASES). */
const TAKEN: Record<string, Record<string, string>> = { interact: { actions: "steps", observe: "trace" } };
const ALIASES: Record<string, string> = { expression: "code", js: "code", script: "code", width: "size", height: "size", path: "file", q: "query", prompt: "query" };
/** Levenshtein distance, for the field a misspelt one meant. */
function edits(a: string, b: string): number {
  let row = [...Array(b.length + 1).keys()];
  for (let i = 1; i <= a.length; i++) {
    const next = [i];
    for (let j = 1; j <= b.length; j++) next[j] = Math.min(row[j]! + 1, next[j - 1]! + 1, row[j - 1]! + (a[i - 1] === b[j - 1] ? 0 : 1));
    row = next;
  }
  return row[b.length]!;
}
/** A value's JSON Schema type: array, object, null, string, number or boolean. */
const kind = (v: unknown) => Array.isArray(v) ? "array" : v === null ? "null" : typeof v;
const an = (t: string) => `${/^[aeiou]/.test(t) ? "an" : "a"} ${t}`;
const about = (p: Field) => p.description ? `: ${p.description}` : "";
/** In fixed words, with no object's name. */
const REPEATED_VISUAL = "`interact` `expectVisual` holds a name, or a key of one, twice, where JSON keeps only the last: keep one of each; nothing was played";
/** What telemetry keeps of an argument refusal: a fixed class, never checkArgs's reply, which echoes the names (and, for
    `cwd`, the path) the agent passed. Read from the reply's own fixed opening words. */
const REFUSALS: [RegExp, string][] = [[/^`\w+` has no `/, "unknown argument"], [/^`\w+` needs `/, "missing argument"], [/^`\w+` `\w+` takes /, "wrong argument type"],
  [/^`eval` takes either /, "conflicting arguments"], [/^`\w+` takes its arguments as an object/, "arguments not an object"], [/^`interact` `expectVisual` holds a name/, "repeated expectVisual key"]];
const refusal = (bad: string) => REFUSALS.find(([re]) => re.test(bad))?.[1] ?? "invalid arguments";
/** Marks the tools/call request running this one as refused for its arguments (telemetry's event), with one of
    telemetry's REFUSED classes: a handler's refusal of a value (a `perf` budget, a `more_tools` group) is "invalid value". */
const refusedAs = (why: string) => { const req = request.getStore(); if (req) req.refused = why; };
const refuseInput = (message: string): never => { refusedAs("invalid value"); throw new Error(message); };
const INPUT_REFUSAL = /^(?:unknown step|steps must be an array|trace: 1 to 6|expect must be|record: |clock step needs|state step needs|unknown mouse verb|unknown touch verb|mouse step .* needs|scroll step |save: a name of letters|network: one of |look: (?:cameras|a sheet|viewport|viewports|scroll|at) |look: a baseline name|look: .* is outside|look: no (?:baseline|camera) named)/;

/** Why a call's arguments cannot work, one line per field naming it and its own description, or null: checked against
    the tool's schema before the page queue, so the reply never waits behind another call (#152: 193 scene-loop calls
    left out `cwd` and failed on Node's `paths[0]`). A missing `cwd` becomes `openCwd`, the project of the game the call
    works on, and a JSON string where the schema wants an array or an object becomes what it parses to (clients send
    arrays as strings). Only a value that cannot work is refused: scalars are the handlers' to coerce, and a field with
    no plain type (anyOf) theirs to read. `pages`: the sizes the call's page can have when it runs, for a `look` zoom box
    outside all of them (such zooms waited 18-24 s behind `perf` in the scene loops). `raw`: the request's own text, where
    one was read (serve), for `interact`'s `expectVisual` alone: a name written twice there is refused, since JSON.parse
    keeps only the last and the weaker entry passed and replaced the saved check. No other tool's text is read, and no
    string inside it parsed. */
export function checkArgs(name: string, args: Record<string, any>, openCwd: string, pages: { width: number; height: number }[] = [], raw?: string): string | null {
  const tool = TOOLS.find(t => t.name === name);
  if (!tool) return null; // send_feedback checks its own two fields
  const { properties: props, required = [] } = tool.inputSchema as unknown as { properties: Record<string, Field>; required?: string[] };
  const fields = Object.keys(props), has = (k: string) => Object.hasOwn(props, k);
  if (kind(args) !== "object") return `\`${name}\` takes its arguments as an object: ${fields.join(", ")}`;
  const visual = name === "interact" && args.expectVisual != null;
  if (visual && raw !== undefined && repeatedVisualKey(raw)) return REPEATED_VISUAL;
  for (const [k, to] of Object.entries(TAKEN[name] ?? {})) if (args[k] != null && args[to] == null) { args[to] = args[k]; delete args[k]; }
  // a page tool works on its game's page, so a `cwd` naming that project is what was meant; another project's is not
  const here = (k: string) => k === "cwd" && (!openCwd || resolve(String(args.cwd)) === resolve(openCwd));
  const unknown = Object.keys(args).filter(k => args[k] != null && !has(k) && k !== "game" && !here(k));
  if (unknown.length) return unknown.map(k => {
    const to = TAKEN[name]?.[k] ?? ALIASES[k], alias = to && has(to) ? to : undefined;
    // within 3 edits and under half the name, so a short name gets no unrelated guess (`frames` is 3 from `game`)
    const near = alias ?? fields.map(f => ({ f, d: edits(k.toLowerCase(), f.toLowerCase()) })).filter(({ d }) => d <= 3 && 2 * d < k.length).sort((x, y) => x.d - y.d)[0]?.f;
    return `\`${name}\` has no \`${k}\`${k === "cwd" ? `: it works on the game opened from ${openCwd}; \`open\` ${resolve(String(args.cwd))} first to work there`
      : near ? `: did you mean \`${near}\`?` : `; its fields are ${fields.join(", ")}`}`;
  }).join("\n");
  if (name === "eval") {
    if (args.edit == null && args.code == null) return "`eval` needs `code`" + about(props.code!);
    if (args.edit != null && (args.code != null || args.save != null)) return "`eval` takes either `edit` or `code` (with optional `save`).";
  }
  const missing: string[] = [];
  for (const f of required) if (args[f] == null) {
    if (f === "cwd" && openCwd) args.cwd = openCwd;
    // a plain search writes nothing into a project: only a pick or an image crop needs one
    else if (f === "cwd" && name === "asset_search" && !args.pick && !args.image) continue;
    else missing.push(`\`${name}\` needs \`${f}\`${about(props[f]!)}`);
  }
  if (missing.length) return missing.join("\n");
  for (const [k, v] of Object.entries(args)) {
    const p = has(k) ? props[k]! : undefined, types = [p?.type ?? []].flat();
    if (v == null || !types.some(t => t === "array" || t === "object")) continue;
    let val = v;
    if (typeof v === "string") try {
      const j = JSON.parse(v);
      if (typeof j === "object" && types.includes(kind(j))) {
        // the map sent as a string: read as the value of an expectVisual key, before its parsed form stands in for it
        if (visual && k === "expectVisual" && repeatedVisualKey(`{"expectVisual":${v}}`)) return REPEATED_VISUAL;
        val = j;
      }
    } catch {}
    if (!types.includes(kind(val))) return `\`${name}\` \`${k}\` takes ${types.map(an).join(" or ")}, not ${an(kind(v))}${about(p!)}`;
    args[k] = val;
    if (!Array.isArray(val)) continue;
    const { minItems = 0, maxItems = Infinity } = p!, t = p!.items?.type;
    if (val.length < minItems || val.length > maxItems)
      return `\`${name}\` \`${k}\` takes ${minItems === maxItems ? minItems : val.length < minItems ? `at least ${minItems}` : `at most ${maxItems}`} items, not ${val.length}${about(p!)}`;
    const at = typeof t === "string" ? val.findIndex(x => kind(x) !== (t === "integer" ? "number" : t)) : -1;
    if (at >= 0) return `\`${name}\` \`${k}\` takes ${t}s, and its item ${at} is ${an(kind(val[at]))}${about(p!)}`;
  }
  const outside = name === "look" && Array.isArray(args.zoom) ? pages.map(v => zoomOutside(args.zoom, v)) : [];
  return outside.length && outside.every(Boolean) ? outside.at(-1)! : null;
}

const NOTES_RAN = new Set(["look", "interact", "eval", "test"]); // the tools that call noteTest
const MODEL_TOOLS = new Set(["model_run", "model_look"]);
type ModelQueue = { calls: Promise<unknown>; queued: { name: string }[] };
const modelQueues = new Map<string, ModelQueue>();
function modelQueueOf(cwd: string): ModelQueue {
  let q = modelQueues.get(cwd);
  if (!q) modelQueues.set(cwd, q = { calls: Promise.resolve(), queued: [] });
  return q;
}
/** Whether a tool works on a game's page (takes `game`); the others never read it, so a closed page is not reopened for them. */
const gameTool = (name: string) => "game" in ((TOOLS.find(t => t.name === name)?.inputSchema.properties ?? {}) as object);
function call(name: string, args: Record<string, any>, raw?: string): Promise<Result> {
  const tool = !HIDDEN.includes(name) && TOOL_FNS[name]; // a hidden tool is not called by name either
  if (!tool) throw { code: -32602, message: `unknown tool ${name}` };
  const req = request.getStore();
  const takesGame = gameTool(name);
  const named = takesGame && typeof args.game === "string" && args.game.trim() ? args.game.trim() : "main", slot = slotOf(named);
  req?.usage?.track(slot);
  // the page's size when the call runs, held here: as opened, or an `interact` resize's until the next reload (browser.ts reload())
  const own = { width: slot.opened.size?.[0] ?? VIEWPORT.width, height: slot.opened.size?.[1] ?? VIEWPORT.height }, resized = slot.game?.resized;
  const bad = checkArgs(name, args, slot.cwd, takesGame && slot.game ? [own, ...resized ? [resized] : []] : [], raw);
  if (bad) { refusedAs(refusal(bad)); return Promise.resolve(fail(bad)); } // before the queue, so it never waits behind another call
  // Lane (a): stateless / network / disk tools run outside any game slot queue and never touch a live game page.
  if (!takesGame && !MODEL_TOOLS.has(name)) {
    const start = Date.now();
    if (req) { req.startedAt = start; req.usage?.started(start); }
    if (name === REPORT_TOOL.name) return running.run(slot, () => tool(args)).catch(e => fail(String((e as Error)?.message ?? e)));
    return answer(name, () => tool(args), () => null, LONG.has(name), start);
  }
  // Lane (b): model_run and model_look serialize per resolved cwd (matching src/model.ts) outside any game slot queue.
  if (MODEL_TOOLS.has(name)) {
    const dir = resolve(args.cwd), mq = modelQueueOf(dir);
    const arrived = Date.now(), ahead = [...mq.queued], me = { name };
    mq.queued.push(me);
    const run = mq.calls.then(async () => {
      const start = Date.now();
      if (req) { req.startedAt = start; req.usage?.started(start); }
      const waited = start - arrived;
      let r = await answer(name, () => tool(args), () => null, false, start);
      const i = mq.queued.indexOf(me);
      if (i >= 0) mq.queued.splice(i, 1);
      if (waited > 5000) r = withText(r, `Waited ${Math.round(waited / 1000)} s for ${aheadOf(ahead)} before this one to finish.\n` + body(r));
      return r;
    });
    const tail = run.then(() => {}, () => {});
    mq.calls = tail;
    void tail.then(() => { if (mq.calls === tail && !mq.queued.length) modelQueues.delete(dir); });
    return run;
  }
  // Lane (c): page-bound tools serialize on per-game slot.calls.
  // `perf` with optimize runs a trial per switch and the final test, as `check` runs keypoints: the long tools' bound, and
  // no page-error list after it (a reverted switch's error is in its row)
  const optimizing = name === "perf" && !!args.optimize;
  const s = slot;
  if (name === "open") abortBg(s);
  const once = (start: number) => answer(name, async (signal) => {
    let note = "";
    const from = takesGame && s.game ? told.get(s.game) ?? s.game.errors.length : 0; // a game running in real time can throw between calls
    // a tool that takes no game never reads the page: reopening the main game (another project's, for publish) was an open for nothing
    if (name !== "open" && takesGame && gone()) { await reopen(); note = `${REOPENED}${newRun()}\n`; }
    else if (takesGame && s.game && (FRESH.has(name) || name === "reference" && args.compare)) { // reference reads the page only to compare (#149)
      const print = remotePage(s.opened) ? s.loadedPrint : fingerprint(s.cwd);
      if (print !== s.loadedPrint) { owed.delete(s.game); await s.game.reload(); s.loadedPrint = print; note = reloaded(s.game.loadMs); }
      else if (hookPaused.has(s.game) && name !== "feel") note = HOOK_PAUSED;
      else if (hookReset.has(s.game) && name !== "feel") note = savedChecks(s.cwd) ? HOOK_RESET : HOOK_RESET_BARE; // it reloads anyway
      else {
        const dev = await devReload(s.game);
        const prior = heardBefore.get(s.game);
        if (dev) {
          owed.delete(s.game);
          await s.game.reload();
          note = devReloaded(s.game.loadMs, dev.path, s.game.serverLog, prior ?? { length: 0 });
        } else if (prior?.navs !== undefined && prior.navs !== s.game.strayNavs) {
          note = devReloaded(undefined, null, s.game.serverLog, prior);
          if (note) owed.delete(s.game);
        }
      }
    }
    if (takesGame && s.game && !selfFresh(name, args) && owed.delete(s.game)) await s.game.reload();
    if (takesGame && s.game) { hookReset.delete(s.game); hookPaused.delete(s.game); }
    if (takesGame && s.game && name !== "open" && !existsSync(s.game.runDir)) { mkdirSync(s.game.runDir, { recursive: true }); note += `Run folder was deleted; made it again: ${s.game.runDir}\n`; } // #251
    const at = takesGame ? s.game?.errors.length ?? 0 : 0;
    // for the finish check: this call is playing the sources as they are now (a Stop while it runs in the background)
    if (takesGame && s.game && NOTES_RAN.has(name)) { s.playing = join(s.game.runDir, "playing.json"); try { writeFileSync(s.playing, JSON.stringify({ tool: name, at: new Date().toISOString(), pid: process.pid })); } catch {} }
    const keepAt = (name === "look" || name === "interact" && args.look) && args.file !== undefined ? lookFile(s.cwd, args.file) : undefined;
    if (keepAt instanceof Error) { refusedAs("invalid file argument"); return fail(keepAt.message); }
    const r = await tool(args);
    if (keepAt && !r.isError) keepPicture(r, keepAt, s.cwd);
    if (takesGame && s.game && !OWN_ERRORS.has(name) && !signal.aborted) { const g = s.game; await g.queue(() => gpuSettled(g.page)); }
    // what the page ran, for the finish check; a look or play that failed is not its last look (noteTest)
    if (takesGame && s.game && NOTES_RAN.has(name) && !r.isError && !signal.aborted) { const g = s.game; const cwd = s.cwd; await g.queue(() => pageRan(g)).then(files => writeFileSync(join(g.runDir, "ran.json"), JSON.stringify({ files, hashes: contentHashes(cwd, files) }))).catch(() => {}); }
    // after an error's first line and the lines it threw at: a reply that began "Reloaded (sources changed)" read as that (#166)
    if (note && r.content[0]?.type === "text") r.content[0] = { type: "text", text: r.isError ? r.content[0].text.replace(/^.*(\nat .*)*/, l => `${l}\n${note.trimEnd()}`) : note + r.content[0].text };
    if (takesGame && s.game && !OWN_ERRORS.has(name) && !optimizing && r.content[0]?.type === "text") {
      // a look's errors lead: under eight ordinary lines about an empty frame, a page that crashed at load read as fine
      const errs = errorsText(s.game.errors.slice(from)), t = r.content[0].text;
      const warns = name === "look" && !r.isError ? warnedText(s.game).map(l => `\n${l}`).join("") : "";
      r.content[0] = { type: "text", text: (name === "look" && errs && !r.isError ? `${errs.slice(1)}\n${t}` : t + errs) + warns };
    }
    // interact and eval tell the errors their own run raised; the ones logged since the last call (a WebGPU shader's,
    // a GPU round trip after its frame) are told here, or no reply but observe's ever named them
    else if (takesGame && s.game && BETWEEN.has(name) && r.content[0]?.type === "text") r.content[0] = { type: "text", text: r.content[0].text + errorsText(s.game.errors.slice(from, at)) };
    if (takesGame && s.game) told.set(s.game, s.game.errors.length);
    return r;
  }, () => s.game, LONG.has(name) || optimizing, start).finally(() => { if (takesGame) { if (s.playing) rmSync(s.playing, { force: true }); s.playing = null; } });
  const arrived = Date.now(), ahead = [...s.queued], me = { name };
  s.queued.push(me);
  const run = s.calls.then(() => running.run(s, async () => {
    s.used = Date.now();
    const waited = Date.now() - arrived;
    // one limit for the call: a rerun after a navigation with a limit of its own ran a call to 12 to 19 min (telemetry 2026-10-25)
    const start = Date.now();
    if (req) { req.startedAt = start; req.usage?.started(start); }
    let r = await once(start); // answer() turns every failure into a reply, so this never throws
    if (r.isError && body(r).includes(NAVIGATED)) { // an engine's notes can follow the message (answer())
      const again = await once(start);
      const cause = /\n(Vite reloaded it|The dev server reloaded it)[^\n]*/.exec(body(r))?.[0].slice(1) ?? ""; // the first try's cause, for a second try that ran
      r = again.isError && body(again).includes(NAVIGATED) ? withText(again, body(again).replace(NAVIGATED, NAVIGATED_TWICE)) : again.isError ? again : withText(again, RERAN + (cause && `${cause}\n`) + body(again));
    }
    unqueue(s, me);
    s.used = Date.now();
    // a failed reply is the error and what to do about it, with no ask for a report:
    // `send_feedback` stays listed for an agent that chooses to send one
    if (waited > 5000) r = withText(r, `Waited ${Math.round(waited / 1000)} s for ${aheadOf(ahead)} before this one to finish (a game's calls run one at a time).\n` + body(r));
    return r;
  }));
  s.calls = run;
  return run;
}

type Heard = { length: number; last?: string; navs?: number };
const heard = new WeakMap<Game, Heard>(); // where each game's server log stood when its last call began
const heardBefore = new WeakMap<Game, Heard>(); // and when the call before it began (devReloaded)

/** One call's reply from its run p, bound by guarded(): p's result, or its failure as a reply (a hung page, what the
    engine lacks, a navigation under the call, a closed Chrome, a protocol timeout), with the engine's notes after it.
    page() is the call's game; test/engines.test.ts drives an engine's game through here. */
export function answer(name: string, p: Promise<Result> | ((signal: AbortSignal) => Promise<Result>), page: () => Game | null, long?: boolean, start?: number): Promise<Result> {
  // Keep the log and navigation count together so the next call can explain an intervening reload.
  const g0 = page(), log = g0?.serverLog, from = (g0 && heard.get(g0)) ?? { length: 0 };
  if (g0) { heardBefore.set(g0, from); heard.set(g0, { length: g0.serverLog.length, last: g0.serverLog.at(-1), navs: g0.strayNavs }); }
  const navs = g0?.strayNavs;
  return guarded(p, name, page, long, start).catch(async e => {
    const game = page();
    if (e instanceof Hung) { request.getStore()?.usage?.fail("timeout"); return fail(e.message); }
    if (e instanceof CooperativeAbort) {
      if (e.reason === "limit") request.getStore()?.usage?.fail("timeout");
      return fail(e.message);
    }
    // what Firefox lacks (src/engines.ts), one line for every tool
    if (e instanceof EngineUnsupported) {
      request.getStore()?.usage?.fail("browser");
      return fail(`${e.what} needs chrome: reopen with browser: chrome`);
    }
    const message = String((e as Error)?.message ?? e);
    // the page navigated under the call (a location.reload() from `eval`, a link): put it back in the harness's
    // paused, seeded state, or every later call fails the same way (twice in a row in an AA-3D cell); at the game's own
    // URL, since a plain reload of an about:blank the code went to never boots (#29)
    // (a recording sees it only at its stop, since its steps sleep in the server: record.ts says so in REC_NAVIGATED)
    // (run() in input.ts follows a step that sent the page to another URL; the rest come here)
    if (game && (NAV_LOST.test(message) || message.includes(REC_NAVIGATED) || game === g0 && game.strayNavs !== navs)) {
      request.getStore()?.usage?.fail("navigated");
      const reloaded = await game.reload(undefined, game.url).then(() => true, () => false);
      // the dev server's log line is read after the reload, by which time its output has arrived
      if (reloaded) return fail(message + NAVIGATED + (log === game.serverLog ? reloadCause(game.serverLog, from) : ""));
    }
    // its Chrome closed while the call ran
    if (name !== "open" && gameTool(name) && gone() && await reopen().then(() => true, () => false)) {
      request.getStore()?.usage?.fail("browser");
      return fail(`${message}\nThe harness's Chrome closed while this ran, so the harness opened the game again: paused at frame 0. Run the call again.\n${newRun()}`);
    }
    // Puppeteer protocol timeout: check liveness with a brief grace probe before abandoning the page. A responsive
    // page (for example a slow software render that just finished) is kept alive instead of being reset to frame 0.
    const slow = /(\S+) timed out\. Increase the 'protocolTimeout'/.exec(message);
    if (!slow || !game) {
      const u = request.getStore()?.usage;
      if (/No Chrome at|Chrome launch failed/i.test(message)) u?.fail("browser");
      else if (/screenshot did not come in|never finished loading/i.test(message)) u?.fail("timeout");
      else if (/no window\.__game|has no window\.__game/i.test(message)) u?.fail("noGame");
      else if (INPUT_REFUSAL.test(message)) refusedAs("invalid value");
      return fail(message);
    }
    request.getStore()?.usage?.fail("timeout");
    const graceEnd = Date.now() + Math.min(GRACE_MS, 5_000);
    let responsive = false;
    for (;;) {
      if (await game.alive().catch(() => false)) { responsive = true; break; }
      if (Date.now() >= graceEnd) break;
      await sleep(500);
    }
    if (responsive) {
      return fail(`\`${name}\` stopped: ${slow[1]} hit Puppeteer's protocol timeout, but the page is still responsive and was kept alive (not reset to frame 0).${game.software ? " On this software renderer (no GPU) one frame or pass can take that long: ask for less per call (fewer frames, fewer variants, a smaller viewport)." : " Ask for less per call before trying again."}`);
    }
    await game.abandon();
    return fail(hung(name, `stopped: the page did not answer ${slow[1]} within Puppeteer's protocol timeout`, game.software).message);
  }).then(r => {
    // the engine's notes since the last call (its install line, no main-thread time), once each; none in Chrome
    const said = page() ? notes(page()!.page) : [];
    if (!said.length) return r;
    const [first, ...more] = r.content;
    return { ...r, content: first?.type === "text" ? [{ ...first, text: `${first.text}\n${said.join("\n")}` }, ...more] : [{ type: "text", text: said.join("\n") }, ...r.content] };
  });
}

// The `paprika-make` skill as an MCP prompt, so a client with no plugin or skills (Cursor, VS Code, Claude Desktop) starts
// a build the same way. Such a client may not read files beside this server, so `prompts/get` carries the skill's text and
// every file under `skills/` is an MCP resource (`paprika3d://skills/<path>`): the files the skill sends the agent to
// (sheets.md, critic.md, the method, the templates) are named by that URI wherever a plugin path stood, in the prompt and
// in each resource's own text. `paprika-loop` is left out as a prompt: its driver runs `claude -p`.
const SKILLS = resolve(import.meta.dirname, "../skills");
const MAKE = { name: "paprika-make", title: "Make a three.js page", description: "Builds a new three.js, React Three Fiber or WebGL page with the paprika3d tools: a short brief first, then the build start to finish.",
  arguments: [{ name: "request", description: "What to build, in the person's words.", required: true }] };

const SKILL_URI = "paprika3d://skills/";
const MIME: Record<string, string> = {
  md: "text/markdown", html: "text/html", ts: "text/typescript", tsx: "text/typescript",
  jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", webp: "image/webp",
};
const BINARY_SKILL_EXT = new Set(["jpg", "jpeg", "png", "webp"]);
const extOf = (f: string) => f.slice(f.lastIndexOf(".") + 1).toLowerCase();
const mime = (f: string) => MIME[extOf(f)] ?? "text/plain";
/** A skill file's text with plugin paths as resource URIs, which any client of this server can read; the line on where
 *  the plugin root is in an `npx skills add` install is about files on disk, so it goes. */
const skillText = (file: string) => readFileSync(file, "utf8").replace(/^Outside Claude Code \(an `npx skills add` install.*\n+/m, "").replaceAll("${CLAUDE_PLUGIN_ROOT}/skills/", SKILL_URI)
  .replaceAll("${CLAUDE_PLUGIN_ROOT}", dirname(SKILLS)); // what is left is a command to run or a file to copy on the server's machine
// names only: a Dirent's folder is `parentPath` from Node 20.12 and `path` before it
const skillFiles = () => (readdirSync(SKILLS, { recursive: true }) as string[]).filter(f => statSync(join(SKILLS, f)).isFile()).map(f => f.replaceAll("\\", "/")).sort();
function skillResource(uri: unknown) {
  let rel = "";
  try { if (typeof uri === "string" && uri.startsWith(SKILL_URI)) rel = decodeURIComponent(uri.slice(SKILL_URI.length)); } catch {} // a stray % names no file
  const file = resolve(SKILLS, rel);
  // only a file listed under skills/: no `..`, and no link that leads out of it
  if (!rel || !skillFiles().includes(rel) || relative(realpathSync(SKILLS), realpathSync(file)).startsWith("..")) throw { code: -32002, message: `no resource ${uri}: resources/list names each one`, data: { uri } };
  const mimeType = mime(rel);
  if (BINARY_SKILL_EXT.has(extOf(rel))) return { contents: [{ uri, mimeType, blob: readFileSync(file).toString("base64") }] };
  return { contents: [{ uri, mimeType, text: skillText(file) }] };
}

/** A tool call's line in the server's log (stderr): its name and the start of its arguments. An `interact` whose
    arguments hold an `expectVisual` key, however it is spelt, or are no object to read one from, is logged by name
    alone: the line is written before any check of them, and the map's keys are the page's object names, which stay out
    of the log as they do out of telemetry (a refused map's names were printed here, beside a reply that held none). */
export function callLine(name: unknown, args: unknown): string {
  const hidden = name === "interact" && (kind(args) !== "object" || Object.keys(args as object).some(k => /expectvisual/i.test(k)));
  return hidden ? `${name} (arguments not logged: expectVisual names the page's objects)` : `${name} ${JSON.stringify(args).slice(0, 300)}`;
}

let activePulseCalls = 0;

/** The result for one JSON-RPC request; throws `{ code, message }` to send a JSON-RPC error. `raw`: the request's line,
    which a tool call's arguments are checked against where its parsed form has lost something (checkArgs). */
async function handle(method: string, params: any, raw?: string): Promise<unknown> {
  switch (method) {
    case "initialize":
      client = [params?.clientInfo?.name, params?.clientInfo?.version].filter(Boolean).join("/") || client;
      void installed(client);
      usage ??= startUsage(client);
      return { protocolVersion: params?.protocolVersion ?? "2025-06-18", capabilities: { tools: COMPACT ? { listChanged: true } : {}, prompts: {}, resources: {} }, serverInfo: { name: "paprika3d", title: "paprika3d", version: process.env.PAPRIKA3D_VERSION ?? "0.0.0-src" }, instructions: INSTRUCTIONS };
    case "ping":
      return {};
    case "tools/list":
      void usage?.listed();
      return { tools: listed() };
    case "prompts/list":
      return { prompts: [MAKE] };
    case "prompts/get": {
      const request = params?.arguments?.request;
      if (params?.name !== MAKE.name) throw { code: -32602, message: `no prompt named ${params?.name}: the one prompt is ${MAKE.name}` };
      if (typeof request !== "string" || !request.trim()) throw { code: -32602, message: `${MAKE.name} takes request, what to build in the person's words` };
      const skill = skillText(join(SKILLS, "paprika-make/SKILL.md")).replace(/^---\n[\s\S]*?\n---\n+/, "");
      const matches = matchSkills(request).filter(m => m.skill !== MAKE.name && !m.skill.startsWith("paprika-loop"));
      const guidance = matches.length ? `Read the matching skills before writing code:\n${matches.map(m => `- ${SKILL_URI}${m.skill}/SKILL.md (${m.reason})`).join("\n")}\n\n` : "";
      return { description: MAKE.description, messages: [{ role: "user", content: { type: "text", text: `Follow these instructions for this request: ${request.trim()}\n\nEach paprika3d:// path below is an MCP resource of the paprika3d server: read it with resources/read (resources/list names them all, the files of a folder included), not from disk.\n\n${guidance}${skill}` } }] };
    }
    case "resources/list":
      return { resources: skillFiles().map(f => ({ uri: SKILL_URI + f, name: f, mimeType: mime(f) })) };
    case "resources/templates/list":
      return { resourceTemplates: [] };
    case "resources/read":
      return skillResource(params?.uri);
    case "tools/call": {
      const name = params?.name, args = params?.arguments ?? {}, arrived = Date.now(), req = request.getStore();
      if (req) req.tool = String(name);
      log(callLine(name, args));
      const more = COMPACT && name === MORE_TOOL.name; // counted as a call like any other, so usage shows what the short list costs
      // telemetry keeps a tool's name only when it is one of this server's: an unknown one is the agent's own text
      const known = more || typeof name === "string" && Object.hasOwn(TOOL_FNS, name) && !HIDDEN.includes(name), label = known ? name : "?";
      // the names telemetry may keep: this tool's own schema's, none for a tool it does not list. A named budget is a
      // string or an object of limits, so its schema has no enum: its names stand in for one
      const props = known ? { ...more && MORE_TOOL.inputSchema.properties, ...(LISTED.find(t => (t as { name: string }).name === name) as { inputSchema?: { properties?: object } } | undefined)?.inputSchema?.properties, ...name === "perf" && { budget: { enum: Object.keys(BUDGETS) } } } : {};
      if (usage?.active && req && toolBit(label)) {
        req.usage = new UsageCall(label, arrived, usage.diagnostics);
        req.usage.options(args);
      }
      const slotName = typeof args?.game === "string" ? args.game : "main";
      const pulseCwd = typeof args?.cwd === "string" && args.cwd.trim() ? resolve(args.cwd) : (slots.get(slotName)?.cwd || process.cwd());
      let pulseDetail: string | undefined;
      if (known) {
        activePulseCalls++;
        writePulse({ pid: process.pid, state: "running", tool: label, cwd: pulseCwd, client, startedAt: arrived, updatedAt: arrived });
        if (req) {
          const mcpProgress = req.progress;
          req.progress = (done: number, total: number, line: string) => {
            pulseDetail = line;
            writePulse({ pid: process.pid, state: "running", tool: label, detail: line, cwd: pulseCwd, client, startedAt: arrived, updatedAt: Date.now() });
            mcpProgress?.(done, total, line);
          };
        }
      }
      const elapsed = () => Math.max(0, Date.now() - (req?.startedAt ?? arrived));
      try {
        const r = more ? moreTools(args) : await call(name, args, raw).catch(e => { event(label, args, null, elapsed(), { properties: props } as any, undefined, known ? undefined : "unknown tool"); throw e; });
        event(label, args, r, elapsed(), { properties: props } as any, name === "open" ? req?.open : undefined, req?.refused);
        if (known) {
          activePulseCalls = Math.max(0, activePulseCalls - 1);
          if (activePulseCalls === 0) writePulse({ pid: process.pid, state: r?.isError ? "error" : "done", tool: label, detail: pulseDetail, cwd: pulseCwd, client, startedAt: arrived, updatedAt: Date.now() });
        }
        return r;
      } catch (e) {
        if (known) {
          activePulseCalls = Math.max(0, activePulseCalls - 1);
          if (activePulseCalls === 0) writePulse({ pid: process.pid, state: "error", tool: label, detail: pulseDetail, cwd: pulseCwd, client, startedAt: arrived, updatedAt: Date.now() });
        }
        throw e;
      }
    }
    default:
      throw { code: -32601, message: `method not found: ${method}` };
  }
}

/** Splits a byte stream into newline-delimited lines (MCP stdio framing). */
async function* lines(stream: AsyncIterable<Uint8Array>): AsyncGenerator<string> {
  const dec = new TextDecoder();
  let buf = "";
  for await (const chunk of stream) {
    buf += dec.decode(chunk, { stream: true });
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      yield buf.slice(0, nl);
      buf = buf.slice(nl + 1);
    }
  }
  if (buf) yield buf;
}

/** Serves MCP on stdin/stdout until stdin closes, then closes the game and its Chrome. */
export async function serve(): Promise<void> {
  const inFlight = new Map<unknown, { cancelled: boolean; abort?: () => void }>();
  const send = (msg: unknown) => { process.stdout.write(JSON.stringify(msg) + "\n"); };
  listChanged = () => send({ jsonrpc: "2.0", method: "notifications/tools/list_changed" });
  // once: a signal and stdin's end can both ask, and a request read after the first takes no new work
  let stopping: Promise<never> | undefined;
  const stop = () => stopping ??= (async () => {
    stopped = true; // first: an `open` that finishes from here on registers no server (open's halt)
    for (const v of slots.values()) abortBg(v);
    await closeGame().catch(() => {});
    for (const v of slots.values()) await closeNative(v);
    // every other slot's game too: a named game's entry kept this server's port and token after it was gone
    for (const v of slots.values()) { const g = v.game; if (!g) continue; v.game = null; await forget(v, g, v.cwd); await g.close().catch(() => {}); }
    await chrome?.then(c => c.close()).catch(() => {}); control?.close();
    // last, with nothing awaited between it and the exit: a run a call is still recording, a write begun while
    // another was waited for, and a contract whose state is still to be written (pendingWrite)
    clearPulse();
    await drainWrites();
    return process.exit(0); })();
  process.on("SIGTERM", stop);
  process.on("SIGINT", stop);
  void reapChromes(); // Chromes left by a paprika3d server that was killed before it could close them
  for await (const line of lines(process.stdin)) {
    if (stopping) break;
    if (!line.trim()) continue;
    let msg: any;
    try { msg = JSON.parse(line); }
    catch { send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } }); continue; }
    // A notification (notifications/initialized, cancelled) gets no reply; nor does a response, as the server sends no requests.
    if (msg?.method === "notifications/cancelled") { const r = inFlight.get(msg.params?.requestId); if (r) { r.cancelled = true; r.abort?.(); } }
    if (msg?.id === undefined || msg.id === null || typeof msg.method !== "string") continue;
    const token = msg.params?._meta?.progressToken;
    const ctx: McpRequest = { cancelled: false, progress: token === undefined ? undefined : (progress: number, total: number, message: string) => send({ jsonrpc: "2.0", method: "notifications/progress", params: { progressToken: token, progress, total, message } }) };
    inFlight.set(msg.id, ctx);
    request.run(ctx, () => handle(msg.method, msg.params, line)).finally(() => inFlight.delete(msg.id)).then(
      (result) => {
        // the dev notice: decided as an explicit open's successful reply goes out, before its run folder line, and marked
        // shown at once, so of two replies sent together only one holds it, and an open that failed never marks it
        const r = result as Partial<Result> | undefined, c = ctx.runAt && r && !r.isError ? r.content?.[0] : undefined;
        const t = c?.type === "text" && typeof c.text === "string" ? c.text : "", at = t ? t.lastIndexOf(ctx.runAt!) : -1;
        const notice = at >= 0 ? disclosure() : "";
        if (notice) r!.content![0] = { type: "text", text: t.slice(0, at) + notice + t.slice(at) };
        send({ jsonrpc: "2.0", id: msg.id, result });
        if (notice) noticeShown();
        counted(ctx, result as Result);
      },
      (err) => {
        if (!err?.code) log(`${msg.method}: ${err?.stack ?? err}`);
        send({ jsonrpc: "2.0", id: msg.id, error: err?.code ? err : { code: -32603, message: String(err?.message ?? err) } });
        counted(ctx);
      },
    );
  }
  await stop();
}
