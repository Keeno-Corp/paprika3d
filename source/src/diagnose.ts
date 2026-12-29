import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { openGame } from "./browser.ts";
import { prepareKeypoint } from "./check.ts";
import { pathValue } from "./contract.ts";
import { probePlay, type Step } from "./input.ts";
import { buildId, hash, records, type Attempt, type Comparison } from "./cases.ts";
import { asPlay, getCase } from "./reproduce.ts";
import { replay, trustedCheck, validatePlay, type Play } from "./replay-case.ts";

export function git(cwd: string, ...args: string[]) {
  return execFileSync("git", ["-c", "core.hooksPath=/dev/null", ...args], { cwd, timeout: 20000, encoding: "utf8" }).trim();
}
export async function withBase<T>(cwd: string, ref: string, run: (dir: string, sha: string) => Promise<T>) {
  if (!/^[a-z0-9][\w./~-]{0,127}$/i.test(ref) || ref.includes("..") || git(cwd, "rev-parse", "--show-prefix"))
    throw Error("need project root and local revision");
  const sha = git(cwd, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}");
  const root = mkdtempSync(join(tmpdir(), "paprika-base-")),
    dir = join(root, "base");
  try {
    git(cwd, "worktree", "add", "--detach", "--quiet", dir, sha);
    if (existsSync(join(cwd, "node_modules"))) symlinkSync(join(cwd, "node_modules"), join(dir, "node_modules"), "dir");
    return await run(dir, sha);
  } finally {
    if (existsSync(join(dir, ".git"))) git(cwd, "worktree", "remove", "--force", dir);
    rmSync(root, { recursive: true, force: true });
  }
}
export function classify(a: Attempt[], b: Attempt[]) {
  const keys = (r: Attempt[]) => new Set(r.map((x) => x.failure || x.outcome));
  if (Math.min(a.length, b.length) < 2 || [...a, ...b].some((x) => x.outcome !== "passed" && !x.failure)) return "invalid setup";
  if (keys(a).size !== 1 || keys(b).size !== 1) return "unstable";
  if (a[0].failure === b[0].failure) return a[0].failure ? "pre-existing failure" : "both pass";
  if (!a[0].failure) return "regression";
  return !b[0].failure ? "repair candidate" : "changed failure";
}

// Isolate the diagnostic probes from the uninstrumented checks that decide the verdict.
async function trace(cwd: string, p: Play, targets?: string[]) {
  const { url } = validatePlay(cwd, p),
    { device, ...viewport } = p.viewport;
  const g = await openGame({ cwd, url, viewport, device, engine: p.engine, config: { seed: p.seed } });
  const events: { target: string; values: (number | boolean | string)[] }[] = [],
    actions = structuredClone(p.k.actions),
    signal = AbortSignal.timeout(15000);
  try {
    if ((await prepareKeypoint(g, p.k.state, { signal })) !== "") throw Error("invalid setup");
    let target = "";
    const steps = [...actions, ...((p.k.frames ?? 60) ? [{ wait: p.k.frames ?? 60 }] : [])];
    await probePlay(g, steps as Step[], signal, {
      async before(i) {
        signal.throwIfAborted();
        const a: Record<string, unknown> = steps[i];
        target = "";
        if (typeof a.x === "number" && typeof a.y === "number") {
          const hit = await g.page.evaluate(
            ({ x, y, wanted }) => {
              const el = document.elementFromPoint(x, y),
                id = el?.id ?? "";
              const matches = [...document.querySelectorAll("[id]")].filter((e) => e.id === wanted);
              const node = wanted && matches.length === 1 ? matches[0] : null,
                rect = node?.getBoundingClientRect();
              if (rect && rect.width && rect.height && id !== wanted) {
                const x = rect.x + rect.width / 2,
                  y = rect.y + rect.height / 2;
                if (document.elementFromPoint(x, y) === node) return { id, move: { x, y } };
              }
              return { id };
            },
            { x: a.x, y: a.y, wanted: targets?.[i] },
          );
          target = hit.id;
          if (hit.move) Object.assign(a, hit.move);
        }
      },
      async after() {
        const state = await g.page.evaluate("window.__game.observe()");
        const values = p.k.expect.map((e) => {
          const v = pathValue(state, e.path);
          return typeof v === "number" || typeof v === "boolean" ? v : hash([v]);
        });
        events.push({ target, values });
      },
    });
    signal.throwIfAborted();
    return { actions, events };
  } finally {
    await g.close();
  }
}
export async function diagnose(cwd: string, id: string, ref: string, control?: string) {
  const c = await getCase(cwd, id),
    p = asPlay(c),
    candidate = buildId(cwd);
  return withBase(cwd, ref, async (base, sha) => {
    const before: Attempt[] = [],
      after: Attempt[] = [];
    for (let i = 0; i < 3; i++) {
      before.push(await replay(base, p));
      after.push(await replay(cwd, p));
    }
    let verdict = classify(before, after);
    const baselineBuild = buildId(base);
    if (verdict === "repair candidate" && (baselineBuild !== c.build || before.some((r) => r.failure !== c.failure)))
      verdict = "unmatched baseline";
    const ctrl = control && trustedCheck(cwd, control);
    if (ctrl && ((await replay(base, ctrl)).outcome !== "passed" || (await replay(cwd, ctrl)).outcome !== "passed")) verdict = "invalid setup";
    let divergence,
      drift = false;
    if (["regression", "pre-existing failure", "repair candidate", "changed failure"].includes(verdict)) {
      try {
        const a = await trace(base, p),
          b = await trace(cwd, p);
        const i = a.events.findIndex((e, i) => hash(e) !== hash(b.events[i]));
        if (i >= 0) {
          divergence = { step: i + 1, before: a.events[i], after: b.events[i] };
          if (verdict === "regression" && a.events[i].target && a.events[i].target !== b.events[i].target) {
            const moved = await trace(
              cwd,
              p,
              a.events.map((e) => e.target),
            );
            if (
              hash(moved.actions) !== hash(p.k.actions) &&
              (await replay(cwd, { ...p, k: { ...p.k, actions: moved.actions } })).outcome === "passed"
            )
              verdict = "stale interaction";
          }
        }
      } catch {
        /* A probe unsupported by the game leaves the original outcomes intact. */
      }
      try {
        drift = hash(trustedCheck(cwd, p.k.id).k.expect) !== hash(p.k.expect);
      } catch {}
    }
    if (candidate !== buildId(cwd)) verdict = "edited";
    const report = {
      v: 1 as const,
      id,
      base: sha,
      baselineBuild,
      candidate,
      before,
      after,
      verdict,
      divergence,
      viewport: p.viewport,
      changedFiles: git(cwd, "diff", "--name-only", sha, "--").split("\n").filter(Boolean).slice(0, 40),
      possibleExpectationDrift: drift,
    };
    await records<Comparison>(cwd, "comparisons").put(id, report);
    return { status: "diagnosed", ...report };
  });
}
