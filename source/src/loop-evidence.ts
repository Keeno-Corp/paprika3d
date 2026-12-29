import { existsSync } from "node:fs";
import { join } from "node:path";
import { hash, newId, records, type Case } from "./cases.ts";
import { loadChecks } from "./contract.ts";
import { git, withBase } from "./diagnose.ts";
import { issues, type Issue } from "./playtest-triage.ts";
import { asPlay, getCase } from "./reproduce.ts";
import { replay, trustedCheck, type Play } from "./replay-case.ts";
import { isEnterprise } from "./enterprise.ts";

export async function claim(cwd: string, owner: string, ttl: number) {
  return issues(cwd).change((rows) => {
    const now = Date.now();
    const eligible = rows
      .map((x) => x.value)
      .filter((x) => ["reproduced", "reopened"].includes(x.state) || (x.state === "assigned" && (x.until ?? 0) <= now));
    const issue = eligible.sort((a, b) => b.priority - a.priority || b.count - a.count)[0];
    if (!issue) return;
    Object.assign(issue, { owner, state: "assigned", until: now + ttl });
    return issue;
  });
}
export async function settle(cwd: string, issue: Issue, tested?: string) {
  await issues(cwd).change((rows) => {
    const q = rows.find((x) => x.id === issue.id)?.value;
    if (!q || !issue.owner || q.owner !== issue.owner || q.state !== "assigned") return;
    q.state = tested && (q.until ?? 0) > Date.now() ? "locally verified" : "reopened";
    q.tested = q.state === "locally verified" ? tested : undefined;
    delete q.owner;
    delete q.until;
  });
}
function controls(cwd: string, subject: Play) {
  const list: Play[] = [];
  for (const file of ["game-tests.json", "game-contract.json"])
    if (existsSync(join(cwd, file))) {
      for (const k of loadChecks(cwd, { file }).contract.keypoints) if (k.id !== subject.k.id) list.push(trustedCheck(cwd, k.id, file));
    }
  return list;
}
export async function assignment(cwd: string, minutes: number) {
  if (process.env.PAPRIKA3D_VERIFIED_ISSUES !== "1" || isEnterprise()) return;
  // Bound the per-run recheck. Prioritize a previously verified case when its failure returns.
  const queue = issues(cwd);
  const past = (await queue.list()).filter((r) => r.tested && ["confirmed", "packaged for retest", "locally verified"].includes(r.state));
  if (past.length) {
    const prior = past[Math.floor(Date.now() / 60000) % past.length],
      c = await records<Case>(cwd, "cases").get(prior.caseId);
    if (c && c.v === 1 && (await replay(cwd, asPlay(c))).failure === c.failure && (await replay(cwd, asPlay(c))).failure === c.failure) {
      await queue.change((rows) => {
        const item = rows.find((r) => r.id === prior.id)?.value;
        if (item && item.state === prior.state && item.tested === prior.tested) {
          item.state = "reopened";
          delete item.tested;
        }
      });
    }
  }
  const issue = await claim(cwd, newId(), Math.max(5, minutes + 5) * 60000);
  if (!issue) return;
  try {
    const before = git(cwd, "rev-parse", "--verify", "HEAD");
    const c = await getCase(cwd, issue.caseId),
      p = asPlay(c),
      control = controls(cwd, p);
    if (!control.length || (await replay(cwd, p)).failure !== c.failure) {
      await settle(cwd, issue);
      return;
    }
    for (const q of control)
      if ((await replay(cwd, q)).outcome !== "passed") {
        await settle(cwd, issue);
        return;
      }
    const check = p.k.id;
    if (!/^[\w.-]{1,64}$/.test(check)) throw Error("unsupported assignment ID");
    const hint =
      "\nVerified local issue " +
      issue.caseId +
      ". Reproduce saved check " +
      check +
      " and fix its gameplay failure. Preserve all original expectations and controls.";
    return {
      hint,
      async finish(ref?: string) {
        let tested: string | undefined;
        try {
          if (!ref) return;
          await withBase(cwd, ref, async (dir, sha) => {
            if (sha === before) return;
            git(cwd, "merge-base", "--is-ancestor", before, sha);
            for (const q of [p, p, p, ...control]) {
              if ((await replay(dir, q)).outcome !== "passed") return;
            }
            if (hash(controls(dir, p)) !== hash(control) || hash(trustedCheck(dir, check).k.expect) !== hash(p.k.expect)) return;
            if (git(cwd, "rev-parse", "--verify", ref + "^{commit}") === sha) tested = sha;
          });
        } finally {
          await settle(cwd, issue, tested);
        }
      },
    };
  } catch (e) {
    await settle(cwd, issue);
    throw e;
  }
}
