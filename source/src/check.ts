// check(): run a game contract against the open game, one keypoint at a time, each on a freshly reloaded page.
// A reload costs about 0.1 s and gives every keypoint the same seed and a clean start, so a keypoint that kills the
// player or moves the level can never leak into the next one. Each keypoint: reload, setState when it has a state
// (confirmed in observe() before any frame runs), its actions, its frames, then its predicates over __game.observe(). A picture is saved only
// for a failing keypoint, and a passing one removes its earlier failure's. The result carries the source fingerprint, so a caller can tell when it went stale. With
// `tests` (the agent's saved checks, game-tests.json) the text is one ✓ or ✗ line per check, with the value seen and
// the value expected.
import { mkdirSync, rmSync } from "node:fs";
import { join } from "node:path";
import { hasPositiveGpuRenderer, type Game } from "./browser.ts";
import { drawnOn, holds, pageOf, pathValue, replayRefusal, show, verdicts, visualVerdict, type Contract, type Keypoint, type Predicate } from "./contract.ts";
import { gameUp, play, GAME_LATE, type Step } from "./input.ts";
import { measureVisual, withVisualEvidence, type Visual } from "./look.ts";
import { visualReplay } from "./engines.ts";
import { fingerprint } from "./fingerprint.ts";
import { BUDGETS, SOFTWARE_NOTE } from "./budgets.ts";

/** Why a keypoint failed, or `passed`. */
export type Outcome = "passed" | "launch_failed" | "state_not_realized" | "actions_incomplete" | "outcome_mismatch";

/** How an `outcome_mismatch` came about. `asserted`: the state was observed and the predicates at `failedExpect` were
    false on it. `unobserved`: stepping or observe() threw, observe() returned no object, or the page raised an error
    since the keypoint's reload (which may be why the state is what it is), so no predicate counts as evaluated; or the
    state held and a saved visual check had no evidence of the picture (`visual` is then `unavailable`). */
export type Mismatch = "asserted" | "unobserved";

/** One keypoint's outcome; `picture` is the saved page, only when it failed. `mismatch` (and, when `asserted`, the
    indices into the keypoint's `expect` that were false) is set on an `outcome_mismatch`. `visual`: a saved visual
    check's picture, apart from its state (`failedExpect` is the state's alone): `unavailable` when nothing could be
    counted or the page is not the one it was saved on, which never passes. `state`: beside such a picture, the verdict
    of the check's own predicates where they were read, so a state that held is known when the picture failed the whole
    check (optimize.ts lostChecks); left out for a check with no predicate, and when none counts as read. */
export interface KeypointResult { id: string; title: string; outcome: Outcome; detail: string; picture?: string; mismatch?: Mismatch; failedExpect?: number[]; visual?: "passed" | "failed" | "unavailable"; state?: "passed" | "failed" }

/** The page's viewport as a reload leaves it: an `interact` resize lasts only until then (browser.ts reload()). */
export const pageView = (game: Pick<Game, "page" | "resized">) => { const v = game.page.viewport(); return v && { ...v, ...game.resized?.back }; };
/** Whether a software renderer draws the page, for a saved visual check's `replay`: false only for a GPU its renderer
    string names, and null when the string names neither (empty, masked), which is no evidence of a GPU. */
export const drawsSoftware = (game: Pick<Game, "software" | "gpu">): boolean | null => game.software ? true : hasPositiveGpuRenderer(game.gpu) ? false : null;

/** `text` is the runner-style report: one `✗` line per failed keypoint and a summary line. */
export interface CheckResult { passed: number; failed: number; outcomes: KeypointResult[]; durationMs: number; fingerprint: string; text: string }

/** Where a check that gave way stopped: the keypoints run so far, their frames and time, for the turn that goes on. */
export interface Paused { print: string; outcomes: KeypointResult[]; stepped: { ms: number; frames: number }; wait: { on: boolean; setter?: boolean }; ms: number; /** stopped by an edit, not for a call */ edited?: boolean }

const DEFAULT_FRAMES = 60;
const NO_GAME = `no window.__game.setState and observe ${GAME_LATE}`;
/** A check saved with no leading { state } step never needed __game before its first frame: `interact`'s save played its
    wait or until steps first, and a game that awaited renderer.compileAsync came up on them. Its replay plays them too,
    and fails here only when __game is still missing after the actions and frames (Neon Pursuit). */
const NO_GAME_PLAYED = "no window.__game.observe after the check's actions and frames";
/** The page's own error says why there is no game; the fixed text sent agents hunting for a missing hook (#78). */
const pageThrew = (game: Game) => `the page threw before window.__game existed: ${game.errors.at(-1)!.split("\n")[0]}`;
const STATE_TRIES = 3; // once, then retry twice
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms));
const firstLine = (e: unknown) => (e as Error).message.split("\n")[0]!;
/** A launch failure's reason with what the page itself said under it (its first errors), so a page that throws as it
    loads (an import map after the modulepreload links that need it) does not read as a load that only timed out. */
const launchLine = (e: unknown) => {
  const [head = "", ...rest] = (e as Error).message.split("\n"), said = rest.map(l => l.trim()).filter(Boolean).slice(0, 2);
  return said.length ? `${head}; the page said: ${said.join(" | ").slice(0, 400)}` : head;
};

/** Whether every part of `want` is in `got`: object keys recursively, arrays item by item, numbers within 1e-6. */
function realized(want: unknown, got: unknown): boolean {
  if (typeof want === "number" && typeof got === "number") return Math.abs(want - got) < 1e-6;
  if (Array.isArray(want)) return Array.isArray(got) && got.length === want.length && want.every((w, i) => realized(w, got[i]));
  if (want && typeof want === "object") return !!got && typeof got === "object" && Object.entries(want).every(([k, w]) => realized(w, (got as any)[k]));
  return want === got;
}

/** null when the predicate holds, else `expected head.x == 3, got 4`. */
function failure(p: Predicate, state: unknown): string | null {
  const got = pathValue(state, p.path);
  return holds(p, got) ? null : `expected ${p.path} ${p.op === "exists" ? "to exist" : `${p.op} ${show(p.value)}`}, got ${show(got)}`;
}

/** Sets `state` with setState and reads observe() back, as a saved check's replay does: "" when observe() reports every
    key as set, else why not. `interact`'s save runs it too, so a check is never saved that only fails on replay.
    `since`: game.errors.length before the reload the state is set after, so only that load's errors explain a missing __game. */
export async function realize(game: Game, state: Record<string, unknown>, since = 0): Promise<string> {
  const { page } = game;
  let missing = "";
  for (let i = 0; i < STATE_TRIES; i++) {
    if (i) await sleep(50); // lets a game that applies setState asynchronously (React) catch up, without stepping a frame
    let got: Record<string, unknown> | "no game" | null;
    try {
      got = await page.evaluate(s => {
        const g = (window as any).__game;
        if (!g?.setState || !g?.observe) return "no game";
        g.setState(s);
        return g.observe();
      }, state as any) as Record<string, unknown> | "no game" | null;
    } catch (e) { return `setState or observe() threw: ${firstLine(e)}`; }
    if (got === "no game") return game.errors.length > since ? pageThrew(game) : NO_GAME;
    if (!got) return "observe() returned nothing after setState";
    missing = Object.keys(state).filter(key => !realized(state[key], got[key]))
      .map(key => `${key} set to ${show(state[key])}, observe() has ${show(got[key])}`).join("; ");
    if (!missing) break;
  }
  return missing;
}

/** Shared startup for a keypoint or `interact ... save` on a freshly reloaded page: waits for `window.__game`
    (skipping both wait and setter on a picture-only visual check, and skipping setState when `state` is empty),
    realizes `state` when non-empty, and returns `""` on success, a detail string for `state_not_realized`, or `null` if aborted. */
export async function prepareKeypoint(
  game: Game,
  state: Record<string, unknown>,
  { pictureOnly = false, wait = { on: true }, since = 0, signal }: { pictureOnly?: boolean; wait?: Paused["wait"]; since?: number; signal?: AbortSignal } = {},
): Promise<string | null> {
  if (signal?.aborted) return null;
  const { page } = game, threw = () => game.errors.length > since;
  // an empty state sets nothing, so its setter is neither waited for nor called: a game with observe() alone waited the
  // whole GAME_WAIT_S for a setState no step of the check runs. The observer is still waited for, so a game that comes
  // up after an async init has its listeners before the first step, as `interact`'s save plays it (server.ts)
  const setup = Object.keys(state).length > 0;
  if (!pictureOnly && wait.on && !(setup && wait.setter === false) && !await gameUp(game, setup ? ["setState", "observe"] : ["observe"], signal)) {
    if (signal?.aborted) return null;
    if (setup && await page.evaluate("!!window.__game?.observe").catch(() => false)) wait.setter = false;
    else wait.on = false;
  }
  if (signal?.aborted) return null;
  if (setup) {
    const unreal = await realize(game, state, since);
    if (signal?.aborted) return null;
    return unreal;
  }
  if (!pictureOnly && !wait.on && threw() && !await page.evaluate("!!window.__game?.observe").catch(() => false))
    return pageThrew(game);
  return "";
}

/** Runs one keypoint on the already reloaded page. */
// `wait`: what a keypoint of this check waited for in vain, so each costs the wait once, not per keypoint: `on` is false
// once observe() did not come (a page with no __game), `setter` once setState alone did not. They are apart because a
// game with no setter failed a keypoint with a state and then lost the wait for its late observer on every keypoint with none
// `since`: game.errors.length before this keypoint's reload. Only errors after it are this keypoint's: reload() keeps the
// list, and an earlier load's error stopped a game that comes up on the check's own wait step before it played
async function runKeypoint(game: Game, k: Keypoint, stepped: { ms: number; frames: number }, tests: boolean, wait: Paused["wait"], since: number, signal?: AbortSignal): Promise<Pick<KeypointResult, "outcome" | "detail" | "mismatch" | "failedExpect" | "visual" | "state"> | null> {
  if (signal?.aborted) return null;
  const { page } = game, threw = () => game.errors.length > since;
  const setup = Object.keys(k.state).length > 0;
  // a saved visual check (the agent's saved checks only); one of the picture alone, with no state to set or read, asks
  // nothing of window.__game: no wait for it, and none needed after the play
  const vis = tests ? k.expectVisual : undefined, pictureOnly = !!vis && !setup && !k.expect.length;
  const unreal = await prepareKeypoint(game, k.state, { pictureOnly, wait, since, signal });
  if (unreal === null) return null;
  if (unreal) return { outcome: "state_not_realized", detail: unreal };
  if (signal?.aborted) return null;

  try { await play(game, k.actions as Step[], { signal }); }
  catch (e) { return signal?.aborted ? null : { outcome: "actions_incomplete", detail: (e as Error).message }; }
  if (signal?.aborted) return null;
  const frames = k.frames ?? DEFAULT_FRAMES;
  // the frames, a GPU sync and the observe() after them in one round trip; a throw from observe comes back as { threw }.
  // Without the sync the frame line counts only the CPU side: an AA-3D black hole read 3 to 4 ms a frame against 50 to 130 ms real.
  // ten frames per evaluate, as play() steps: 60 drawn frames in one evaluate on a heavy WebGPU page under SwiftShader
  // ran past puppeteer's 180 s protocol timeout and failed every saved check (#48)
  const last = frames > 10 ? (frames - 1) % 10 + 1 : frames;
  const t = performance.now();
  let after: { state?: unknown; threw?: string; none?: boolean }, seen: Visual | undefined;
  const STEP = last ? `await __clock.step(${last}); await __harness.sync();` : "";
  try {
    for (let left = frames - last; left > 0; left -= 10) {
      if (signal?.aborted) return null;
      await page.evaluate("__clock.step(10)");
    }
    if (signal?.aborted) return null;
    if (vis) {
      // counted on the play's last frame before observe() runs: one that updates a matrix leaves the frame changed since its draw
      if (STEP) await page.evaluate(`(async () => { ${STEP} })()`);
      if (signal?.aborted) return null;
      seen = await measureVisual(game, Object.keys(vis));
      if (signal?.aborted) return null;
    }
    // a check of the picture alone reads no state: an observe() of the page's own that throws or returns nothing is not its business
    after = pictureOnly ? { none: true } : await page.evaluate(`(async () => { ${vis ? "" : STEP}
      if (!window.__game?.observe) return { none: true };
      try { return { state: __game.observe() }; } catch (e) { return { threw: String(e?.message ?? e) }; } })()`) as typeof after;
  } catch (e) { return signal?.aborted ? null : { outcome: "outcome_mismatch", mismatch: "unobserved", detail: `stepping or observe() failed: ${firstLine(e)}` }; }
  if (signal?.aborted) return null;
  if (frames) { stepped.ms += performance.now() - t; stepped.frames += frames; }
  // the picture's verdict beside the state's, never folded into it: no evidence of the picture is no pass, whatever the
  // state, and a picture that passed stays passed when the state could not be read
  const pic = vis && visualVerdict(vis, seen ?? { unavailable: "error" }, k.replay);
  const visual = pic ? { visual: pic.ok ? "passed" as const : pic.unavailable ? "unavailable" as const : "failed" as const } : {};
  // a page that threw on the check's own leading wait says why it has no game, as one that threw before it does
  if (after.none && !pictureOnly) return { outcome: "state_not_realized", detail: threw() ? pageThrew(game) : NO_GAME_PLAYED, ...visual };
  if (after.threw !== undefined) return { outcome: "outcome_mismatch", mismatch: "unobserved", detail: `observe() threw: ${after.threw.split("\n")[0]}`, ...visual };
  const state = after.none ? {} : after.state;
  // nothing to read a predicate on: every one would fail as a missing value, which is not the game's state asserted wrong
  if (!state || typeof state !== "object") return { outcome: "outcome_mismatch", mismatch: "unobserved", detail: `observe() returned ${show(state)}, not the state as an object`, ...visual };
  const wrong = tests ? verdicts(k.expect, state).filter(v => !v.ok).map(v => `${v.path} ${show(v.got)}, expected ${v.want}`) : k.expect.map(p => failure(p, state)).filter(Boolean);
  // the state's verdict beside the picture's: by the whole outcome alone, a state that held under a hidden object and one
  // that did not read the same
  const stated = pic && k.expect.length ? { state: wrong.length ? "failed" as const : "passed" as const } : {};
  if (!wrong.length && (!pic || pic.ok)) return { outcome: "passed", detail: "", ...visual, ...stated };
  const said = [...wrong.length ? [wrong.join("; ")] : k.expect.length ? ["state passed"] : [], ...pic ? [pic.ok ? "visual passed" : `visual: ${pic.detail}`] : []].join("; ");
  // the clock reports a frame callback's throw and steps on (clock.js frame()), so the state may be what it is because
  // the page failed: its first error since the reload is the reason given, and no predicate is named as false
  if (threw()) return { outcome: "outcome_mismatch", mismatch: "unobserved", detail: `the page raised an error before observe(): ${game.errors[since]!.split("\n")[0]}; then ${said}`, ...visual };
  if (!wrong.length && pic?.unavailable) return { outcome: "outcome_mismatch", mismatch: "unobserved", detail: said, ...visual, ...stated };
  // which predicates were false, by index: the text above merges a path's predicates into one line in `tests` mode
  const failedExpect = k.expect.flatMap((p, i) => holds(p, pathValue(state, p.path)) ? [] : [i]);
  return { outcome: "outcome_mismatch", mismatch: "asserted", failedExpect, detail: said, ...visual, ...stated };
}


/** "Frames: N stepped at X ms each (budget B ms)", naming `perf` with optimize when X is over B on a real GPU; "" when nothing stepped. */
function frameLine({ ms, frames }: { ms: number; frames: number }, budget: number, software: boolean): string {
  if (!frames) return "";
  const each = ms / frames;
  return `\nFrames: ${frames} stepped at ${each.toFixed(2)} ms each (budget ${budget} ms)${each <= budget ? "" : software ? `; ${SOFTWARE_NOTE}` : "; over budget (`perf` with optimize: true tries the runtime switches)"}`;
}

const BACKEND = { webgpu: "WebGPU", webgl2: "WebGL 2" };
/** What a failing saved check says when the page now draws on another backend than it was saved on: headless Linux with
    no GPU moved WebGPURenderer pages from WebGL 2 to WebGPU after 0.4.2, and `backend "webgpu", expected "webgl2"` read
    as the game's change (public #337). A check saved before the backend was recorded gets the note only there. */
function backendNote(k: Keypoint, game: Game): string {
  const now = drawnOn(game.info);
  if (!now) return "";
  if (k.drawn) return k.drawn === now ? "" : ` (saved while the page drew on ${BACKEND[k.drawn]}; it now draws on ${BACKEND[now]}, which the harness or the machine chose, not the game: if only the backend differs, save the check again)`;
  return now === "webgpu" && game.software && process.platform === "linux" ? " (the page draws on WebGPU here; paprika3d 0.4.2 and earlier drew a WebGPURenderer page on WebGL 2 on a Linux machine with no GPU, so a check saved then that reads the backend fails by the harness's change, not the game's: save it again)" : "";
}

/** One line when saved checks failed under a query they were not saved with: a check saved with no query runs on its
    path whatever the open URL's query, and one saved on index.html failed on ?stages=0, a debug query a later look had
    opened that never loads the system the check read, with nothing naming the URL. */
function queryLine(failing: Keypoint[], page: string): string[] {
  const at = [...new Set(failing.map(k => k.page).filter((p): p is string => !!p && p !== page && !p.includes("?") && page.startsWith(`${p}?`)))];
  if (!at.length) return [];
  const n = failing.filter(k => at.includes(k.page!)).length;
  return [`${n === 1 ? "1 failing check was" : `${n} failing checks were`} saved on ${at.join(", ")} and ran here on ${page}, the open page: if that query changes what the page loads, open ${at.join(", ")} and run test again.`];
}

/** Options for `check()`. */
export interface CheckOptions {
  cwd?: string;
  print?: string;
  tests?: boolean;
  yieldTo?: () => boolean;
  /** Optional cooperative abort signal (used by background hook checks and guarded() calls). */
  signal?: AbortSignal;
  /** When true (background hook checks), aborting returns an empty cancelled result instead of formatting partial keypoints. */
  cancelSilent?: boolean;
  resume?: Paused;
  /** false: an edit does not stop it */
  restart?: boolean;
  progress?: (done: number, total: number, line: string) => void;
  stop?: (meanMs: number) => string;
  /** External directory for failure screenshots (`kp-<id>.png`) so evidence never leaks into the candidate project folder. */
  runsDir?: string;
  /** Fail closed on incomplete, paused, skipped, or stopped runs: every keypoint must execute and pass. */
  strict?: boolean;
}

/** True only when the contract has keypoints, every keypoint executed (never paused/stopped/skipped), and every one passed. */
export function allKeypointsExecuted(
  contract: Pick<Contract, "keypoints">,
  result: Pick<CheckResult, "passed" | "failed" | "outcomes"> & { paused?: Paused; stopped?: string; cancelled?: boolean },
): boolean {
  const total = contract.keypoints.length;
  if (total === 0 || result.paused || result.stopped || result.cancelled) return false;
  if (result.outcomes.length !== total || result.failed !== 0 || result.passed !== total) return false;
  const expected = new Set(contract.keypoints.map(k => k.id));
  if (expected.size !== total) return false;
  const seen = new Set<string>();
  for (const o of result.outcomes) {
    if (o.outcome !== "passed" || !expected.has(o.id) || seen.has(o.id)) return false;
    seen.add(o.id);
  }
  return seen.size === total;
}

const safeFileId = (id: string) => id.replace(/[\\/\x00-\x1f\x7f]|\.\./g, "_");

/** Runs every keypoint of the contract on its own reloaded page, on the game's queue. `cwd` is the project fingerprinted;
    `print` is its fingerprint when the caller just took it; `tests`: the contract is the agent's saved checks. */
/** Runs the keypoints. With `yieldTo`, before each keypoint the check stops when yieldTo() says another call waits or
    when the sources changed since it began, and returns `paused`; `resume` (a paused check's, on the same sources) goes on from the keypoint it stopped at. */
/** `progress`: told after each keypoint, with its line; `stop`: before each keypoint, given the mean keypoint time so far, a
    reason to stop there (a cancelled call, its limit near), after which the result holds the keypoints that ran. */
export function check(game: Game, contract: Contract, { cwd = game.root, print = "", tests = false, yieldTo, signal, cancelSilent = false, resume, restart = true, progress, stop, runsDir, strict = false }: CheckOptions = {}): Promise<CheckResult & { paused?: Paused; stopped?: string; cancelled?: boolean }> {
  return game.queue(async () => {
    const start = Date.now();
    print ||= fingerprint(cwd); // the sources this result describes
    if (strict && !contract.keypoints.length) {
      return { passed: 0, failed: 1, outcomes: [], durationMs: Date.now() - start, fingerprint: print, text: "Strict check failed: contract has no keypoints." };
    }
    if (strict || resume?.print !== print) resume = undefined; // strict never trusts partial resume; an edit since the pause restarts from keypoint 0
    const outcomes: KeypointResult[] = [...resume?.outcomes ?? []];
    const cancelledResult = () => ({ passed: 0, failed: 0, outcomes, durationMs: (resume?.ms ?? 0) + Date.now() - start, fingerprint: print, text: "", cancelled: true as const });
    const abortReason = () => signal?.reason === "cancelled" ? "the call was cancelled" : "the call reached its time limit";
    if (signal?.aborted && cancelSilent) return cancelledResult();
    let launch = "";
    // the frames the keypoints step anyway: frame time with no extra measuring
    const stepped = resume?.stepped ?? { ms: 0, frames: 0 }, wait = resume?.wait ?? { on: true };
    let stopped = signal?.aborted ? abortReason() : "";
    const outDir = runsDir ?? game.runDir;
    const told = (o: KeypointResult) => progress?.(outcomes.length, contract.keypoints.length, o.outcome === "passed" ? `✓ ${o.id}` : `✗ ${o.id}: ${o.outcome}`);
    if (!stopped) for (const k of contract.keypoints.slice(outcomes.length)) {
      if (signal?.aborted) { if (cancelSilent) return cancelledResult(); stopped = abortReason(); break; }
      const base = { id: k.id, title: k.title };
      if (stop && (stopped = stop(outcomes.length ? (Date.now() - start) / outcomes.length : 0))) break;
      // an edit since it began (the next file of a multi-file change): the keypoints left would run on a page the result
      // does not describe, and the result is thrown away as stale, so it stops and the caller starts it over
      const edited = !!yieldTo && restart && !launch && fingerprint(cwd) !== print;
      if (!launch && (edited || yieldTo?.())) {
        if (strict) {
          stopped = edited ? "sources changed during strict check" : "yield requested during strict check";
          break;
        }
        const paused = { print, outcomes, stepped, wait, ms: (resume?.ms ?? 0) + Date.now() - start, edited };
        return { passed: 0, failed: 0, outcomes, durationMs: paused.ms, fingerprint: print, text: "", paused };
      }
      const since = game.errors.length; // before the reload, so the errors of this keypoint's own load count as its own
      // a saved visual check replays only on the page it was saved on, in an engine its count is proven in: refused in
      // words before its reload, never run on whatever page is open. A check of the state alone has none of this
      const vis = tests && !!k.expectVisual && k.replay;
      const refused = !vis ? "" : !visualReplay(game.engine) ? "saved visual checks replay in Chrome only" : replayRefusal(vis, pageView(game), drawsSoftware(game));
      if (refused) { outcomes.push({ ...base, outcome: "outcome_mismatch", mismatch: "unobserved", visual: "unavailable", detail: `visual: not replayed, ${refused}` }); told(outcomes.at(-1)!); continue; }
      let armed = !vis;
      let keypointLaunch = launch;
      const run = async () => {
        if (signal?.aborted) return null;
        armed = true;
        if (!keypointLaunch) {
          try { await game.reload(undefined, game.homeUrl); }
          catch (e) {
            if (signal?.aborted) return null;
            keypointLaunch = launchLine(e);
            // Only latch launch failure for all remaining keypoints when the browser/page is disconnected;
            // a single transient boot or reload timeout fails only this keypoint so later ones retry fresh.
            if (game.page.isClosed() || !game.page.browser().connected) launch = keypointLaunch;
          }
        }
        if (signal?.aborted) return null;
        return keypointLaunch ? null : runKeypoint(game, k, stepped, tests, wait, since, signal);
      };
      // the page keeps what a count stands on from this reload to the count (look.ts): armed before the reload, off after
      // the keypoint, also when it throws; on this queue already, so it runs here and nothing comes between
      // a visual check that stopped before its count (a state not set, an action that threw, a page that will not load,
      // a guard that could not be armed) still says so of its picture: left out, `perf` with optimize read it as no
      // visual check at all and tried its switches
      const blind = vis ? { visual: "unavailable" as const } : {};
      const ran = await (vis && !keypointLaunch ? withVisualEvidence(game, run).catch((e): Awaited<ReturnType<typeof run>> => {
        if (signal?.aborted) return null;
        if (armed) throw e;
        return { outcome: "outcome_mismatch", mismatch: "unobserved", detail: "visual: not replayed, the page could not be set to keep what a count stands on" };
      }) : run());
      if (signal?.aborted) { if (cancelSilent) return cancelledResult(); stopped = abortReason(); break; }
      if (!ran) { outcomes.push({ ...base, outcome: "launch_failed", detail: keypointLaunch || launch, ...blind }); told(outcomes.at(-1)!); continue; }
      const r = { ...blind, ...ran };
      const picture = join(outDir, `kp-${safeFileId(k.id)}.png`);
      // an earlier failure's picture beside a pass read as a passing check's picture
      if (r.outcome === "passed") { rmSync(picture, { force: true }); outcomes.push({ ...base, ...r }); told(outcomes.at(-1)!); continue; }
      if (signal?.aborted) { if (cancelSilent) return cancelledResult(); stopped = abortReason(); break; }
      if (runsDir) mkdirSync(outDir, { recursive: true });
      const saved = await game.page.screenshot({ path: picture }).then(() => true, () => false);
      outcomes.push({ ...base, ...r, detail: r.detail + backendNote(k, game), ...(saved ? { picture } : {}) });
      told(outcomes.at(-1)!);
    }
    const notRun = contract.keypoints.slice(outcomes.length);
    if (strict && notRun.length) {
      const reason = stopped || "check ended before every keypoint executed";
      for (const k of notRun) {
        outcomes.push({ id: k.id, title: k.title, outcome: "actions_incomplete", detail: `strict check did not execute keypoint (${reason})` });
        told(outcomes.at(-1)!);
      }
    }
    const passed = outcomes.filter(o => o.outcome === "passed").length, failed = outcomes.length - passed;
    const durationMs = (resume?.ms ?? 0) + Date.now() - start;
    // a failure shows its keypoint's setup, so the agent need not open the contract or the run folder to see it
    const setup = (k: Keypoint) => { const s = `state ${JSON.stringify(k.state)}; actions ${JSON.stringify(k.actions)}; frames ${k.frames ?? 60}`; return s.length > 700 ? `${s.slice(0, 700)}…` : s; };
    // a failure that is the page's, not the keypoint's (it would not load, or has no __game), reads the same for every
    // keypoint: one line for all of them, without setups, instead of the same reason and up to 700 characters per keypoint
    const pageWide = (o: KeypointResult) => o.outcome === "launch_failed" || o.detail === NO_GAME || o.detail === NO_GAME_PLAYED;
    const lines: string[] = [], grouped = new Set<string>();
    outcomes.forEach((o, i) => {
      if (o.outcome === "passed") return; // the ✗ lines and the "N of M passed" count say which passed
      const same = pageWide(o) ? outcomes.filter(x => x.outcome === o.outcome && x.detail === o.detail) : [o];
      if (same.length > 1) {
        const key = `${o.outcome}\0${o.detail}`;
        if (!grouped.has(key)) { grouped.add(key); lines.push(`✗ ${same.length} keypoints — ${o.outcome}: ${o.detail} (${same.map(x => x.title).join("; ")})`); }
        return;
      }
      lines.push(`✗ ${o.title} — ${o.outcome === "outcome_mismatch" ? "" : `${o.outcome}: `}${o.detail}\n    ${setup(contract.keypoints[i]!)}`);
    });
    const why = (o: KeypointResult) => `${o.outcome === "outcome_mismatch" ? "" : `${o.outcome}: `}${o.detail}`;
    const text = [
      ...tests ? outcomes.map(o => o.outcome === "passed" ? `✓ ${o.id}` : `✗ ${o.id}: ${why(o)}`) : lines,
      `${passed} of ${outcomes.length} ${tests ? "saved checks" : "keypoints"} passed in ${(durationMs / 1000).toFixed(1)} s`,
      ...tests ? queryLine(contract.keypoints.filter((_, i) => outcomes[i] && outcomes[i]!.outcome !== "passed"), pageOf(game.homeUrl ?? game.url)) : [],
      ...stopped ? [`Stopped: ${stopped}. Not run: ${notRun.map(k => k.id).join(", ")}.`] : [],
    ].join("\n") + frameLine(stepped, Number(contract.budget?.frameMs ?? BUDGETS.desktop.frameMs), game.software);
    return { passed, failed, outcomes, durationMs, fingerprint: print, text, ...stopped ? { stopped } : {} };
  });
}
