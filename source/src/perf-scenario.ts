import { holds, pageOf, pathValue, type Predicate } from "./contract.ts";
import { prepareKeypoint } from "./check.ts";
import { timedInputs, type Step } from "./input.ts";
import { trustedCheck, validatePlay, type Play } from "./replay-case.ts";
import type { Game } from "./browser.ts";
import { setTimeout as sleep } from "node:timers/promises";
import { newId, records, buildId } from "./cases.ts";
import { openGame } from "./browser.ts";
import { BUDGETS } from "./budgets.ts";
import { perf, pairedRatioInterval, overlayOf } from "./perf.ts";
import { withBase } from "./diagnose.ts";

export type Scenario = { play: Play; phase: Predicate; menu: boolean; duration: number };
export function scenario(cwd: string, id: string): Scenario {
  // First assertion names a phase invariant. Remaining assertions verify completion.
  const play = trustedCheck(cwd, id),
    { k } = play;
  validatePlay(cwd, play);
  if (
    !k.expect.length ||
    k.expectVisual ||
    !k.actions.some((x) => !("wait" in x)) ||
    k.actions.some((x) => !("key" in x || "wait" in x || x.mouse === "click" || x.touch === "tap") || "down" in x)
  )
    throw Error("expected timed gameplay inputs and a phase assertion");
  const frames = k.actions.reduce((n, a) => n + Number(a.wait ?? a.frames ?? 1), 0);
  if (frames < 30 || frames > 600) throw Error("scenario requires 30–600 input frames");
  return { play, phase: k.expect[0], menu: id.startsWith("menu-"), duration: (frames * 1000) / 60 };
}

export async function setupScenario(g: Game, s: Scenario, signal?: AbortSignal) {
  if (!g.homeUrl.startsWith("http://127.0.0.1:") && !g.homeUrl.startsWith("http://localhost:")) throw Error("local static game required");
  if (pageOf(g.homeUrl) !== s.play.page || (await prepareKeypoint(g, s.play.k.state, { signal })) !== "") throw Error("scenario setup failed");
}
export async function during(g: Game, s: Scenario, signal?: AbortSignal) {
  const start = Date.now(),
    cancel = new AbortController();
  const stop = signal ? AbortSignal.any([cancel.signal, signal]) : cancel.signal;
  let probes = 0,
    done = false;
  const probe = async (end = false) => {
    if (!s.menu && (await overlayOf(g.page, Date.now(), 0, stop))) throw Error("gameplay covered by overlay");
    const state = await g.page.evaluate("window.__game.observe()");
    for (const p of end ? s.play.k.expect : [s.phase])
      if (!holds(p, pathValue(state, p.path))) throw Error("scenario left its expected phase or missed its outcome");
    probes++;
  };
  await probe();
  await g.page.evaluate("__perf.t = [], __perf.c = [], __perf.g = [], __perf.long = 0");
  const inputs = timedInputs(g, s.play.k.actions as Step[], Date.now() + s.duration + 500, stop).finally(async () => {
    done = true;
    // Stop the frame counter before the last probe. Idle frames after keyup can dominate the second half.
    await g.page.evaluate("__perf.on = false");
  });
  const monitor = (async () => {
    while (!done && !stop.aborted) {
      await sleep(60, undefined, { signal: stop });
      if (!done) await probe();
      if (g.progress) g.progress.at = Date.now();
    }
  })();
  try {
    const [times] = await Promise.all([inputs, monitor]);
    await probe(true);
    const elapsed = Date.now() - start;
    if (stop.aborted || elapsed < s.duration * 0.9 || elapsed > s.duration + 500 || probes < 4) throw Error("invalid gameplay coverage");
    return { times, elapsed, probes };
  } finally {
    cancel.abort();
    await Promise.allSettled([inputs, monitor]);
    for (const key of g.held) await g.page.keyboard.up(key as import("puppeteer-core").KeyInput).catch(() => {});
    g.held.clear();
  }
}

type Reading = {
  gpu: string;
  median: number;
  p95: number;
  noise: number;
  hitches: number;
  heap: number | null;
  samples: number;
  elapsed: number;
  times: number[];
};
export function summarize(pairs: [Reading, Reading][], budget: number) {
  const complete =
    pairs.length >= 3 &&
    pairs.every(
      ([a, b]) =>
        [a, b].every((x) => x.gpu === pairs[0][0].gpu && x.samples >= 4 && x.median > 0 && x.noise < Math.max(1, x.median * 0.2)) &&
        Math.abs(a.elapsed - b.elapsed) < 150 &&
        a.times.length === b.times.length &&
        a.times.every((t, i) => Math.abs(t - b.times[i]) < 80),
    );
  if (!complete) return { status: "inconclusive", pairs };
  const interval = pairedRatioInterval(pairs.map(([a, b]) => [a.median, b.median]));
  const over = pairs.every(([, b]) => b.median > budget);
  const slower = interval.lo > 1 && pairs.every(([a, b]) => b.median - a.median > Math.max(a.noise, b.noise));
  return { status: over ? "over budget" : slower ? "regression" : "measured", interval, pairs };
}
export async function leased<T>(cwd: string, run: () => Promise<T>) {
  const db = records<{ pid: number; id: string }>(cwd, "leases"),
    id = newId();
  await db.change((rows) => {
    for (const row of rows) {
      try {
        process.kill(row.value.pid, 0);
      } catch (e) {
        if ((e as NodeJS.ErrnoException).code === "ESRCH") continue;
      }
      throw Error("another measurement is active");
    }
    rows.splice(0, rows.length, { id, value: { pid: process.pid, id }, expires: Date.now() + 1800000 });
  });
  try {
    return await run();
  } finally {
    await db.forget(id);
  }
}
export async function batch(cwd: string, id: string, ref: string, pairs = 3, budget = 16.7) {
  if (!Number.isInteger(pairs) || pairs < 3 || pairs > 10 || !(budget > 0 && budget <= 1000))
    throw Error("expected 3–10 pairs and a positive frame budget");
  const s = scenario(cwd, id),
    original = buildId(cwd);
  const measure = async (dir: string): Promise<Reading> => {
    const { url } = validatePlay(dir, s.play),
      { device, ...viewport } = s.play.viewport;
    const game = await openGame({ cwd: dir, url, device, viewport, engine: "chromium" });
    try {
      const r = await perf(game, BUDGETS.desktop, { scenario: s });
      if (!r.gameplay || game.software || game.errors.length) throw Error("unsupported or invalid measurement");
      return {
        gpu: game.gpu + "/" + r.pixelRatio,
        median: r.median,
        p95: r.p95,
        noise: r.noiseMs,
        hitches: r.gcPauses,
        heap: r.heapMB,
        samples: r.gameplay.samples,
        elapsed: r.gameplay.elapsed,
        times: r.gameplay.times,
      };
    } finally {
      await game.close();
    }
  };
  return leased(cwd, () =>
    withBase(cwd, ref, async (base) => {
      const results: [Reading, Reading][] = [];
      for (let i = 0; i < pairs; i++) {
        const first = await measure(i % 2 ? cwd : base),
          second = await measure(i % 2 ? base : cwd);
        results.push(i % 2 ? [second, first] : [first, second]);
      }
      return original === buildId(cwd) ? summarize(results, budget) : { status: "edited" };
    }),
  );
}
