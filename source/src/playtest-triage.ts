import { inbox, artifact, manifestId, origin, type Report } from "./playtest-inbox.ts";
import { buildId, hash, records } from "./cases.ts";
import { trustedCheck } from "./replay-case.ts";
import { reproduce } from "./reproduce.ts";

export type Issue = {
  id: string;
  version: number;
  build: string;
  caseId: string;
  count: number;
  priority: number;
  state: "reproduced" | "assigned" | "locally verified" | "packaged for retest" | "confirmed" | "reopened";
  owner?: string;
  until?: number;
  tested?: string;
};
export const issues = (cwd: string) => records<Issue>(cwd, "queue");

export function group(reports: Report[]) {
  const groups = new Map<string, Report[]>();
  for (const r of reports) {
    const key = hash([r.slug, r.version, r.signature, r.device]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(r);
  }
  return [...groups].sort((a, b) => b[1].length - a[1].length);
}
type Binding = { id: string; check: string; checks: string; blocker: boolean };
const bindings = (cwd: string) => records<Binding>(cwd, "bindings");
export async function bind(cwd: string, slug: string, id: string, check: string, blocker = false) {
  const entries = (await inbox(cwd).list()).filter((r): r is Report => r.kind === "report" && r.origin === origin() && r.slug === slug);
  if (!group(entries).some(([k]) => k === id)) throw Error("unknown group");
  const { checks } = trustedCheck(cwd, check);
  await bindings(cwd).put(id, { id, check, checks, blocker });
  return { status: "bound", id };
}
export async function triage(cwd: string, slug: string) {
  const data = (await inbox(cwd).list()).filter((x) => x.kind !== "water" && x.slug === slug && x.origin === origin());
  const reports = data.filter((x): x is Report => x.kind === "report");
  const templates = new Map((await bindings(cwd).list()).map((r) => [r.id, r]));
  const build = buildId(cwd),
    queue = issues(cwd),
    results = [];
  const local = reports.length ? await artifact(cwd) : undefined;
  const manifest = local && manifestId(local);
  let remaining = 3;
  for (const [id, members] of group(reports).sort(([a], [b]) => Number(!!templates.get(b)?.blocker) - Number(!!templates.get(a)?.blocker))) {
    const { version, device } = members[0],
      count = members.length;
    const mapping = data.find((p) => p.kind === "pin" && p.version === version && p.build === build && p.manifest === manifest);
    const rule = templates.get(id),
      priority = rule?.blocker === true ? 2 : 1;
    const summary = { id, version, device, count, reports: members.map((r) => r.id), priority };
    let issue = await queue.get(id);
    if (!issue && mapping && rule && remaining-- > 0) {
      const play = trustedCheck(cwd, rule.check);
      if (play.checks !== rule.checks) {
        results.push({ ...summary, state: "changed template" });
        continue;
      }
      const result = await reproduce(cwd, play);
      if (result.status === "reproduced" && result.id) {
        issue = { id, version, build, caseId: result.id, count, priority, state: "reproduced" };
        await queue.put(id, issue);
      }
    }
    results.push({ ...summary, state: issue?.state ?? "needs evidence" });
  }
  return { status: "triaged", groups: results.sort((a, b) => b.priority - a.priority || b.count - a.count) };
}
export async function retest(cwd: string, id: string, decision?: string) {
  const db = issues(cwd);
  return db.change((rows) => {
    const issue = rows.find((r) => r.id === id)?.value;
    if (!issue?.tested) throw Error("missing verification");
    if (!decision && issue.state === "locally verified") issue.state = "packaged for retest";
    else if (issue.state === "packaged for retest" && ["confirmed", "reopened"].includes(decision ?? ""))
      issue.state = decision as "confirmed" | "reopened";
    else throw Error("expected verified case or a developer-confirmed retest outcome");
    return { status: "triaged", manifest: { id, caseId: issue.caseId, tested: issue.tested, state: issue.state } };
  });
}
