// optimize(): find which @paprika3d/three-runtime switches help this game, keep those, and write game-runtime.json.
// Switches are tried one at a time in the runtime's own fixed order, each on top of the ones already kept, on a page
// reloaded with window.__harnessConfig naming them, so the game needs nothing but its one runtime import.
// Gains (instancing, lod) must earn their place: a median frame-time gain above the noise floor, or 20% fewer draw
// calls with frame time no worse. Guards (resolution, defaults, dispose) protect against what a game may do later, so
// they stay unless they break a keypoint or make frames slower beyond the noise floor. A page whose first measure is
// pacing-bound (perf's WORK: the frame interval is the display's tick, not its work) is judged on its work per frame
// throughout, or every switch read 17.2 -> 17.2 ms on a WebGPU page that took 2 ms a frame (#132).
// Each switch is checked against the contract (a keypoint that passed without it and fails with it reverts it) and
// pictured at the same fake-clock frame without and with it: instancing, defaults and dispose must not change the
// picture (over 0.5% of pixels differ reverts them); resolution and lod may, so a kept one whose pictures differ is
// marked lookChanged with its before and after pictures. The pictures are screenshots of the
// game's own last frame, not look()'s redraw: look() draws through the unwrapped render, which skips the runtime's
// per-frame work (lod's geometry swap). A switch that breaks the page (it will not load, draw or run frames) is reverted
// with its error. The run is recorded in Paprika.
import { existsSync, lstatSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, isAbsolute, join, relative, sep } from "node:path";
import type { Game } from "./browser.ts";
import type { Contract } from "./contract.ts";
import { BUDGETS, SOFTWARE_NOTE, type Budget } from "./budgets.ts";
import { check, type CheckResult } from "./check.ts";
import { perf, pairedRatioInterval, decided, DECIDED_WIDTH, DECIDED_FLOOR, type PerfResult, type RatioInterval } from "./perf.ts";
import { listAssets, type AssetIssue } from "./assets.ts";
import { fingerprint } from "./fingerprint.ts";
import { noteRun, recordRun } from "./state.ts";
import { pictureDiff } from "./look.ts";

/** The runtime's switches in the order it runs them, and how each is judged. */
export const SWITCHES = { resolution: "guard", defaults: "guard", instancing: "gain", lod: "gain", dispose: "guard" } as const;
export type SwitchName = keyof typeof SWITCHES;

/** One switch's before/after row. `before` is the kept set without it; pictures are screenshots at the same frame.
    `median` is the frame time judged: perf's median, or its work per frame on a pacing-bound page. */
export interface SwitchResult {
  name: SwitchName;
  kind: "gain" | "guard";
  kept: boolean;
  reason?: "check failed" | "picture changed" | "no gain" | "slower" | "error";
  /** With reason "error": the first line of what the page threw with the switch on. */
  error?: string;
  before: { median: number; calls: number };
  after?: { median: number; calls: number };
  noiseMs?: number;
  /** Share of pixels that differ between the two pictures. */
  pictureDiff?: number;
  pictures?: { before: string; after: string };
  /** A kept switch that may change the picture and did. */
  lookChanged?: true;
  /** Titles of keypoints that passed without the switch and failed with it. */
  failing?: string[];
}

/** What optimize() kept, the row per switch, perf before and after, and the runner-style `text`. */
export interface OptimizeResult {
  kept: Record<string, unknown>;
  switches: SwitchResult[];
  before: PerfResult;
  after: PerfResult;
  check: CheckResult | null;
  assets: { assetMB: number; issues: AssetIssue[] };
  written: string[];
  picture: string;
  durationMs: number;
  iteration: number;
  text: string;
}

const FILE = "game-runtime.json";
const SAME_PICTURE = new Set<SwitchName>(["instancing", "defaults", "dispose"]);
const PICTURE_LIMIT = 0.005; // share of pixels that may differ before a switch "changed the picture"
const LOOK_FRAMES = 240; // past two instancing passes (every 120 frames) and the defaults' 60-frame shadow freeze
const FEWER_CALLS = 0.8;
const CLEAR_MULT = 2; // beyond 2× the noise floor, a clearly slower gain does not need paired confirmation
const PAIR_ROUNDS = 3; // maximum paired rounds per ambiguous switch decision
const STEP_MS = 0.1;

export interface SwitchDecision {
  kept: boolean;
  reason?: "no gain" | "slower";
  /** Paired `[baseMs, candMs]` observations used for the decision. */
  pairs: [number, number][];
  /** Paired ratio interval when 2+ paired rounds were collected. */
  interval?: RatioInterval;
}

/** Decides whether a candidate switch earns its keep (`gain`) or stays safe (`guard`) using paired baseline/candidate
    measurements. When the first pair sits near the noise floor — or would reject a guard or accept a frame-time gain —
    runs additional interleaved `(baseline, candidate)` pairs (up to `PAIR_ROUNDS`) and judges with `pairedRatioInterval()`
    so host-load drift cancels out instead of flipping decisions on single-load `noiseMs`. */
export async function judgeSwitch(opts: {
  kind: "gain" | "guard";
  baseMs: number;
  candMs: number;
  baseCalls: number;
  candCalls: number;
  noiseMs: number;
  software: boolean;
  measurePair: () => Promise<[number, number]>;
}): Promise<SwitchDecision> {
  const { kind, baseMs, candMs, baseCalls, candCalls, noiseMs, software, measurePair } = opts;
  const b0 = Math.max(0.01, baseMs), c0 = Math.max(0.01, candMs);
  const fewerCalls = candCalls <= baseCalls * FEWER_CALLS;
  const pairs: [number, number][] = [[b0, c0]];

  if (software) {
    // On a software renderer frame time is no GPU signal: fewer draw calls alone earns a gain, and guards stay.
    if (kind === "gain") return fewerCalls ? { kept: true, pairs } : { kept: false, reason: "no gain", pairs };
    return { kept: true, pairs };
  }

  const floor = Math.max(noiseMs, 0.05 * b0);
  // Pair 1 alone is unambiguous only for clearly safe keeps (guard or call-reducing gain that is no slower)
  // or a clearly slower non-call-reducing gain; anything near the noise floor, a guard that looks slower,
  // or a gain claiming a speedup runs paired confirmation rounds.
  if (kind === "guard" && c0 <= b0) return { kept: true, pairs };
  if (kind === "gain" && fewerCalls && c0 <= b0) return { kept: true, pairs };
  if (kind === "gain" && !fewerCalls && c0 > b0 + CLEAR_MULT * floor) return { kept: false, reason: "no gain", pairs };

  let r = pairedRatioInterval(pairs);
  while (pairs.length < PAIR_ROUNDS) {
    const [bi, ci] = await measurePair();
    pairs.push([Math.max(0.01, bi), Math.max(0.01, ci)]);
    r = pairedRatioInterval(pairs);
    if (decided(r, { width: DECIDED_WIDTH, floor: DECIDED_FLOOR })) break;
  }

  const mid = [...pairs.map(([b]) => b)].sort((a, b) => a - b)[pairs.length >> 1]!;
  const slower = r.lo > 1 && (r.ratio - 1) * mid > STEP_MS;
  const faster = r.hi < 1 && (1 - r.ratio) * mid > STEP_MS;

  if (kind === "guard") return slower ? { kept: false, reason: "slower", pairs, interval: r } : { kept: true, pairs, interval: r };
  if (faster || (fewerCalls && !slower)) return { kept: true, pairs, interval: r };
  return { kept: false, reason: "no gain", pairs, interval: r };
}

/** The titles of the checks a switch lost: those that passed without it and do not with it, and, each apart from the
    other, a saved visual check's picture and its state that passed without it and do not with it. A check whose state
    already failed still guards its picture, and one whose picture already failed still guards its state: by the whole
    outcome alone, a switch that hid its object, or broke its state under an object already hidden, was kept. */
export function lostChecks(was: Pick<CheckResult, "outcomes">, now: Pick<CheckResult, "outcomes">): string[] {
  const ids = (ok: (o: CheckResult["outcomes"][number]) => boolean) => new Set(was.outcomes.filter(ok).map(o => o.id));
  const passed = ids(o => o.outcome === "passed"), shown = ids(o => o.visual === "passed"), held = ids(o => o.state === "passed");
  return now.outcomes.filter(o => o.outcome !== "passed" && (passed.has(o.id) || o.state !== "passed" && held.has(o.id)) || o.visual !== "passed" && shown.has(o.id)).map(o => o.title);
}

/** Why a run that saved visual checks guard cannot start, given their check before it, or "": every one must have its
    picture's verdict, passed or failed. One with no evidence of the picture cannot tell a switch that hides its object
    from one that does not, and one that stopped before its count (a state not set, an action that threw) has none to
    compare either. Asked before any switch is tried, and before the runtime layer is put in a project (server.ts). */
export function blindChecks(contract: Pick<Contract, "keypoints">, r: Pick<CheckResult, "outcomes">): string {
  const judged = new Map(r.outcomes.map(o => [o.id, o.visual]));
  const blind = contract.keypoints.filter(k => k.expectVisual && !["passed", "failed"].includes(judged.get(k.id)!)).length;
  return blind ? `${blind === 1 ? "1 saved visual check has" : `${blind} saved visual checks have`} no evidence of the picture on this page (\`test\` says why), so no switch was tried and nothing was changed` : "";
}

/** Where a write to `f` lands, through a link when it or a folder on its way is one; null when that is outside the
    project (`root`, its real path) or the link leads to nothing. */
function landing(root: string, f: string): string | null {
  try {
    const real = lstatSync(f, { throwIfNoEntry: false }) ? realpathSync(f) : join(realpathSync(dirname(f)), basename(f));
    const rel = relative(root, real);
    return rel.split(sep)[0] === ".." || isAbsolute(rel) ? null : real;
  } catch { return null; }
}

/** Writes game-runtime.json in `cwd`, and in public/ when it exists (vite copies only public/), each by where its bytes
    land and once: `prior` gets what every one of them held (null: no file) before any is written, for `putBack`. Read
    one at a time between the writes, public/'s file as a link to the root's was read with the new bytes in it, and a
    failed run put those back over the old ones. A place that lands outside the project (`left`) is neither written nor
    put back. */
export function writeSwitches(cwd: string, switches: Record<string, unknown>, prior: Map<string, Buffer | null>): { written: string[]; left: string[] } {
  const root = realpathSync(cwd), written: string[] = [], left: string[] = [];
  for (const f of [join(cwd, FILE), ...(existsSync(join(cwd, "public")) ? [join(cwd, "public", FILE)] : [])]) {
    const real = landing(root, f);
    if (!real) left.push(f);
    else if (!prior.has(real)) { prior.set(real, existsSync(real) ? readFileSync(real) : null); written.push(f); }
  }
  for (const real of prior.keys()) writeFileSync(real, JSON.stringify({ switches }, null, 2) + "\n");
  return { written, left };
}
/** Puts back what `writeSwitches` replaced: each file's bytes as they were, and no file where there was none. */
export function putBack(prior: Map<string, Buffer | null>): void {
  for (const [f, bytes] of prior) try { if (bytes) writeFileSync(f, bytes); else rmSync(f, { force: true }); } catch {}
}


/** Tries each switch (default: all five) on the open game, keeps what helps, counts the assets under `cwd`, writes game-runtime.json there (and in
    public/ when it exists, since vite copies only public/), leaves the game reloaded with the kept switches, and records
    the run. Switches not tried keep their entry in an existing game-runtime.json. `tests`: the contract is the agent's
    saved checks, run as `test` runs them, a saved visual check's picture included; when one has no evidence of the
    picture before any switch, none is tried. A run that throws leaves the page on the switches it began with and
    game-runtime.json as it was. */
export function optimize(game: Game, opts: { contract?: Contract | null; tests?: boolean; budget?: Budget; switches?: SwitchName[]; cwd?: string;
  /** perf()'s sample and warm-up lengths, for tests that judge no timing (default 2 s and 1,000 ms) */ sample?: { seconds: number; warmMs: number } } = {}): Promise<OptimizeResult> {
  const { contract = null, budget = BUDGETS.desktop, cwd = game.root } = opts;
  const names = (Object.keys(SWITCHES) as SwitchName[]).filter(n => !opts.switches || opts.switches.includes(n));
  return game.queue(async () => {
    const start = Date.now(), began = game.config.runtime, prior = new Map<string, Buffer | null>(); // what a failed run puts back
    let kept: Record<string, unknown> = {};
    try {
      const prev = JSON.parse(readFileSync(join(cwd, FILE), "utf8")).switches ?? {};
      for (const n of Object.keys(SWITCHES) as SwitchName[]) if (prev[n] && !names.includes(n)) kept[n] = prev[n];
    } catch {} // no file yet, or not JSON: start from nothing

    const at = (switches: Record<string, unknown>) => game.reload({ runtime: { switches } });
    // check() and perf() reload first, so their switches need only be set: a reload here as well was one wasted per call
    const set = (switches: Record<string, unknown>) => game.configure({ runtime: { switches } });
    const key = (s: Record<string, unknown>) => JSON.stringify(s);
    const checks = new Map<string, CheckResult>(), looks = new Map<string, string>();
    let shots = 0;
    const checkAt = async (s: Record<string, unknown>) => {
      if (!checks.has(key(s))) { await set(s); checks.set(key(s), await check(game, contract!, { cwd, tests: opts.tests })); }
      return checks.get(key(s))!;
    };
    const lookAt = async (s: Record<string, unknown>) => {
      if (!looks.has(key(s))) {
        await at(s);
        await game.page.evaluate(`__clock.step(${LOOK_FRAMES})`);
        const path = join(game.runDir, `optimize-${++shots}.png`);
        await game.page.screenshot({ path }); // the frame just drawn through the runtime's wrapped render
        looks.set(key(s), path);
      }
      return looks.get(key(s))!;
    };
    const perfAt = async (s: Record<string, unknown>) => { await set(s); return perf(game, budget, { ...opts.sample, work: true }); };

    try {
      // a saved visual check with no evidence of the picture cannot tell a switch that hides its object from one that
      // does not: no switch is tried and nothing is written. Every one must have its picture's verdict, passed or
      // failed: one that stopped before its count (a state not set, an action that threw) has none to compare either
      const blind = contract ? blindChecks(contract, await checkAt(kept)) : "";
      if (blind) throw new Error(blind);
      const first = await perfAt(kept);
      let base = first;
      // the frame time a switch is judged on: the work per frame when the first measure's interval was pacing (#132)
      const paced = !!first.work?.paced, cost = (p: PerfResult) => paced ? p.work?.ms ?? p.median : p.median;
      const ms = (p: PerfResult) => ({ median: cost(p), calls: p.calls });
      const rows: SwitchResult[] = [];
      // shortcut: a game at under a fifth of its frame budget gains nothing worth 90 s of trials, so the guards are skipped
      // too; upgrade when a guard (dispose) proves to matter on its own
      // on a software renderer frame time says nothing of a GPU, so only a non-frame key over budget is worth trials
      const soft = game.software && first.overBudget.every(k => k === "frameMs");
      const idle = !opts.switches && (soft || (cost(first) < budget.frameMs / 5 && !first.overBudget.length));
      for (const name of idle ? [] : names) {
        const kind = SWITCHES[name];
        const cand = { ...kept, [name]: name === "resolution" ? { frameMs: budget.frameMs } : true };
        const row: SwitchResult = { name, kind, kept: false, before: ms(base) };
        rows.push(row);
        try {
          if (contract) {
            const failing = lostChecks(checks.get(key(kept))!, await checkAt(cand));
            if (failing.length) { Object.assign(row, { reason: "check failed", failing }); continue; }
          }
          const pictures = { before: await lookAt(kept), after: await lookAt(cand) };
          row.pictures = pictures;
          row.pictureDiff = +pictureDiff(pictures.before, pictures.after).toPrecision(3);
          if (SAME_PICTURE.has(name) && row.pictureDiff > PICTURE_LIMIT) { row.reason = "picture changed"; continue; }
          const p = await perfAt(cand);
          const noise = Math.max(base.noiseMs, p.noiseMs);
          let lastBase = base, lastCand = p;
          const decision = await judgeSwitch({
            kind,
            baseMs: cost(base),
            candMs: cost(p),
            baseCalls: base.calls,
            candCalls: p.calls,
            noiseMs: noise,
            software: !!game.software,
            measurePair: async () => {
              lastBase = await perfAt(kept);
              lastCand = await perfAt(cand);
              return [cost(lastBase), cost(lastCand)];
            },
          });
          const medOf = (xs: number[]) => [...xs].sort((a, b) => a - b)[xs.length >> 1]!;
          if (decision.pairs.length > 1) row.before = { median: medOf(decision.pairs.map(([b]) => b)), calls: lastBase.calls };
          Object.assign(row, { after: { median: decision.pairs.length > 1 ? medOf(decision.pairs.map(([, c]) => c)) : cost(p), calls: lastCand.calls }, noiseMs: noise });
          if (!decision.kept) { row.reason = decision.reason; continue; }
          row.kept = true;
          if (!SAME_PICTURE.has(name) && row.pictureDiff) row.lookChanged = true; // nothing to review when the pictures match
          kept = cand;
          base = lastCand;
        } catch (e) { // the page would not load, draw or run frames with this switch on
          Object.assign(row, { reason: "error", error: String((e as Error)?.message ?? e).split("\n")[0] });
        }
      }

      const ordered = Object.fromEntries((Object.keys(SWITCHES) as SwitchName[]).filter(n => n in kept).map(n => [n, kept[n]]));
      const { written, left } = writeSwitches(cwd, ordered, prior);
      const picture = await lookAt(kept);
      const final = contract ? checks.get(key(kept))! : null;
      await at(kept); // leave the game running what was kept

      // every file under the project folder, loaded or not: files to resize, not the download `perf` counts (pageAssets)
      const assets = listAssets(cwd, budget);
      const big = assets.issues.slice(0, 10).map(a => `${a.path} (${a.dim} px, ${a.MB} MB)`);
      const text = [
        ...rows.map(r => `${r.kept ? "✓" : "✗"} ${r.name} (${r.kind})${r.reason ? `: ${r.reason}${r.failing ? ` — ${r.failing.join("; ")}` : ""}${r.error ? ` — ${r.error}` : ""}` : ""}` +
          (r.after ? ` — ${r.before.median} → ${r.after.median} ms, ${r.before.calls} → ${r.after.calls} calls` : "") +
          (r.lookChanged ? `; changed the picture: compare ${r.pictures!.before} and ${r.pictures!.after}` : "")),
        ...(paced ? [`The ${first.median} ms between frames was pacing, not work (a frame that presents nothing new waits for the 60 Hz tick here), so every time here is the work per frame: paused frames timed to the end of their GPU work.`] : []),
        ...(idle ? [soft ? `${first.median} ms median frame on a ${SOFTWARE_NOTE}; nothing to optimize, no switch tried.`
          : `${cost(first)} ms ${paced ? "of work a" : "median"} frame of a ${budget.frameMs} ms budget and nothing over budget: nothing to optimize, no switch tried.`] : []),
        `Kept ${Object.keys(ordered).join(", ") || "nothing"}: ${cost(first)} → ${cost(base)} ms ${paced ? "work" : "median"}, ${first.calls} → ${base.calls} calls; wrote ${written.join(", ") || "no file"}${left.length ? `; left ${left.join(", ")} as it is: it links out of the project` : ""}`,
        // computed for the report but never shown before: no switch shrinks a texture, so this is the agent's to fix
        ...(big.length ? [`Textures over ${budget.textureMax} px, to resize or compress: ${big.join(", ")}${assets.issues.length > 10 ? ` and ${assets.issues.length - 10} more` : ""}`] : []),
      ].join("\n");
      const durationMs = Date.now() - start, print = fingerprint(cwd), passed = final?.passed ?? 0, failed = final?.failed ?? 0;
      const state = await noteRun(cwd, print, { ts: new Date().toISOString(), kind: "optimize", passed, failed, durationMs });
      recordRun({
        cwd, kind: "optimize", picture, contractHash: state.contractHash, passed, failed, outcomes: final?.outcomes ?? [],
        perf: { before: first, after: base }, switches: rows, durationMs, iteration: state.iterations,
        elapsedMs: state.issued ? Date.now() - Date.parse(state.issued) : 0, // since the contract was issued: time spent on this game
        fingerprint: print,
      });
      return { kept: ordered, switches: rows, before: first, after: base, check: final, assets,
        written, picture, durationMs, iteration: state.iterations, text };
    } catch (e) {
      // game-runtime.json as it was, and the page on the switches it began with: never a candidate's, nor ones kept by a
      // run that did not finish, which the file would not hold
      putBack(prior);
      await game.reload({ runtime: began }).catch(() => {});
      throw e;
    }
  });
}
