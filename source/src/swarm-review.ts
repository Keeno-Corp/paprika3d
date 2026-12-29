// Split only the review of a fixed game revision. No model call is needed to
// combine the verdict: each brief item has one owner and one vote.
import { spawnSync } from "node:child_process";
import { copyFileSync, existsSync, lstatSync, mkdtempSync, realpathSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { AgentRequest, AgentResult } from "./agent.ts";

export interface Criterion { id: number; title: string }

export function reviewGroups(brief: string, builders: number, small: boolean): Criterion[][] {
  if (small || !Number.isInteger(builders) || builders < 4 || builders > 16) return [];
  // Keep unusual scoring rules with one judge rather than averaging weights twice.
  if (/\b(?:weighted (?:mean|average|score)|score weights|scoring weights)\b/i.test(brief)) return [];
  const section = brief.split(/^#{1,6}\s+must[ -]haves?\s*:?\s*$/im)[1]?.split(/^#{1,6}\s/m)[0];
  const names = section === undefined
    ? ["Looks", "Plays or feels", "Matches the request", "Faults"]
    : [...section.matchAll(/^\s*(?:[-*+] |\d+[.)]\s+)(.+)$/gm)].map(m => m[1].trim());
  if (!names.length) return [];
  if (section !== undefined && !/\b(?:these|exactly|use) (?:\w+ )?(?:categories|ratings|criteria)\b|no extra faults/i.test(brief)) names.push("Faults");
  const criteria = names.map((title, i) => ({ id: i + 1, title }));
  const count = Math.min(Math.floor(builders / 2), criteria.length);
  if (count < 2) return [];
  return Array.from({ length: count }, (_, i) =>
    criteria.slice(Math.floor(i * criteria.length / count), Math.floor((i + 1) * criteria.length / count)));
}

function git(cwd: string, ...args: string[]): string {
  const p = spawnSync("git", args, { cwd, encoding: "utf8", timeout: 10_000 });
  if (p.status !== 0) throw new Error(`Review checkout: git ${args[0]} failed`);
  return p.stdout.trim();
}

export function reviewPlan(cwd: string, builders: number, base: string) {
  const sha = git(cwd, "rev-parse", "HEAD");
  const brief = git(cwd, "show", "HEAD:BRIEF.md");
  let small = false;
  if (/^[a-f0-9]{40,64}$/.test(base)) {
    const changes = git(cwd, "diff", "--numstat", "--no-renames", base, sha, "--", ".",
      ":!*-notes.md", ":!*.test.js", ":!paprika-loop", ":!paprika-swarm");
    const rows = changes ? changes.split("\n") : [];
    small = rows.length <= 2 && rows.reduce((sum, row) => {
      const [added, removed] = row.split("\t");
      return sum + Number(added) + Number(removed);
    }, 0) <= 40;
  }
  return { sha, groups: reviewGroups(brief, builders, small) };
}

// Use a disposable local clone per extra browser so state, input, captures and
// control sockets cannot overwrite the lead reviewer's evidence.
export function reviewCopy(cwd: string, sha: string): string {
  const copy = realpathSync(mkdtempSync(join(tmpdir(), "paprika-review-")));
  try {
    git(cwd, "clone", "--quiet", "--shared", "--no-checkout", "--", cwd, copy);
    git(copy, "checkout", "--quiet", "--detach", sha);
    if (git(copy, "rev-parse", "HEAD") !== sha) throw new Error("Reviewer checkout differs");
    for (const item of ["node_modules", "geo.js", "fx.js", "fx.d.ts", "navmesh.js", ".mcp.json"]) {
      const from = join(cwd, item), to = join(copy, item);
      if (!existsSync(from) || lstatSync(to, { throwIfNoEntry: false })) continue;
      if (item === "node_modules") symlinkSync(realpathSync(from), to, "junction");
      else copyFileSync(from, to);
    }
    return copy;
  } catch (error) {
    rmSync(copy, { recursive: true, force: true });
    throw error;
  }
}

export function partialRequest(req: AgentRequest, cwd: string, group: Criterion[], i: number, total: number): AgentRequest {
  const assignment = group.map(c => `${c.id}. ${c.title}`).join("\n");
  const original = req.prompt.replaceAll(req.cwd, cwd);
  const format = original.lastIndexOf("Respond only with a JSON object. Put the complete criterion lines");
  const prompt = format < 0 ? original : original.slice(0, format);
  const lanes = original.match(/Assign fixes only to these lanes: [^\n]+/g)?.at(-1) ?? "";
  return {
    ...req, cwd, readOnly: true, allowWeb: false,
    prompt: `${prompt}
Parallel review ${i + 1} of ${total}. This assignment replaces the whole-game scoring and response instructions.
Test ONLY the following criteria. Other reviewers cover the rest. Open the game independently in Paprika with cwd=${cwd}.
${assignment}
Use the brief's rating limits, distinguish observed and unverified results, and give evidence for each assigned ID. Answer the brief's questions within your scope. ${lanes}
Return only JSON with these keys (syntax only): {"criteria":[{"id":${group[0].id},"score":number,"evidence":"specific check, comparison and limits"}],"summary":"main finding and next step","glitches":[],"lane_tasks":{}}.
Include every assigned ID exactly once. Use null for missing scores. Do not score the whole game.`,
  };
}

type Mark = { id: number; score: number; evidence: string };
function decode(text: string) {
  return JSON.parse(text.trim().replace(/^```(?:json)?\s*|\s*```$/g, ""));
}

export function partialGrade(text: string, group: Criterion[]): Mark[] | null {
  try {
    const marks: Mark[] = decode(text).criteria;
    if (!Array.isArray(marks) || marks.length !== group.length) return null;
    const ordered = group.map(c => marks.find(m => m.id === c.id)!);
    return ordered.every(m => m && Number.isFinite(m.score) && m.score >= 1 && m.score <= 10 &&
      typeof m.evidence === "string" && m.evidence.trim()) ? ordered : null;
  } catch { return null; }
}

export function combineReviews(groups: Criterion[][], parts: AgentResult[], unchanged: boolean): AgentResult {
  const issues = new Set<string>(), tasks = new Map<string, Set<string>>();
  const findings: string[] = [], scores: number[] = [], missing: number[] = [];
  let turns = 0, tokens = 0, inputTokens = 0, outputTokens = 0, costUsd: number | "unknown" = 0;
  for (const [i, part] of parts.entries()) {
    turns += part.turns;
    tokens += part.tokens;
    inputTokens += part.usage.inputTokens ?? 0;
    outputTokens += part.usage.outputTokens ?? 0;
    costUsd = typeof costUsd === "number" && typeof part.costUsd === "number" ? costUsd + part.costUsd : "unknown";
    const grades = part.ok && partialGrade(part.text, groups[i]);
    if (!grades) { missing.push(i + 1); continue; }
    const body = decode(part.text);
    for (const [k, mark] of grades.entries()) {
      scores.push(mark.score);
      findings.push(`${mark.id}. ${groups[i][k].title} — ${mark.score}/10. ${mark.evidence}`);
    }
    if (typeof body.summary === "string" && body.summary.trim()) findings.push(body.summary);
    if (Array.isArray(body.glitches)) for (const g of body.glitches) if (typeof g === "string") issues.add(g);
    for (const [lane, items] of Object.entries(body.lane_tasks ?? {})) {
      if (!Array.isArray(items)) continue;
      const fixes = tasks.get(lane) ?? new Set<string>();
      for (const item of items) if (typeof item === "string") fixes.add(item);
      tasks.set(lane, fixes);
    }
  }
  const ok = unchanged && missing.length === 0 && parts.length === groups.length && scores.length > 0;
  const score = ok ? Math.round(scores.reduce((a, b) => a + b, 0) * 10 / scores.length) / 10 : null;
  const required = groups.reduce((n, g) => n + g.length, 0);
  const coverage = unchanged && !ok && scores.length
    ? [`Partial ratings: ${scores.length} of ${required} criteria. No overall grade.`] : [];
  const summary = [ok ? `Full review by ${parts.length} reviewers` : !unchanged ? "Review revision changed"
    : `Incomplete review. Missing reviewer results: ${missing.join(", ")}`, ...coverage, ...findings].join("\n");
  const lane_tasks = Object.fromEntries([...tasks].map(([key, items]) => [key, [...items]]));
  return {
    ...parts[0], ok, exitCode: ok ? 0 : 1, stderr: ok ? "" : summary.split("\n")[0],
    text: JSON.stringify({ score, summary, glitches: [...issues], lane_tasks }),
    turns, tokens, costUsd, usage: { inputTokens, outputTokens, tokens, costUsd },
    rateLimited: parts.some(p => p.rateLimited),
  };
}
