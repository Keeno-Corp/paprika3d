import { spawnSync } from "node:child_process";
import { join } from "node:path";
import { resolveCoordinatorRoot, resolvePythonBinary } from "./swarm.ts";
import { randomInt } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { execFileSync } from "node:child_process";
import { git, withBase } from "./diagnose.ts";
import { loadChecks } from "./contract.ts";
import { replay, trustedCheck } from "./replay-case.ts";
import { hash } from "./cases.ts";

export interface Decision {
  stop?: boolean;
  remaining?: number;
  changed?: boolean;
  blind?: boolean;
  best?: number;
  score?: number | null;
  stale?: number;
  failed?: number;
  repeated?: number;
  used?: number;
  limit?: number;
  reassess?: number;
  repeatAt?: number;
  failAt?: number;
  review?: Record<string, unknown>;
  candidate?: string;
}
export function policy(input: Decision) {
  const py = resolvePythonBinary();
  if (!py) throw Error("Adaptive loop requires Python 3.10+");
  const path = join(resolveCoordinatorRoot(), "src/swarm_coordinator/policy.py");
  const call = spawnSync(py.bin, [...py.prefixArgs, "-I", "-B", path], {
    input: JSON.stringify({ ...input, v: 1 }),
    encoding: "utf8",
    timeout: 5000,
    maxBuffer: 65536,
  });
  if (call.status !== 0) throw Error("adaptive policy unavailable, check installed swarm package");
  const reply = JSON.parse(call.stdout);
  if (
    reply.v !== 1 ||
    !["stop", "reset", "incomplete", "tie", "candidate", "baseline", "compare", "reassess", "diagnose", "assign", "build"].includes(reply.action)
  )
    throw Error("invalid adaptive policy response");
  return reply.action as string;
}

export function history(input: { score: number | null; recovery?: string; decision?: string; finding?: string }[]) {
  let stale = 0,
    used = 0,
    best = -1;
  for (const it of input) {
    if (it.recovery === "reassess") used++;
    if (it.score === null || it.decision === "incomplete") continue;
    if (it.decision === "tie") {
      // Move the comparison baseline without counting a tie as a gain.
      best = it.score;
      stale++;
    } else if (it.decision === "candidate" || (!it.decision && it.score > best)) {
      best = it.score;
      stale = 0;
    } else stale++;
  }
  let repeated = 0;
  const valid = input.filter(it => it.score !== null && it.decision !== "incomplete");
  const last = valid.at(-1)?.finding;
  if (last)
    for (const it of valid.slice().reverse()) {
      if (it.finding !== last) break;
      repeated++;
    }
  const tried = input.some((it) => it.finding === last && it.recovery === "diagnose");
  return { stale, used, failed: tried ? 0 : Math.max(0, repeated - 1), repeated };
}
export function recoveryHint(action: string) {
  switch (action) {
    case "assign":
      return "Own the recurring issue in the last review. State a reproducible acceptance check before editing.";
    case "diagnose":
      return "Reproduce the recurring issue independently. Identify a new cause and test one alternative to the previous failed repair.";
    case "reassess":
      return "Reassess the approach from gameplay evidence. Identify two competing explanations, rule one out with a matched control and test the other.";
    default:
      return "";
  }
}
export function blindVerdict(reply: string, candidate: string) {
  let parsed;
  try {
    parsed = JSON.parse(reply.trim().replace(/^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$/g, ""));
  } catch {
    return "incomplete";
  }
  if (
    !["A", "B", "TIE"].includes(parsed?.winner) ||
    typeof parsed.summary !== "string" ||
    typeof parsed.a !== "string" ||
    typeof parsed.b !== "string" ||
    !parsed.a.trim() ||
    !parsed.b.trim()
  )
    return "incomplete";
  if (!parsed.summary.trim()) return "incomplete";
  if (parsed.winner === "TIE") return "tie";
  if (parsed.a.trim() === parsed.b.trim() || !["high", "medium"].includes(parsed.confidence) ||
      typeof parsed.inputs !== "string" || !parsed.inputs.trim()) return "incomplete";
  if (parsed.winner === candidate) return "candidate";
  if (parsed.regression !== candidate)
    return "incomplete";
  return "baseline";
}
export async function blindPair<T>(
  cwd: string,
  base: string,
  head: string,
  review: (dir: string, file: string, candidate: string) => Promise<T>,
) {
  const dir = mkdtempSync(join(tmpdir(), "paprika-pair-")),
    candidate = randomInt(2) ? "A" : "B";
  try {
    for (const side of ["A", "B"]) {
      const dest = join(dir, side),
        ref = side === candidate ? head : base;
      if (!/^[a-f0-9]{4,40}$/.test(ref)) throw Error("invalid revision");
      mkdirSync(dest);
      const archive = execFileSync("git", ["archive", "--format=tar", ref], { cwd, maxBuffer: 128 * 1024 * 1024, timeout: 15000 });
      execFileSync("tar", ["-xf", "-"], { cwd: dest, input: archive, timeout: 15000 });
      for (const name of readdirSync(dest))
        if ([".git", "paprika-loop", "paprika-swarm"].includes(name) || name.endsWith("-notes.md"))
          rmSync(join(dest, name), { recursive: true, force: true });
      if (existsSync(join(cwd, "node_modules"))) symlinkSync(join(cwd, "node_modules"), join(dest, "node_modules"), "dir");
    }
    const file = join(dir, "compare.md");
    writeFileSync(
      file,
      "Compare the two local games A and B, read-only. Play identical inputs and seeds on each. " +
      "Respect intended trade-offs. Return JSON only with winner (A, B or TIE), confidence, summary, inputs, a and b. " +
      "Describe the matched inputs and concrete observations on each side. Only for a reproducible failure against " +
      "the request include regression (the failing side, A or B). A preference alone is not a failure. No history or score lookup.",
    );
    return await review(dir, file, candidate);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

/** A solo attempt has one owner. Never infer independent changes by slicing a shared file. */
export async function alternative(cwd: string, base: string, tag: string, edit: (dir: string) => Promise<boolean>, stop: () => boolean) {
  return withBase(cwd, base, async (dir, sha) => {
    if (stop()) return;
    const checks = ["game-contract.json", "game-tests.json"].filter((file) => existsSync(join(dir, file)));
    const frozen = checks.map((file) => loadChecks(dir, { file }));
    const notes = join(dir, "paprika-loop");
    rmSync(notes, { force: true, recursive: true });
    mkdirSync(notes);
    if (!(await edit(dir)) || stop()) return;
    git(dir, "add", "-A", "--", ".", ":!paprika-loop", ":!node_modules", ":!paprika3d");
    if (git(dir, "diff", "--cached", "--name-only"))
      git(dir, "-c", "user.name=Paprika", "-c", "user.email=loop@localhost", "commit", "-qm", "isolated candidate");
    const candidate = git(dir, "rev-parse", "HEAD");
    if (candidate === sha || !git(dir, "diff", "--name-only", sha, candidate, "--", ".", ":!paprika-loop")) return;
    git(dir, "diff", "--check", sha, candidate);
    for (const { contract, checks: ref } of frozen) {
      if (loadChecks(dir, { file: ref.file }).checks.digest !== ref.digest) return;
      for (const k of contract.keypoints) {
        if (stop() || (await replay(dir, trustedCheck(dir, k.id, ref.file))).outcome !== "passed") return;
      }
    }
    if (stop() || git(dir, "rev-parse", "HEAD") !== candidate || git(dir, "status", "--porcelain", "-uno", "--", ".", ":!paprika-loop")) return;
    git(cwd, "tag", tag, candidate);
    return candidate;
  });
}
export function finding(text: string) {
  const line = text.match(/^\s*(?:[*# ]*)Next[:* ]+([^\n]+)/im)?.[1] ?? "";
  const words =
    line
      .toLowerCase()
      .replace(/\d+/g, "")
      .match(/[a-z]{4,}/g) ?? [];
  return words.length ? hash(words.slice(0, 12)) : undefined;
}
