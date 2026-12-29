import { buildId, newId, records, type Attempt, type Case, type Comparison } from "./cases.ts";
import { replay, trustedCheck, validatePlay, type Play } from "./replay-case.ts";
import { SAFE_KEYPOINT_ID, saveTest } from "./contract.ts";

type Trial = (p: Play, signal: AbortSignal) => Promise<Attempt>;
export const asPlay = (c: Case, k = c.original): Play => ({
  k,
  page: c.page,
  seed: c.seed,
  viewport: c.viewport,
  engine: c.engine,
  checks: c.checks,
});
function* variants(p: Play, seeds: number[], reduce: boolean) {
  const { k } = p,
    a = k.actions;
  if (!reduce) for (const seed of seeds) if (seed !== p.seed) yield { ...p, seed };
  if (reduce)
    for (let length = Math.max(1, Math.floor(a.length / 2)); length; length >>= 1) {
      for (let i = 0; i + length <= a.length; i++) {
        // A shared down/up sequence cannot safely be cut across its boundaries.
        if (a.slice(i, i + length).some((x) => "down" in x || /"(down|up|start|end|press|release)"/i.test(JSON.stringify(x)))) continue;
        const actions = [...a.slice(0, i), ...a.slice(i + length)];
        if (a.some((s) => !("wait" in s)) && !actions.some((s) => !("wait" in s))) continue;
        yield { ...p, k: { ...k, actions } };
      }
    }
  for (const [i, action] of a.entries()) {
    const field = "wait" in action ? "wait" : "frames",
      n = Number(action[field] ?? 1);
    for (const t of reduce ? [Math.floor(n / 2), n - 1] : [n - 1, n + 1]) {
      if (t <= 0) continue;
      const actions = a.slice();
      actions[i] = { ...action, [field]: t };
      yield { ...p, k: { ...k, actions } };
    }
  }
}

export async function search(p: Play, seeds: number[], trial: Trial, signal = AbortSignal.timeout(90000)) {
  const runs: Attempt[] = [],
    start = Date.now();
  const room = () => runs.length < 37 && !signal.aborted && Date.now() - start < 65000;
  const run = async (q: Play) => {
    const r = await trial(q, signal);
    runs.push(r);
    return r;
  };
  let full = p,
    result = await run(p);
  if (result.outcome === "passed")
    for (const q of variants(p, seeds, false)) {
      if (!room()) break;
      const r = await run(q);
      if (r.failure) {
        full = q;
        result = r;
        break;
      }
    }
  const failure = result.failure;
  if (!failure) return { status: result.outcome === "invalid" ? "unsupported" : "inconclusive", runs };
  let shortest = full;
  const visited = new Set<string>();
  while (room()) {
    const previous = shortest;
    for (const q of variants(previous, [], true)) {
      if (!room()) break;
      const token = JSON.stringify(q.k.actions);
      if (visited.has(token)) continue;
      visited.add(token);
      if ((await run(q)).failure === failure) {
        shortest = q;
        break;
      }
    }
    if (shortest === previous) break;
  }
  if (shortest !== full && room() && (await run(full)).failure !== failure) return { status: "unstable", runs };
  const stop = room() ? "no further reduction" : "budget";
  for (let i = 0; i < 3; i++) {
    if (signal.aborted) return { status: "inconclusive", runs };
    if ((await run(shortest)).failure !== failure) return { status: "unstable", runs };
  }
  return { status: "reproduced", full, shortest, failure, stop, runs, variant: full !== p };
}

export async function reproduce(cwd: string, p: Play, seeds: number[] = []) {
  validatePlay(cwd, p);
  const build = buildId(cwd);
  const result = await search(p, seeds, (q, signal) => replay(cwd, q, signal));
  const { runs, status, full, shortest, failure, stop } = result;
  if (!full || !shortest || !failure || !stop) return { status, trials: runs.length };
  if (build !== buildId(cwd)) return { status: "edited" };
  const id = newId();
  await records<Case>(cwd, "cases").put(id, {
    v: 1,
    id,
    build,
    page: full.page,
    checks: full.checks,
    viewport: full.viewport,
    engine: full.engine ?? "chromium",
    seed: full.seed ?? 1,
    clock: "fixed",
    original: full.k,
    reduced: shortest.k,
    runs,
    failure,
    stop,
  });
  return { status, id, trials: runs.length, original: full.k.actions.length, reduced: shortest.k.actions.length, variant: result.variant, stop };
}

export async function getCase(cwd: string, id: string) {
  const c = await records<Case>(cwd, "cases").get(id);
  if (!c || c.v !== 1 || c.id !== id) throw Error("missing or unsupported case");
  validatePlay(cwd, asPlay(c));
  return c;
}
export async function promote(cwd: string, id: string, name: string) {
  const c = await getCase(cwd, id),
    k = c.original,
    current = buildId(cwd);
  const evidence = await records<Comparison>(cwd, "comparisons").get(id);
  if (evidence?.verdict !== "repair candidate" || evidence.candidate !== current || evidence.before.some((r) => r.failure !== c.failure))
    throw Error("run diagnose against the failing revision first");
  if (
    !SAFE_KEYPOINT_ID.test(name) ||
    current === c.build ||
    c.seed !== 1 ||
    (!k.replay && (c.viewport.device || c.viewport.width !== 1280 || c.viewport.height !== 800 || c.viewport.deviceScaleFactor !== 1))
  )
    throw Error("cannot promote unchanged or incompatible case");
  for (let n = 0; n < 3; n++) if ((await replay(cwd, asPlay(c))).outcome !== "passed") throw Error("repair not verified");
  if (current !== buildId(cwd)) throw Error("edited during verification");
  const steps = [{ state: k.state, frames: 0 }, ...k.actions, ...((k.frames ?? 60) ? [{ wait: k.frames ?? 60 }] : [])];
  await saveTest(
    cwd,
    name,
    steps,
    k.expect,
    c.page,
    k.drawn,
    null,
    k.replay && k.expectVisual ? { replay: k.replay, expect: k.expectVisual } : undefined,
  );
  return { status: "promoted", id: name };
}
export async function reproductionCommand(cwd: string, value: (flag: string) => string | undefined) {
  const id = value("--promote"),
    purge = value("--purge");
  if ([purge, id, value("--check")].filter(Boolean).length !== 1) throw Error("choose exactly one of --check, --promote or --purge");
  if (purge) return { status: (await records(cwd, "cases").forget(purge)) ? "deleted" : "missing" };
  if (id) return promote(cwd, id, value("--as") ?? "");
  const p = trustedCheck(cwd, value("--check") ?? "", value("--fixture"));
  const seeds = value("--seeds")?.split(",").map(Number) ?? [];
  if (seeds.length > 32 || seeds.some((s) => !Number.isSafeInteger(s))) throw Error("invalid seeds");
  return reproduce(cwd, { ...p, page: value("--page") ?? p.page }, seeds);
}
