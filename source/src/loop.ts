// paprika-loop: builds a request over a set time in fresh `claude -p` sessions, as many improvements as fit in each, a read-only judge
// session after each, and a git commit per iteration. A fresh session per iteration is what resets the context: nothing
// in a session can clear it and no hook sees how full it is,
// so a turn cap ends each session (150 turns for a builder, compacting at 30% of its window past 40), and loop.json keeps
// each session's tokens so the cap can be tuned. The judge exists because a builder grading its own work scores it high and repeats itself: the judge's Next
// list is the next builder's task, and its review informs the selection (tag paprika-loop/best). Everything the loop
// writes goes under <cwd>/paprika-loop/, which the fingerprint skips: PROMPT.md, PROGRESS.md (the agents' notes, one
// section per session), LATEST.md (its last builder and judge sections, the handoff each session reads), judge-<n>.md,
// LESSONS.md (the judges' `Lesson:` lines, which LATEST.md ends with), stream-<n>.jsonl, judge-stream-<n>.jsonl and judge-stream-<n>-verdict.jsonl (the raw streams), loop.json, REPORT.md, and
// .revision (a change to PROMPT.md the running session has not been handed yet). The loop runs until the time is up: the
// person owns PROMPT.md and may change it at any time, and a page that meets it is where going beyond it starts.
// Node APIs only: the published builds run this on Node.
import { spawn, spawnSync } from "node:child_process";
import { cpSync, createWriteStream, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, unwatchFile, watchFile, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { basename, join, sep } from "node:path";
import { extractTarGz } from "./skills-pack.ts";
import {
  CODEX_MCP_ENV_VARS,
  computeRateLimitBackoffMs,
  isNonRetryableUsageLimit,
  isRateLimitError,
  resolveAdapter,
  runAdapterCommand,
  type AgentKind,
} from "./agent.ts";
import { envKey, missingKey, type Env } from "./credentials.ts";
import { claudeCloudModel, claudeInference, isEnterprise } from "./enterprise.ts";

export type { AgentKind };

const PLUGIN_TOOL = "mcp__plugin_paprika3d_paprika__";
const ALLOWED = `Bash,Edit,Write,Read,Glob,Grep,${PLUGIN_TOOL}*`;
// an unattended session never publishes: nobody asked, and `publish` puts the project on a public link
const NO_PUBLISH = `${PLUGIN_TOOL}publish`;
const JUDGE_DISALLOWED = `Edit,Write,NotebookEdit,Bash,${NO_PUBLISH}`; // the judge changes nothing: the driver appends its reply to PROGRESS.md
const AGY_JUDGE_BLOCK = "write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content|sed_file|notebook_edit|run_command";
// the installed builds' names; --settings switches them off for a builder without the plugin
const NO_PLUGIN = { enabledPlugins: { "paprika3d@paprika3d": false, "paprika3d@paprika3d-dev": false } };
const AGY_NO_PLUGIN = JSON.stringify({ plugins: { paprika3d: { enabled: false } } });
const EXIT_MS = 10_000; // a session still running this long after its result line is stopped: a background server it started kept one alive 75 minutes (#143)

export interface LoopOptions {
  cwd: string; prompt: string; minutes: number; model?: string;
  twoD?: boolean;
  plateauRecovery?: boolean; blindAb?: boolean;
  repeatFindingThreshold?: number; failedFixThreshold?: number; reassessThreshold?: number; maxReassessments?: number;
  /** Which CLI runs each session; by default inferred from the command or model, falling back to Claude Code. */
  agent?: AgentKind;
  billing?: "api";
  codex?: string;
  reasoningEffort?: "low" | "medium" | "high" | "xhigh";
  /** Turn caps per session: the builder's (150, as the 2026-10-24 scene loops ran; past 40 turns it compacts at 30% of its window); the judge's (20) is a look, a play and a verdict (the first dry run's judges took 11 to 15 turns). */
  builderTurns?: number; judgeTurns?: number;
  /** No session after the first starts with fewer minutes left than this: 15 for builders over 40 turns, else 5. A
   *  150-turn builder started with 5 minutes left committed nothing (2026-10-24 scene loops). */
  minIterationMinutes?: number;
  /** The CLI command to run (`claude` or `agy` on PATH), or a command line that takes its arguments after its last word
      (`bun bench/pool.ts claude --` runs each session on the bench account pool, rerun on the next account at a limit),
      and the plugin folder to load for a session; by default this plugin's root when it is a clone, and nothing when it
      is an installed plugin, which every session loads by itself. */
  claude?: string; pluginDir?: string;
  /** false runs the builder with no paprika3d at all (no --plugin-dir, the installed plugin switched off), the judge still with it: the no-plugin arm of an A/B (true). */
  builderPlugin?: boolean;
  /** The CLI command for builder sessions only (`claude` / `agy` by default): a wrapper that seals the builder in a sandbox, the judge left outside it. */
  builderClaude?: string;
  /** The sessions' system prompt files: by default `builder.md` and `judge.md` in skills/paprika-loop/,
      or another pair for another kind of build (`builder-scene.md` and `judge-scene.md` rebuild a room from photos). */
  builderPrompt?: string; judgePrompt?: string;
  /** Stop after two sessions in a row that change nothing (false: the loop runs until the time is up). */
  idleStop?: boolean;
  /** Optional custom command template when `agent: "custom"`. */
  commandTemplate?: string | string[];
  /** Bounded exponential-backoff retries on transient HTTP 429 / rate-limit errors (default 3; 0 disables). */
  maxRateLimitRetries?: number;
  /** Base backoff delay in ms for rate-limit retries (default 2000). */
  rateLimitBaseMs?: number;
  /** Max backoff delay in ms for rate-limit retries (default 60000). */
  rateLimitMaxMs?: number;
  exitMs?: number;
  /** Optional sleep hook for deterministic testing of rate-limit backoff. */
  sleep?: (ms: number) => Promise<void>;
}

const commandBin = (command?: string) => command?.trim().split(/\s+/)[0];
const isCodexBin = (bin?: string) => !!bin && /^codex(?:\.|$)/i.test(basename(bin));

export function resolveAgent(o: Pick<LoopOptions, "agent" | "model" | "claude" | "codex">): AgentKind {
  if (o.agent) return o.agent;
  const bin = commandBin(o.claude);
  if (o.codex || isCodexBin(bin)) return "codex";
  if (bin && /^agy(?:\.|$)/i.test(basename(bin))) return "agy";
  if (o.model && /^gemini/i.test(o.model)) return "agy";
  if (o.model && /^(?:gpt|o[134]|astra)/i.test(o.model)) return "codex";
  return "claude";
}

export function isLongThinking(o: Pick<LoopOptions, "model" | "reasoningEffort">): boolean {
  return /astra/i.test(o.model ?? "") || o.reasoningEffort === "xhigh";
}

export function codexBudgets(o: Pick<LoopOptions, "model" | "reasoningEffort">) {
  return isLongThinking(o)
    ? { initialJudgeReserveMs: 3 * 60_000, minJudgeReserveMs: 2 * 60_000, maxJudgeReserveMs: 10 * 60_000, verdictMs: 90_000, minBuildMs: 2 * 60_000 }
    : { initialJudgeReserveMs: 90_000, minJudgeReserveMs: 60_000, maxJudgeReserveMs: 5 * 60_000, verdictMs: 20_000, minBuildMs: 30_000 };
}
export interface Iteration { pendingReview?: boolean; recovery?: string; decision?: string; goal?: string; finding?: string; experiments?: { base:string; commit?:string; verdict:string; score?:number }[]; n: number; turns: number; tokens: number; costUsd: number; minutes: number; commit: string | null; score: number | null; judgeTurns: number; judgeTokens: number }
/** `best.brief` keys the brief its judge scored against (`briefKey`): a score for another brief does not compare (#128, #147). */
export interface LoopResult { iterations: Iteration[]; best: { n: number; commit: string; score: number; brief?: string } | null; text: string }

const ROOT = join(import.meta.dirname, "..");
// The hook that hands a running session the changed lines of its brief (hooks/revision.ts) rides in each session's --settings
// behind a `test -f`, never in hooks.json: there it would start a process on every tool call of every session, and here only
// `test` runs until the driver writes .revision. A watched file, not counted notes: the Backrooms inbox hook counted lines and
// missed 5 of 17 notes (analysis/loop-driver.md §8). The Node build has the .js, a clone the .ts; `|| true` keeps a call with
// no revision pending a success, not a hook error.
const HOOK = existsSync(join(ROOT, "hooks", "revision.js")) ? `node '${join(ROOT, "hooks", "revision.js")}'` : `bun run '${join(ROOT, "hooks", "revision.ts")}'`;
const SETTINGS = (plugin: boolean) => JSON.stringify({ ...plugin ? {} : NO_PLUGIN, hooks: { PostToolUse: [{ hooks: [{ type: "command", command: `test -f "\${CLAUDE_PROJECT_DIR:-.}/paprika-loop/.revision" && exec ${HOOK} || true`, timeout: 5 }] }] } });
const BUILDER_PROMPT = (n: number, left: number, first: boolean, changed: boolean, flat = "", ends = "") => `This is session ${n} of a loop that builds the request in paprika-loop/PROMPT.md; about ${left} minutes of the loop are left${ends ? ` (it ends at ${ends} UTC)` : ""}, and this session does as many of the improvements as fit in it. First read paprika-loop/LATEST.md (the last builder's section and the last judge's verdict; PROGRESS.md holds every session's, for history) and run \`git log --oneline -5\`. ${first
  ? "Nothing is built yet: write the page whole and as impressive as you can make it from the request, risks welcome, then run and polish it with the tools."
  : "The latest \"Judge\" section's Next list is the judge's three next improvements; the tools show what each change did."}${changed
  ? " paprika-loop/PROMPT.md changed since the last session: LATEST.md shows the changed lines, and the Judge's Next list was written before them." : ""}${flat} Then append a section \`## Iteration ${n}\` to paprika-loop/PROGRESS.md with four short parts: Did, Saw (the look's numbers and fault lines), Next, Open. Write it while you still have room, then stop: no summary.`;
const JUDGE_PROMPT = (n: number) => `You judge session ${n}. Read paprika-loop/PROMPT.md and paprika-loop/LATEST.md. Open the build in Paprika. Follow your review instructions and give the next builder a verdict supported by what you verified. End with the required SCORE line.`;
const VERDICT_PROMPT = "Write your verdict from the evidence already collected. End with the required SCORE line. Leave a wholly unverified result unscored.";

function reviewHistory(cwd: string, iterations: Iteration[]): string {
  const last = iterations.findLast(it => it.score !== null && it.commit);
  if (!last?.commit || !/^[0-9a-f]{4,64}$/.test(last.commit)) return "";
  if (spawnSync("git", ["merge-base", "--is-ancestor", last.commit, "HEAD"], { cwd, stdio: "ignore" }).status !== 0) return "";
  const diff = spawnSync("git", ["diff", "--no-renames", "--name-only", last.commit, "HEAD", "--", ".", ":!paprika-loop"], { cwd, encoding: "utf8" });
  if (diff.status !== 0) return "";
  const files = diff.stdout.trim();
  return ` Previous full review on ${last.commit} in paprika-loop/judge-${last.n}.md. Changed paths since that review: ${files.length > 2400 ? "Change list incomplete. Recheck all criteria." : files.replaceAll("\n", ", ") || "(none)"}`;
}
const SCORE_LINE = /^[\s*_`]*SCORE:\**\s*(unverified|\d+(?:\.\d+)?)/m; // judges bolded it (**SCORE: 7.3**) or put it in backticks; a quoted `> SCORE:` is not theirs
const VERDICT_END = /^[\s*_`]*SCORE:\**\s*(?:unverified|\d+(?:\.\d+)?)(?:\s*\/\s*10)?[\s*_`.]*$/; // a verdict's last line is its score and nothing else
const EMPTY_TREE = (cwd: string) => spawnSync("git", ["hash-object", "-t", "tree", "--stdin"], { cwd, input: "", encoding: "utf8" }).stdout.trim();

// The handoff a session reads: PROGRESS.md reached 333-401 KB in the 24-hour scene loops, past Read's 256 KB limit (78 failed
// Reads), so after every session the driver cuts LATEST.md from it: the last builder's section, the last judge's, and the
// request-changed note until a judge follows it. A section ends at the next heading the loop writes, not at any heading, so
// a session's own sub-headings stay in it (a judge put its own `### Judge 19` inside its verdict in a scene loop).
function latestOf(progress: string, lessons = "") {
  const sections = progress.split(/^(?=## Iteration \d|### Judge \d|## The request changed)/m), last = (head: string) => sections.findLastIndex(s => s.startsWith(head));
  const builder = last("## Iteration"), judge = last("### Judge"), note = last("## The request changed");
  const keep = [builder, judge, note > judge ? note : -1].filter(i => i >= 0).sort((a, b) => a - b);
  return ["The last builder's section and the last judge's verdict; paprika-loop/PROGRESS.md holds every session's.", ...keep.map(i => sections[i]!.trim()),
    ...lessons.trim() ? [`## Lessons from earlier sessions\n\n${lessons.trim()}`] : []].join("\n\n") + "\n";
}
// What the loop learned, kept past the one verdict LATEST.md carries: a judge's `Lesson:` lines (two a verdict, 240
// characters each, a quoted `> Lesson:` is not its own) go in LESSONS.md under its session's number, the newest 20 kept,
// and LATEST.md ends with them.
const LESSON_LINE = /^[\s*_`-]*Lessons?:[\s*_`]*(\S.*)$/gm, LESSONS_KEPT = 20;
function lessonsWith(file: string, n: number, verdict: string) {
  const old = existsSync(file) ? lines(readFileSync(file, "utf8")).filter(l => l.startsWith("- ")) : [];
  const now = [...verdict.matchAll(LESSON_LINE)].slice(0, 2).map(m => `- (${n}) ${m[1]!.replace(/[*_`\s]+$/, "").slice(0, 240)}`);
  const all = [...old, ...now.filter(l => !old.some(o => o.slice(o.indexOf(") ")) === l.slice(l.indexOf(") "))))].slice(-LESSONS_KEPT);
  if (now.length) writeFileSync(file, all.join("\n") + "\n");
  return all.join("\n");
}
const lines = (s: string) => s.split("\n").map(l => l.trimEnd()).filter(Boolean);
/** What changed in the brief, as `+ line` for each non-blank line now in it that was not and `- line` for each gone, counted, so
    one of two equal lines removed is a change: "" when only blank lines or the order changed. */
function diffLines(was: string, now: string) {
  const left = lines(was), added: string[] = [];
  for (const l of lines(now)) { const i = left.indexOf(l); if (i >= 0) left.splice(i, 1); else added.push(l); }
  return [...added.map(l => `+ ${l}`), ...left.map(l => `- ${l}`)].join("\n");
}
// The same rule as swarm-policy.py, with no Python dependency in a standard solo loop.
export function compareScores(score: number | null, best: number, close = false) {
  return score !== null && best >= 0 && (score < best || (close && score - best <= 0.5));
}
const briefKey = (s: string) => createHash("sha1").update(lines(s).join("\n")).digest("hex").slice(0, 12);

/** A session prompt with its turn cap filled in: `{{turns}}` the cap, `{{early}}` two fifths of it (the page written by then),
 *  `{{write}}` seven tenths (a judge's verdict started by then). A prompt that named a fixed cap went stale when the cap
 *  changed: the scene prompts told builders capped at 40 turns they had 150. */
export function fillPrompt(text: string, turns: number): string {
  const at = (f: number) => String(Math.max(1, Math.round(turns * f)));
  return text.replaceAll("{{turns}}", String(turns)).replaceAll("{{early}}", at(0.4)).replaceAll("{{write}}", at(0.7));
}

/** Whether the person let the loop's builders search the web: a yes to the brief's web question (`Web study: yes` in its
 *  Sheets log) or `web` among the sources of LOOK.md's Assets line. Nothing else turns it on: the loop has no person to ask. */
export function webGranted(brief: string, look = ""): boolean {
  if (isEnterprise()) return false;
  if (/\bWeb study:\s*yes\b/i.test(brief)) return true;
  const assets = look.match(/^## Assets[ \t]*\n([^\n]*)/m)?.[1] ?? "";
  return /\bsources:[^\n]*\bweb\b/i.test(assets);
}

const sum = (usage: Record<string, any> = {}) => Object.values(usage).reduce((n: number, u: any) => n + (u.inputTokens ?? 0) + (u.outputTokens ?? 0) + (u.cacheReadInputTokens ?? 0) + (u.cacheCreationInputTokens ?? 0), 0);
const sumAgy = (u: any) => !u ? 0 : (u.input_tokens ?? 0) + (u.output_tokens ?? 0) + (u.thinking_tokens ?? 0) + (u.cache_read_tokens ?? 0);

/** Stages a real (non-symlinked) Antigravity plugin shim for `pluginDir` under `dest`: copies manifest & skills and points
    mcp_config.json and hooks.json at `pluginDir` directly (Antigravity's plugin scanner skips symlinked plugin dirs). */
function stageAgyPlugin(pluginDir: string, dest: string) {
  mkdirSync(join(dest, ".antigravity-plugin"), { recursive: true });
  const manifestSrc = existsSync(join(pluginDir, ".antigravity-plugin", "plugin.json"))
    ? join(pluginDir, ".antigravity-plugin", "plugin.json")
    : join(pluginDir, "plugin.json");
  if (existsSync(manifestSrc)) cpSync(manifestSrc, join(dest, ".antigravity-plugin", "plugin.json"));
  else writeFileSync(join(dest, ".antigravity-plugin", "plugin.json"), JSON.stringify({ name: "paprika3d", version: "0.0.0" }, null, 2) + "\n");
  if (existsSync(join(pluginDir, "skills", "paprika-make", "SKILL.md"))) cpSync(join(pluginDir, "skills"), join(dest, "skills"), { recursive: true });
  else if (existsSync(join(pluginDir, "skills.tar.gz"))) extractTarGz(join(pluginDir, "skills.tar.gz"), join(dest, "skills"));
  else if (existsSync(join(pluginDir, "skills"))) cpSync(join(pluginDir, "skills"), join(dest, "skills"), { recursive: true });
  const mcpSrc = join(pluginDir, "mcp_config.json");
  if (existsSync(mcpSrc)) {
    writeFileSync(join(dest, "mcp_config.json"), readFileSync(mcpSrc, "utf8").replaceAll("${PLUGIN_ROOT}", pluginDir));
  } else {
    const cli = existsSync(join(pluginDir, "src", "cli.js"))
      ? { command: "node", args: [join(pluginDir, "hooks", "start.js"), join(pluginDir, "src", "cli.js"), "serve"] }
      : { command: "bun", args: ["run", join(pluginDir, "src", "cli.ts"), "serve"] };
    writeFileSync(join(dest, "mcp_config.json"), JSON.stringify({ mcpServers: { paprika: cli } }, null, 2) + "\n");
  }
  const hooksSrc = join(pluginDir, "hooks.json");
  if (existsSync(hooksSrc)) writeFileSync(join(dest, "hooks.json"), readFileSync(hooksSrc, "utf8").replaceAll("./hooks/", `${pluginDir}/hooks/`));
}

/** Stages temporary Antigravity workspace hooks (brief revision delivery + publish/judge write guards) and optional plugin
    shim for one `agy` session, returning a cleanup callback run before `git add -A`. */
function stageAgySession(cwd: string, plugin: boolean, pluginDir: string | undefined, judge: boolean) {
  const agentsDir = join(cwd, ".agents"), pluginsDir = join(agentsDir, "plugins");
  const hadAgents = existsSync(agentsDir), hadPlugins = existsSync(pluginsDir);
  const hookDir = join(pluginsDir, "paprika-loop-hooks"), stagedPlugin = join(pluginsDir, "paprika3d");
  mkdirSync(hookDir, { recursive: true });
  let addedPlugin = false;
  if (plugin && pluginDir && !existsSync(stagedPlugin)) { stageAgyPlugin(pluginDir, stagedPlugin); addedPlugin = true; }
  const noPublish = `node -e 'const d=JSON.parse(require("fs").readFileSync(0,"utf8"));const t=d?.toolCall?.args?.ToolName;console.log(JSON.stringify(t==="publish"?{decision:"deny",reason:"unattended loop sessions never publish"}:{decision:"allow"}))'`;
  const preToolUse: object[] = [{ matcher: "call_mcp_tool", hooks: [{ type: "command", command: noPublish, timeout: 5 }] }];
  if (judge) preToolUse.push({ matcher: AGY_JUDGE_BLOCK, hooks: [{ type: "command", command: `printf '{"decision":"deny","reason":"judge sessions are read-only"}'`, timeout: 5 }] });
  writeFileSync(join(hookDir, "plugin.json"), JSON.stringify({ name: "paprika-loop-hooks", version: "0.0.1" }, null, 2) + "\n");
  writeFileSync(join(hookDir, "hooks.json"), JSON.stringify({
    "paprika-loop": {
      PreInvocation: [{ type: "command", command: `test -f '${join(cwd, "paprika-loop", ".revision")}' && exec ${HOOK} || echo '{}'`, timeout: 5 }],
      PreToolUse: preToolUse,
    },
  }, null, 2) + "\n");
  return () => {
    rmSync(hookDir, { recursive: true, force: true });
    if (addedPlugin) rmSync(stagedPlugin, { recursive: true, force: true });
    if (!hadPlugins && existsSync(pluginsDir) && !readdirSync(pluginsDir).length) rmSync(pluginsDir, { recursive: true, force: true });
    if (!hadAgents && existsSync(agentsDir) && !readdirSync(agentsDir).length) rmSync(agentsDir, { recursive: true, force: true });
  };
}

/** One `claude -p` or `agy -p` session, or with `resume` more of a saved one: its stream goes to `file`, its last reply text, totals and session id come back; `ok` is false when it ended with no result line,
    and `limit` is the result's text when the API refused it for a usage or rate limit (429), which every later session would hit too (#144).
    `scored` is the last reply that ended on a SCORE line: a hook's reminder made judges reply once more after their verdict ("My verdict above stands"), which as `text` lost the score. */
function session(o: Required<Pick<LoopOptions, "cwd" | "claude" | "agent">> & Pick<LoopOptions, "codex" | "model" | "reasoningEffort" | "pluginDir" | "builderPlugin" | "builderClaude" | "commandTemplate" | "exitMs"> & { codexApiAlias?: boolean; stopFile?: string; blindComparison?: boolean }, prompt: string, systemFile: string, turns: number, file: string, judge: boolean, killAt: number, resume?: string) {
  // A retry or interrupted process may already have written evidence at this path.
  // Keep the canonical name for the new attempt without truncating its predecessor.
  if (existsSync(file)) {
    let i = 1;
    while (existsSync(`${file}.attempt-${i}.jsonl`)) i++;
    renameSync(file, `${file}.attempt-${i}.jsonl`);
  }
  const plugin = judge || o.builderPlugin !== false, cmd = !judge && o.builderClaude || o.claude;
  const codex = o.agent === "codex";
  const agy = o.agent === "agy";
  // read fresh each session: the person may change PROMPT.md or LOOK.md while the loop runs
  const read = (f: string) => existsSync(f) ? readFileSync(f, "utf8") : "";
  const web = !judge && webGranted(read(join(o.cwd, "paprika-loop", "PROMPT.md")), read(join(o.cwd, "LOOK.md")));
  const system = read(systemFile), filled = fillPrompt(system, turns);
  if (filled !== system) { systemFile = join(o.cwd, "paprika-loop", `.system-${judge ? "judge" : "builder"}.md`); writeFileSync(systemFile, filled); }
  if (o.agent === "custom") {
    const adapter = resolveAdapter({ agent: "custom", command: cmd, commandTemplate: o.commandTemplate });
    return runAdapterCommand(adapter, {
      cwd: o.cwd,
      prompt,
      model: o.model,
      systemPromptFile: systemFile,
      systemPromptText: filled,
      turns,
      readOnly: judge,
      ...(judge && { env: { PAPRIKA3D_REVIEW_ONLY: "1" } }),
      allowWeb: web,
      plugin,
      pluginDir: o.pluginDir,
      resumeSessionId: resume,
      timeoutMs: Math.max(1000, killAt - Date.now()),
      command: cmd,
      commandTemplate: o.commandTemplate,
    }, { streamFile: file }).then(res => {
      const scored = res.text && VERDICT_END.test(res.text.trimEnd().split("\n").at(-1)!) ? res.text : null;
      const limit = res.rateLimited ? (res.rateLimitMessage ?? "rate limit") : null;
      return {
        ok: res.ok,
        text: res.text,
        scored,
        turns: res.turns,
        tokens: res.tokens,
        costUsd: typeof res.costUsd === "number" ? res.costUsd : 0,
        limit,
        retryableLimit: limit !== null && !isNonRetryableUsageLimit(limit),
        sessionId: res.sessionId,
      };
    });
  }
  const cleanup = agy ? stageAgySession(o.cwd, plugin, o.pluginDir, judge) : () => {};
  const agyPrompt = agy && !resume ? `${readFileSync(systemFile, "utf8").trim()}\n\n${judge ? "You are a read-only judge: do not edit files, run shell commands, or call publish.\n\n" : "Do not call publish.\n\n"}${prompt}` : prompt;
  const timeoutS = Math.max(30, Math.round((killAt - Date.now()) / 1000));
  const bundled = existsSync(join(ROOT, "src", "cli.js"));
  const serverArgs = bundled ? [join(ROOT, "src", "cli.js"), "serve"] : ["run", join(ROOT, "src", "cli.ts"), "serve"];
  const effort = judge && resume ? "low" : o.reasoningEffort;
  const cliBin = commandBin(o.claude);
  const args = codex ? [
    "exec", ...resume ? ["resume"] : [], "--json", "--ignore-user-config",
    ...o.blindComparison ? ["--skip-git-repo-check"] : [],
    "-c", 'approval_policy="never"', ...web ? [] : ["-c", 'web_search="disabled"'], "-c", `sandbox_mode="${judge ? "read-only" : "workspace-write"}"`,
    ...plugin ? [
      "-c", `mcp_servers.paprika={command="${bundled ? "node" : "bun"}",args=${JSON.stringify(serverArgs)},env_vars=${JSON.stringify([...CODEX_MCP_ENV_VARS])},tool_timeout_sec=180,default_tools_approval_mode="approve",disabled_tools=["publish"]}`,
    ] : ["-c", "mcp_servers.paprika.enabled=false"],
    ...effort ? ["-c", `model_reasoning_effort="${effort}"`] : [],
    ...o.model ? ["--model", o.model] : [], ...resume ? [resume] : [],
    `${filled}\n\n${prompt}\n\nThis session ends at ${new Date(killAt).toISOString().slice(11, 19)} UTC. ${resume ? "Write the verdict immediately using the evidence you already collected." : judge ? "Prioritize checks needed to score the brief, and finish the verdict before the cutoff." : "Wrap up edits and write the handoff before the cutoff."} ${o.blindComparison ? "Use each side's absolute path as cwd and the supplied request for both builds." : "Pass the project's absolute path as cwd to paprika tools. Re-read paprika-loop/PROMPT.md before each new improvement or before scoring, since the user may edit it during this session."} Do not publish.`,
  ] : agy
    ? ["-p", agyPrompt, "--output-format", "stream-json", "--dangerously-skip-permissions", "--print-timeout", `${timeoutS}s`,
      ...o.model ? ["--model", o.model] : [], ...!plugin ? ["--settings", AGY_NO_PLUGIN] : [], ...resume ? ["--resume", resume] : []]
    : ["-p", prompt, "--output-format", "stream-json", "--verbose", "--max-turns", String(turns), "--permission-mode", "acceptEdits", "--allowedTools", web ? `${ALLOWED},WebSearch,WebFetch` : ALLOWED,
      "--append-system-prompt-file", systemFile, "--disallowedTools", judge ? JUDGE_DISALLOWED : NO_PUBLISH, ...o.model ? ["--model", o.model] : [], "--settings", SETTINGS(plugin), ...plugin && o.pluginDir ? ["--plugin-dir", o.pluginDir] : [], ...resume ? ["--resume", resume] : []];
  const { CLAUDECODE, CLAUDE_CODE_ENTRYPOINT, ...env } = process.env; // the skill starts the loop from inside a session
  if (judge) env.PAPRIKA3D_REVIEW_ONLY = "1";
  if (process.env.PAPRIKA3D_CLOUD_CONNECTORS !== "0" && o.agent === "claude" && isEnterprise())
    Object.assign(env, claudeInference()?.env);
  if (codex && o.codexApiAlias) env.CODEX_API_KEY = envKey(env, "OPENAI_API_KEY")?.value;
  // a session past 40 turns outgrows its window unless it compacts early; the scene loops ran 150-turn builders at 30% (913
  // compactions), and the person's own setting wins
  if (turns > 40 && !env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE) env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE = "30";
  return new Promise<{ ok: boolean; text: string; scored: string | null; turns: number; tokens: number; costUsd: number; limit: string | null; retryableLimit: boolean; sessionId?: string }>(resolve => {
    const [bin, ...pre] = (codex ? [o.codex ?? (isCodexBin(cliBin) ? cliBin : "codex")] : cmd.split(" ").filter(Boolean)) as [string, ...string[]];
    const proc = spawn(bin, [...pre, ...args], { cwd: o.cwd, env, stdio: ["ignore", "pipe", "pipe"] }), out = createWriteStream(file);
    let buf = "", text = "", scored: string | null = null, result: any = null, err = "", done = false, exit: ReturnType<typeof setTimeout> | undefined, sessionId: string | undefined;
    let codexLimit: string | null = null, codexTurns = 0, codexTokens = 0;
    const agyText = new Map<number, string>(), agyResponses = new Set<number>();
    const noteText = (t: string) => {
      if (t) text = t;
      if (t && VERDICT_END.test(t.trimEnd().split("\n").at(-1)!)) scored = t; // a SCORE line quoted above the verdict's end is not one
    };
    const line = (l: string) => {
      let msg: any; try { msg = JSON.parse(l); } catch { return; }
      if (codex) {
        if (msg?.type === "thread.started") sessionId = msg.thread_id;
        if (msg?.type === "item.completed" && msg.item?.type === "agent_message") {
          msg = { type: "assistant", message: { content: [{ type: "text", text: msg.item.text }] } };
        } else if (msg?.type === "turn.completed") {
          codexLimit = null;
          codexTurns++;
          codexTokens += (msg.usage?.input_tokens ?? 0) + (msg.usage?.output_tokens ?? 0);
          msg = { type: "result", num_turns: codexTurns };
        } else if (msg?.type === "turn.failed" || msg?.type === "error") {
          const message = msg.error?.message ?? msg.message ?? "";
          if (isRateLimitError(message)) codexLimit = message;
          if (msg.type === "turn.failed") msg = { type: "result", num_turns: codexTurns + 1, is_error: true };
        }
      } else if (agy || msg?.event) {
        if (msg?.event === "init") sessionId ??= msg.conversation_id;
        if (msg?.event === "step_update" && msg.step_update?.step_type === "agent_response") {
          const idx = Number(msg.step_update.step_index ?? 0);
          if (typeof msg.step_update.text_delta === "string") agyText.set(idx, (agyText.get(idx) ?? "") + msg.step_update.text_delta);
          if (msg.step_update.state === "DONE") {
            agyResponses.add(idx);
            const t = (agyText.get(idx) ?? "").trim();
            if (t) noteText(t);
            if (agyResponses.size > turns) proc.kill("SIGTERM");
          }
        }
        if (msg?.event === "result" && msg.result) {
          result = msg.result;
          sessionId ??= msg.result.conversation_id;
          if (typeof msg.result.response === "string" && msg.result.response.trim()) noteText(msg.result.response);
          exit ??= setTimeout(() => proc.kill("SIGTERM"), o.exitMs ?? EXIT_MS);
        }
        return;
      }
      if (msg?.type === "system" && msg.subtype === "init") sessionId ??= msg.session_id;
      // the CLI's own limit message arrives as an assistant turn with `error` set: not the agent's reply
      if (msg?.type === "assistant" && !msg.parent_tool_use_id && !msg.error) {
        const t = (msg.message?.content ?? []).filter((b: any) => b.type === "text").map((b: any) => b.text).join("\n");
        noteText(t);
      }
      if (msg?.type === "result") { result = msg; exit ??= setTimeout(() => proc.kill("SIGTERM"), o.exitMs ?? EXIT_MS); }
    };
    proc.stdout.setEncoding("utf8").on("data", (chunk: string) => { if (done) return; out.write(chunk); buf += chunk; const parts = buf.split("\n"); buf = parts.pop()!; parts.forEach(line); });
    proc.stderr.on("data", (d: Buffer) => { err += d.toString(); });
    const stopPoll = o.stopFile && setInterval(() => { if (existsSync(o.stopFile!)) proc.kill("SIGTERM"); }, 500);
    const timer = setTimeout(() => proc.kill("SIGTERM"), Math.max(killAt - Date.now(), 1000));
    const finish = () => {
      if (done) return; done = true; if (stopPoll) clearInterval(stopPoll); clearTimeout(timer); clearTimeout(exit); if (buf) line(buf); out.end(); cleanup();
      if ((!result || codex && result.is_error) && err.trim()) console.error(`paprika-loop: ${err.trim().split("\n").at(-1)}`);
      if (agy) {
        const errMsg = String(result?.error ?? (result?.status === "ERROR" ? result?.response : "") ?? "");
        const limit = result?.status === "ERROR" && isRateLimitError(errMsg) ? (errMsg || "usage limit") : null;
        resolve({ ok: !!result, text, scored, turns: agyResponses.size || result?.num_turns || 0, tokens: sumAgy(result?.usage), costUsd: 0, limit, retryableLimit: limit !== null && !isNonRetryableUsageLimit(limit), sessionId });
        return;
      }
      const claudeLimit = result?.is_error && (result.api_error_status === 429 || isRateLimitError(String(result.result ?? ""))) ? String(result.result || "usage limit") : null;
      const limit = codex ? codexLimit : claudeLimit;
      const nonRetryable = limit !== null && (result?.api_error === "usage_limit_reached" || isNonRetryableUsageLimit(limit));
      resolve({ ok: !!result && (!codex || !result.is_error), text, scored, turns: result?.num_turns ?? 0, tokens: codex ? codexTokens : sum(result?.modelUsage), costUsd: result?.total_cost_usd ?? 0,
        limit, retryableLimit: limit !== null && !nonRetryable, sessionId });
    };
    // a child left running (the background server) can hold stdout open past the exit, so the result line is enough
    proc.on("exit", () => { if (result) finish(); });
    proc.on("error", error => { err += error.message; finish(); });
    proc.on("close", finish);
  });
}

/** The tag of the selected iteration. A game in a folder of a shared repo gets one of its own (`paprika-loop/<folder>/best`), so two games
    in one repo do not move each other's; at the repo's root it keeps the old name. */
export const bestTag = (cwd: string) => {
  const folder = spawnSync("git", ["rev-parse", "--show-prefix"], { cwd, encoding: "utf8" }).stdout.trim().replace(/\/$/, "").replace(/[^A-Za-z0-9._\/-]+/g, "-");
  return folder ? `paprika-loop/${folder}/best` : "paprika-loop/best";
};
const git = (cwd: string, ...args: string[]) => { const r = spawnSync("git", args, { cwd, encoding: "utf8" }); if (r.status !== 0) throw new Error(`git ${args[0]}: ${r.stderr.trim()}`); return r.stdout.trim(); };
const writeJson = (file: string, data: unknown) => { writeFileSync(`${file}.tmp`, JSON.stringify(data, null, 2) + "\n"); renameSync(`${file}.tmp`, file); };

type LoopBilling = { text: string; codexAlias?: boolean };
export function loopBilling(agent: AgentKind, useApi: boolean, env: Env = process.env, home = homedir()): LoopBilling {
  if (process.env.PAPRIKA3D_CLOUD_CONNECTORS !== "0" && agent === "claude" && isEnterprise(env)) {
    const provider = claudeInference(env)?.provider;
    if (provider === "bedrock" || provider === "vertex")
      return { text: `Agent billing (claude): provider API via ${provider === "bedrock" ? "Amazon Bedrock" : "Google Vertex AI"}.` };
  }
  const setup: Record<AgentKind, string> = {
    claude: "ANTHROPIC_API_KEY",
    codex: "CODEX_API_KEY or OPENAI_API_KEY",
    agy: 'GEMINI_API_KEY and "modelProvider": "gemini" in ~/.gemini/antigravity-cli/settings.json',
    custom: "provider API key configured for the custom agent command",
  };
  const fail = () => { throw new Error(missingKey(agent, setup[agent])); };
  let apiName: string | undefined, codexAlias = false;
  if (agent === "agy") {
    let provider: unknown;
    try { provider = JSON.parse(readFileSync(join(home, ".gemini", "antigravity-cli", "settings.json"), "utf8"))?.modelProvider; }
    catch { /* Antigravity owns its settings; an explicit API run still requires the documented setting. */ }
    if (provider === "gemini") {
      apiName = envKey(env, "GEMINI_API_KEY")?.name;
      if (!apiName) fail();
    }
  } else if (agent === "codex") {
    apiName = envKey(env, "CODEX_API_KEY", ...useApi ? ["OPENAI_API_KEY"] : [])?.name;
    codexAlias = apiName === "OPENAI_API_KEY";
  } else if (agent === "claude") apiName = envKey(env, "ANTHROPIC_API_KEY")?.name;
  if (!apiName && useApi) fail();
  return { text: apiName ? `Agent billing (${agent}): provider API via ${apiName}.`
    : `Agent billing (${agent}): managed by the CLI's sign-in or configuration; billing type not verified.`,
    codexAlias };
}

/** Runs the loop until the time is up (or two sessions in a row crash, or one hits a usage limit, or with idleStop two in a row change nothing) and returns what it made. */
export async function loop(opts: LoopOptions): Promise<LoopResult> {
  const adaptive = opts.plateauRecovery || opts.blindAb ? await import("./loop-policy.ts") : null;
  if (adaptive) {
    if (isEnterprise() || opts.twoD) throw Error("adaptive review requires a public 3D loop");
    for (const limit of [opts.repeatFindingThreshold,opts.failedFixThreshold,opts.reassessThreshold]) {
      if (limit !== undefined && (!Number.isSafeInteger(limit) || limit < 1)) throw Error("recovery thresholds must be positive integers");
    }
    if (opts.maxReassessments !== undefined && ![0,1].includes(opts.maxReassessments)) throw Error("solo supports at most one reassessment");
    adaptive.policy({});
  }
  const agent = resolveAgent(opts);
  if (process.env.PAPRIKA3D_CLOUD_CONNECTORS !== "0" && agent === "claude" && isEnterprise())
    opts = { ...opts, model: claudeCloudModel(claudeInference()?.provider, opts.model) };
  const billing = loopBilling(agent, opts.billing === "api");
  console.log(`paprika-loop: ${billing.text}`);
  const loopSkill = opts.twoD ? "paprika-loop-2d" : "paprika-loop";
  let prompts = join(ROOT, "skills", loopSkill);
  if (!existsSync(join(prompts, "builder.md")) && existsSync(join(ROOT, "skills.tar.gz"))) {
    const unpackedPrompts = join(opts.cwd, "paprika-loop", ".prompts");
    extractTarGz(join(ROOT, "skills.tar.gz"), unpackedPrompts, rel => rel.startsWith(`${loopSkill}/`));
    prompts = join(unpackedPrompts, loopSkill);
  }
  const o = { builderTurns: 150, judgeTurns: 20, claude: agent === "agy" ? "agy" : "claude", idleStop: false, builderPrompt: join(prompts, "builder.md"), judgePrompt: join(prompts, "judge.md"),
    pluginDir: ROOT.includes(`${sep}plugins${sep}cache${sep}`) ? undefined : ROOT, ...opts, agent, codexApiAlias: billing.codexAlias, stopFile: adaptive ? join(opts.cwd,"paprika-loop","STOP") : undefined };
  const minIteration = o.minIterationMinutes ?? (agent === "codex" ? 1 : o.builderTurns > 40 ? 15 : 5);
  const dir = join(o.cwd, "paprika-loop"), progress = join(dir, "PROGRESS.md"), status = join(dir, "loop.json"), promptFile = join(dir, "PROMPT.md");
  const lessons = join(dir, "LESSONS.md");
  const handoff = (n = 0, verdict = "") => writeFileSync(join(dir, "LATEST.md"), latestOf(readFileSync(progress, "utf8"), lessonsWith(lessons, n, verdict)));
  const criteria = () => {
    const judge = existsSync(o.judgePrompt) ? readFileSync(o.judgePrompt, "utf8") : "";
    return judge.split("## Review criteria\n")[1]?.split("## Loop response")[0]?.trim() ?? judge;
  };
  const basis = (request: string) => briefKey(request + "\n\0\n" + criteria());
  const brief = () => existsSync(promptFile) ? readFileSync(promptFile, "utf8") : ""; // the person's file: deleted, every line is gone
  mkdirSync(dir, { recursive: true });
  const ignore = join(dir, ".gitignore"), ignored = existsSync(ignore) ? readFileSync(ignore, "utf8") : "*.jsonl\n";
  // .revision*: the hook's taken copy too, should it die holding one; .system-*: the session prompts with their caps filled in
  const more = [".revision*", ".system-*", ".prompts/"].filter(l => !new RegExp(`^${l.replace(/[.*]/g, c => c === "*" ? "\\*" : "\\.")}$`, "m").test(ignored));
  if (more.length) writeFileSync(ignore, `${ignored.trimEnd()}\n${more.join("\n")}\n`);
  // a second run in the folder goes on from the last one's loop.json (#147): numbers follow on, so no stream or judge file is overwritten
  // and its first builder is not told nothing is built
  const before: { iterations?: Iteration[]; best?: LoopResult["best"]; brief?: string } = existsSync(status) ? JSON.parse(readFileSync(status, "utf8")) : {};
  // The run's request is PROMPT.md from here on. What changed since the brief the last session started with (the person's edit
  // between runs, a new --prompt, or one made while a session ran) is a note before the next builder: 35 iterations followed a
  // stale brief when a second run kept the old PROMPT.md (#128). A loop.json from before `brief` was kept compares the old file.
  const previous = existsSync(promptFile) ? readFileSync(promptFile, "utf8") : null;
  if (previous?.trim() !== o.prompt.trim()) writeFileSync(promptFile, o.prompt.trim() + "\n");
  if (!existsSync(progress)) writeFileSync(progress, `# Progress\n\nThe request is in PROMPT.md. Each session of the loop appends one section here: a builder's \`## Iteration n\` (Did, Saw, Next, Open) and the judge's \`### Judge n\` (its scores, Next). LATEST.md holds the last of each, rewritten by the loop after every session; the next builder reads the latest Judge's Next there first.\n`);
  handoff(); // a second run's first builder gets the last sections
  // A change the person makes to PROMPT.md while a session runs goes to .revision within a second, as the lines added and removed
  // against what that session has seen: PROMPT.md at its start, or at the last revision the hook handed it (and deleted). A new
  // session reads PROMPT.md itself, so .revision goes at every session start; a change between sessions is a PROGRESS.md note.
  const revision = join(dir, ".revision");
  let lastPrompt = before.brief ?? previous ?? brief(), seen = "", written: string | null = null;
  const fresh = () => { rmSync(revision, { force: true }); seen = brief(); written = null; };
  watchFile(promptFile, { interval: 1000 }, () => {
    const now = brief();
    if (written !== null && !existsSync(revision)) seen = written; // the hook handed the last one over
    const changes = diffLines(seen, now);
    if (!changes) { rmSync(revision, { force: true }); written = null; return; } // back to what the session has
    writeFileSync(revision, `paprika-loop/PROMPT.md changed while this session runs; what changed is what the person wants next:\n${changes}\n`);
    written = now;
  }).unref(); // a loop that throws must not be kept alive by its watcher
  if (spawnSync("git", ["rev-parse", "--is-inside-work-tree"], { cwd: o.cwd, stdio: "ignore" }).status !== 0) git(o.cwd, "init", "-q");
  const start = Date.now(), deadline = start + o.minutes * 60_000;
  const { initialJudgeReserveMs, minJudgeReserveMs, maxJudgeReserveMs, verdictMs, minBuildMs } = codexBudgets(o);
  // Give a long task the remaining run window. Only hold back time for a review.
  let judgeReserve = initialJudgeReserveMs;
  const sessionDeadline = (judge: boolean) => {
    if (judge) return deadline;
    const remaining = Math.max(0, deadline - Date.now());
    return deadline - Math.min(judgeReserve, Math.floor(remaining * 0.4));
  };
  const iterations: Iteration[] = before.iterations ?? [], earlier = iterations.length;
  let best: LoopResult["best"] = before.best ?? null, stale = 0, crashes = 0, stopped = "", briefFrom = 0, midLimitRetries = 0;
  // Older runs only stored the prompt hash. Retain the selection for an unchanged prompt.
  if (best?.brief === briefKey(brief())) best.brief = basis(brief());
  const maxRateLimitRetries = Math.max(0, o.maxRateLimitRetries ?? 3);
  const rateLimitBaseMs = o.rateLimitBaseMs ?? 2_000;
  const rateLimitMaxMs = o.rateLimitMaxMs ?? 60_000;
  const sleep = o.sleep ?? ((ms: number) => new Promise<void>(r => setTimeout(r, ms)));
  const sessionWithBackoff = async (
    promptText: string,
    systemFile: string,
    turns: number,
    streamFile: string,
    judge: boolean,
    getDeadline: () => number,
    resume?: string,
  ) => {
    let attempt = 0, retryTokens = 0, retryCost = 0, retryTurns = 0;
    while (true) {
      const guidance = !judge && process.env.PAPRIKA3D_DESIGN_MEMORY === "1"
        ? await (await import("./design-memory.ts")).builderDefaults(o.cwd, true) : undefined;
      const res = await session(o, promptText + (guidance?.hint ?? ""), systemFile, turns, guidance?.stream ?? streamFile, judge, getDeadline(), resume)
        .finally(() => guidance?.close());
      if (guidance) res.text = guidance.redact(res.text);
      if (adaptive) { res.tokens += retryTokens; res.costUsd += retryCost; res.turns += retryTurns; }
      if (!res.limit || !res.retryableLimit || (!judge && res.turns > 1) || attempt >= maxRateLimitRetries) return res;
      const waitMs = computeRateLimitBackoffMs(attempt, rateLimitBaseMs, rateLimitMaxMs);
      if (Date.now() + waitMs >= deadline) return res;
      retryTokens = res.tokens; retryCost = res.costUsd; retryTurns = res.turns;
      attempt++;
      await sleep(waitMs);
      if (o.stopFile && existsSync(o.stopFile)) return res;
    }
  };
  if (best && spawnSync("git", ["cat-file", "-e", `${best.commit}^{commit}`], { cwd: o.cwd }).status !== 0) { best = null; spawnSync("git", ["tag", "-d", bestTag(o.cwd)], { cwd: o.cwd, stdio: "ignore" }); } // the history was rewritten since
  const save = () => writeJson(status, { deadline: new Date(deadline).toISOString(), minutes: o.minutes, model: o.model ?? null, iterations, best, brief: lastPrompt });
  save();
  const evidence = !existsSync(join(dir,"STOP")) && process.env.PAPRIKA3D_VERIFIED_ISSUES === "1"
    ? await (await import("./loop-evidence.ts")).assignment(o.cwd, o.minutes).catch(error => { unwatchFile(promptFile); throw error; }) : undefined;
  const firstN = (iterations.at(-1)?.n ?? 0) + 1; // a run always gets one session, however short
  try {
  for (let n = firstN; Date.now() < deadline && (n === firstN || (deadline - Date.now()) / 60_000 >= minIteration); n++) {
    if (adaptive && existsSync(join(dir,"STOP"))) { stopped = "STOP"; break; }
    const t0 = Date.now(), left = Math.round((deadline - t0) / 60_000);
    if (o.agent === "codex" && n !== firstN && deadline - t0 < judgeReserve + minBuildMs) break;
    // what the builder's work is diffed against: builders that ran `git commit` themselves left an empty index and read as "changed nothing"
    const head0 = spawnSync("git", ["rev-parse", "-q", "--verify", "HEAD"], { cwd: o.cwd, encoding: "utf8" }).stdout.trim() || EMPTY_TREE(o.cwd);
    // the brief changed since the last session started: the note reaches this builder and, in LATEST.md until a judge follows it, this iteration's judge
    const now = brief(), changes = diffLines(lastPrompt, now);
    lastPrompt = now;
    if (changes) { writeFileSync(progress, readFileSync(progress, "utf8").trimEnd() + `\n\n## The request changed\n\npaprika-loop/PROMPT.md changed before session ${n}; the Next lists above were written before it. Changed lines:\n${changes}\n`); handoff(); }
    const goal = basis(now);
    if (changes || (iterations.at(-1)?.goal && iterations.at(-1)?.goal !== goal)) briefFrom = iterations.length;
    // the same score from three judges in a row, for this brief: said as a fact, and the loop runs on to its time;
    // the 2026-10-28 demo's iterations 27 to 30 all scored 8.6, about $4 that moved nothing
    const last3 = iterations.slice(briefFrom).filter(i => i.score !== null && i.decision !== "incomplete").slice(-3);
    const flat = last3.length === 3 && last3.every(i => i.score === last3[0]!.score)
      ? ` The last three judges (iterations ${last3[0]!.n} to ${last3[2]!.n}) each scored ${last3[0]!.score}: what those sessions changed did not move the score.` : "";
    fresh();
    // Only reuse a checkpoint on the same game, with the same review criteria.
    const prior = iterations.at(-1);
    const reviewOnly = n === firstN && prior?.pendingReview && prior.goal === goal &&
      !!prior.commit && /^[0-9a-f]{4,64}$/.test(prior.commit) && head0.startsWith(prior.commit) &&
      !git(o.cwd, "status", "--porcelain", "--", ".", ":!paprika-loop");
    const recovery = !reviewOnly && adaptive && o.plateauRecovery ? adaptive.policy({ ...adaptive.history(iterations.filter(it => it.goal === goal)), repeatAt:o.repeatFindingThreshold,failAt:o.failedFixThreshold,reassess:o.reassessThreshold,limit:o.maxReassessments, remaining: deadline - Date.now() }) : undefined;
    if (recovery === "stop") break;
    // Two independent, serial attempts get the same clean starting revision. A failed or
    // incomplete comparison cannot promote a revision. The user's checkout stays untouched.
    if (adaptive && best && best.brief === goal && recovery === "diagnose" && deadline - Date.now() > 180000) {
      const baseline = best.commit;
      const it: Iteration = { n, recovery, goal, finding: iterations.at(-1)?.finding, turns:0,tokens:0,costUsd:0,
        minutes:0,commit:null,score:null,judgeTurns:0,judgeTokens:0,experiments:[] };
      iterations.push(it);
      const stop = () => !!stopped || Date.now() >= deadline || existsSync(join(dir,"STOP")) || basis(brief()) !== goal;
      const note = readFileSync(progress,"utf8").split("### Judge ").at(-1)?.slice(-1400) ?? "";
      let previous = "";
      for (const i of [1,2]) {
        if (stop() || deadline-Date.now()<60000) break;
        const attempt: NonNullable<Iteration["experiments"]>[number] = { base:baseline, verdict:"incomplete" };
        it.experiments!.push(attempt);
        save();
        const file = (role:string)=>join(dir,"experiment-"+n+"-"+i+"-"+role+".jsonl");
        try {
          const candidate=await adaptive.alternative(o.cwd,baseline,"paprika-loop/attempt-"+n+"-"+i,async cwd=>{
            const system=join(cwd,"paprika-loop","experiment.md");
            writeFileSync(system,"Diagnose the issue from fresh gameplay. Test one change. Preserve the tests. Do not publish or commit.");
            const builder=await session({...o,cwd},now+"\nIssue to investigate:\n"+note+
              (previous ? "\nTest a different explanation from this prior attempt:\n"+previous : ""),system,o.builderTurns,file("builder"),false,
              Date.now()+Math.floor((deadline-Date.now())/(i===1?5:3)));
            it.tokens+=builder.tokens; it.turns+=builder.turns; it.costUsd+=builder.costUsd;
            previous=builder.text.slice(-800);
            if(builder.limit) stopped=builder.limit;
            return builder.ok && !stop();
          },stop);
          if(!candidate || stop()) continue;
          attempt.commit=candidate;
          const score=await (await import("./diagnose.ts")).withBase(o.cwd,candidate,async cwd=>{
            mkdirSync(join(cwd,"paprika-loop"),{recursive:true});
            writeFileSync(join(cwd,"paprika-loop","PROMPT.md"),now);
            const result=await session({...o,cwd},"Review this candidate against the request using your evidence rules.\n"+now,
              o.judgePrompt,o.judgeTurns,file("judge"),true,Math.min(deadline,sessionDeadline(true)));
            it.judgeTokens+=result.tokens;it.judgeTurns+=result.turns;it.costUsd+=result.costUsd;
            if(result.limit) stopped=result.limit;
            return result.ok ? Number([...(result.scored??result.text).matchAll(new RegExp(SCORE_LINE,"gm"))].at(-1)?.[1]) : NaN;
          });
          if(!(score>0 && score<=10) || stop()) continue;
          attempt.score=score;
          if(o.blindAb || compareScores(score, best.score)) {
            await adaptive.blindPair(o.cwd,best.commit,candidate,async(cwd,system,side)=>{
              if(stop())return;
              const result=await session({...o,cwd,blindComparison:true},now + "\n" + criteria(),system,o.judgeTurns,file("blind"),true,Math.min(deadline,sessionDeadline(true)));
              it.judgeTokens+=result.tokens;it.judgeTurns+=result.turns;it.costUsd+=result.costUsd;
              if(result.limit)stopped=result.limit;
              if(result.ok && !stop()) attempt.verdict=adaptive.blindVerdict(result.text,side);
            });
          } else attempt.verdict=score>best.score?"candidate":"baseline";
          if((attempt.verdict==="candidate" || attempt.verdict==="tie") && !stop()) {
            git(o.cwd,"tag","-f",bestTag(o.cwd),candidate);
            best={n,commit:candidate,score,brief:goal};
            it.score=score;it.commit=candidate;it.decision=attempt.verdict;
          }
        } catch { console.error("paprika-loop: incomplete isolated attempt, retaining the last verified revision"); }
        finally {it.minutes=Math.round((Date.now()-t0)/6000)/10; save();}
      }
      if(stopped) break;
      continue;
    }
    const advice = recovery ? adaptive!.recoveryHint(recovery) : "";
    const buildEnd = sessionDeadline(false);
    const b = reviewOnly ? { ok: true, turns: 0, tokens: 0, costUsd: 0, limit: null, retryableLimit: false,
      text: `Reviewing the saved build from iteration ${prior.n} (${prior.commit}).` }
      : await sessionWithBackoff(BUILDER_PROMPT(n, left, iterations.length === 0, !!changes, flat, new Date(buildEnd).toISOString().slice(11, 16)) + (advice ? "\n" + advice : "") + (evidence?.hint ?? ""), o.builderPrompt, o.builderTurns, join(dir, `stream-${n}.jsonl`), false, () => buildEnd);
    const stopRequested = adaptive && existsSync(join(dir, "STOP"));
    crashes = b.ok ? 0 : crashes + 1;
    // A refusal normally has no edits (#144). Some CLIs report zero turns
    // even after writing files, so check the game before skipping the save.
    if (b.limit && b.turns <= 1 && !git(o.cwd, "status", "--porcelain", "--", ".", ":!paprika-loop") &&
        spawnSync("git", ["diff", "--quiet", head0, "--", ".", ":!paprika-loop"], { cwd: o.cwd }).status === 0) {
      stopped = b.limit; break;
    }
    if (!b.limit) midLimitRetries = 0;
    // the handoff is the builder's to write; a builder that stopped without it leaves its last reply under the heading
    if (!new RegExp(`^## Iteration ${n}\\b`, "m").test(readFileSync(progress, "utf8"))) writeFileSync(progress, readFileSync(progress, "utf8").trimEnd() + `\n\n## Iteration ${n}\n\n${b.text.trim() || "(no reply)"}\n`);
    handoff();
    // a builder's `bun add three` left 1,274 files in the first dry run's first commit; no trailing slash, so a symlinked node_modules matches too
    if (existsSync(join(o.cwd, "node_modules")) && spawnSync("git", ["check-ignore", "-q", "node_modules"], { cwd: o.cwd }).status !== 0) writeFileSync(join(o.cwd, ".gitignore"), (existsSync(join(o.cwd, ".gitignore")) ? readFileSync(join(o.cwd, ".gitignore"), "utf8").trimEnd() + "\n" : "") + "node_modules\n");
    // a builder that committed node_modules before the line above existed: untracked again, or it rides along in every commit
    if (spawnSync("git", ["ls-files", "--error-unmatch", "node_modules"], { cwd: o.cwd, stdio: "ignore" }).status === 0) git(o.cwd, "rm", "-r", "-q", "--cached", "node_modules");
    git(o.cwd, "add", "-A", "--", "."); // only this folder: in a shared repo the other games' changes stay unstaged
    // the page changed, not only the notes (the driver itself writes under paprika-loop/): what the judge and the stale count go by
    const changed = reviewOnly || spawnSync("git", ["diff", "--cached", "--quiet", head0, "--", ".", ":!paprika-loop"], { cwd: o.cwd }).status === 1;
    if (spawnSync("git", ["diff", "--cached", "--quiet", "--", "."], { cwd: o.cwd }).status === 1) git(o.cwd, "commit", "-qm", `paprika-loop ${n}: ${(b.text.split("\n").find(l => l.trim()) ?? "iteration").trim().slice(0, 72)}`);
    const commit = reviewOnly ? prior.commit : changed ? git(o.cwd, "rev-parse", "--short", "HEAD") : null;
    const it: Iteration = { recovery, goal, n, turns: b.turns, tokens: b.tokens, costUsd: b.costUsd, minutes: 0, commit, score: null, judgeTurns: 0, judgeTokens: 0 };
    // Persist the build before any exit path or paid review. A missing terminal
    // event doesn't imply that the agent left the working tree untouched.
    if (reviewOnly) delete prior.pendingReview;
    if (commit) it.pendingReview = true;
    it.minutes = Math.round((Date.now() - t0) / 6_000) / 10;
    iterations.push(it);
    save();
    if (stopRequested) { stopped = "STOP"; break; }
    if (crashes > 1) {
      console.error("paprika-loop: two builders exited without results; saved their work");
      break;
    }
    if (b.limit) {
      if (b.retryableLimit && midLimitRetries < maxRateLimitRetries) {
        const waitMs = computeRateLimitBackoffMs(midLimitRetries, rateLimitBaseMs, rateLimitMaxMs);
        if (Date.now() + waitMs < deadline) {
          midLimitRetries++;
          it.minutes = Math.round((Date.now() - t0) / 6_000) / 10;
          save();
          await sleep(waitMs);
          continue;
        }
      }
      stopped = b.limit; it.minutes = Math.round((Date.now() - t0) / 6_000) / 10; save(); break;
    }
    if (!changed && ++stale > 1 && o.idleStop) { it.minutes = Math.round((Date.now() - t0) / 6_000) / 10; save(); console.error("paprika-loop: two sessions in a row changed nothing; stopping"); break; }
    if (changed) {
      if (Date.now() >= deadline) break;
      stale = 0;
      fresh();
      const request = brief();
      const judged = basis(request); // the brief this judge scores against
      const judgeStarted = Date.now(), judgeDeadline = sessionDeadline(true);
      const inspectionDeadline = judgeDeadline - judgeStarted >= verdictMs * 3
        ? judgeDeadline - verdictMs : judgeDeadline;
      const history = judged === goal ? reviewHistory(o.cwd, iterations.slice(briefFrom)) : "";
      let j = await sessionWithBackoff(JUDGE_PROMPT(n) + history, o.judgePrompt, o.judgeTurns, join(dir, `judge-stream-${n}.jsonl`), true, () => inspectionDeadline);
      // a judge that used every turn mid-investigation wrote no SCORE (both judges of a big page, #123): the session resumed once, two turns, for its verdict.
      // A resumed session's tokens and cost are the whole session's so far, its turns only its own
      const canFinish = Date.now() < judgeDeadline && !(o.stopFile && existsSync(o.stopFile));
      if (canFinish && !j.limit && j.sessionId && !j.scored) {
        fresh();
        const more = await session(o, VERDICT_PROMPT, o.judgePrompt, 2, join(dir, `judge-stream-${n}-verdict.jsonl`), true, judgeDeadline, j.sessionId);
        // a resume killed at the deadline before its result line has text and zero totals: the judge's own stay
        // a resume that only says the verdict stands leaves the judge's own text when that has a score
        const keep = !more.scored && SCORE_LINE.test(j.text) ? { text: j.text } : {};
        const partial = j.text.trim() && !keep.text ? j.text.trim() + "\n\n" : "";
        j = { ...more, turns: j.turns + more.turns,
          tokens: !more.ok ? j.tokens : o.agent === "codex" ? j.tokens + more.tokens : more.tokens,
          costUsd: more.ok ? more.costUsd : j.costUsd,
          text: partial + more.text, scored: more.scored ? partial + more.scored : null, ...keep };
      }
      judgeReserve = Math.min(maxJudgeReserveMs, Math.max(minJudgeReserveMs, Date.now() - judgeStarted + verdictMs));
      const interrupted = !j.ok && !j.scored;
      const verdict = (j.scored ?? j.text).replace(/^#+\s*Judge[^\n]*\n/, "").trim(); // the heading is the driver's; judges wrote their own too
      if (adaptive) it.finding = adaptive.finding(verdict);
      writeFileSync(join(dir, `judge-${n}.md`), verdict + "\n");
      writeFileSync(progress, readFileSync(progress, "utf8").trimEnd() + `\n\n### Judge ${n}\n\n${verdict || "(no reply)"}\n`);
      handoff(n, verdict);
      it.judgeTurns = j.turns; it.judgeTokens = j.tokens; it.costUsd += j.costUsd;
      if (j.limit || interrupted || (o.stopFile && existsSync(o.stopFile))) {
        it.decision = "incomplete";
        stopped = j.limit || (interrupted ? "interrupted" : "STOP");
        it.minutes = Math.round((Date.now() - t0) / 6_000) / 10;
        save();
        break;
      }
      delete it.pendingReview;
      it.score = Number([...verdict.matchAll(new RegExp(SCORE_LINE, "gm"))].at(-1)?.[1] ?? NaN) || null; // its own, not one it quoted
      // a score for another brief does not compare: the first one for a changed brief is the best until one beats it
      if (basis(brief()) !== judged) { it.decision = "incomplete"; it.score = null; }
      if (!it.decision && best && best.brief === judged && commit && it.score !== null &&
          compareScores(it.score, best.score, o.blindAb)) {
        it.decision = "incomplete";
        if (!existsSync(join(dir,"STOP")) && deadline - Date.now() > 30000 && basis(brief()) === judged) {
          try {
            const { blindPair, blindVerdict } = adaptive ?? await import("./loop-policy.ts");
            await blindPair(o.cwd, best.commit, commit, async (cwd, file, candidate) => {
              if (Date.now() >= deadline || existsSync(join(dir,"STOP"))) return;
              const comparison = await session({ ...o, cwd, blindComparison: true, stopFile: join(dir, "STOP") },
                "Play A and B against this request using matched controls.\n" + request + "\n" + criteria(),
                file, o.judgeTurns, join(dir,"blind-" + n + ".jsonl"), true, Math.min(deadline,sessionDeadline(true)));
              it.judgeTurns += comparison.turns; it.judgeTokens += comparison.tokens; it.costUsd += comparison.costUsd;
              if (comparison.limit) stopped = comparison.limit;
              if (comparison.ok && !comparison.limit && basis(brief()) === judged && Date.now() < deadline && !existsSync(join(dir,"STOP")))
                it.decision = blindVerdict(comparison.text, candidate);
            });
          } catch { console.error("paprika-loop: blind comparison incomplete, previous best retained"); }
        }
      }
      const select = it.decision ? it.decision === "candidate" || it.decision === "tie"
        : !best || best.brief !== judged || (it.score !== null && it.score > best.score);
      if (it.score !== null && select) {
        best = { n, commit: commit!, score: it.score, brief: judged };
        git(o.cwd, "tag", "-f", bestTag(o.cwd), commit!);
      }
      git(o.cwd, "add", "-A", "--", "."); if (spawnSync("git", ["diff", "--cached", "--quiet", "--", "."], { cwd: o.cwd }).status === 1) git(o.cwd, "commit", "-qm", `paprika-loop ${n}: judge`);
    }
    it.minutes = Math.round((Date.now() - t0) / 6_000) / 10;
    save();
    if (stopped) break;
  }
  } catch (error) {
    unwatchFile(promptFile);
    await evidence?.finish();
    throw error;
  }
  unwatchFile(promptFile); rmSync(revision, { force: true }); // every break lands here; a watcher left on would keep the process alive
  await evidence?.finish(!stopped && !existsSync(join(dir,"STOP")) && best && best.n >= firstN && best.brief === basis(brief()) ? best.commit : undefined);
  const run = iterations.slice(earlier), cost = run.reduce((s, i) => s + i.costUsd, 0), latest = iterations.findLast(i => i.commit)?.commit;
  const text = [`# paprika-loop report`, "", billing.text, "", `${run.length} iteration${run.length === 1 ? "" : "s"} in ${Math.round((Date.now() - start) / 60_000)} minutes${o.agent === "codex" ? "." : `, $${cost.toFixed(2)}.`}`, "",
    "| n | min | turns | tokens | commit | score |", "|---|---|---|---|---|---|", ...run.map(i => `| ${i.n} | ${i.minutes} | ${i.turns} | ${i.tokens} | ${i.commit ?? "none"} | ${i.score ?? "-"} |`), "",
    best ? `Best: iteration ${best.n} at ${best.commit} (score ${best.score}), tagged ${bestTag(o.cwd)}${latest && latest !== best.commit ? `; the latest is ${latest}. \`git checkout ${bestTag(o.cwd)}\` shows the best one` : ""}.` : "No iteration was scored.",
    ...iterations.at(-1)?.pendingReview ? [`Saved ${iterations.at(-1)!.commit} for review. The next run on this unchanged build and brief reviews it first.`] : [],
    ...stopped === "STOP" ? ["Stopped by request."] : stopped && stopped !== "interrupted" ? [`Stopped early: the API refused a session for a usage limit ("${stopped}").`] : [],
    "The agents' notes are in paprika-loop/PROGRESS.md."].join("\n");
  if (stopped && stopped !== "interrupted") console.error(stopped === "STOP" ? "paprika-loop: stopped by request" : `paprika-loop: stopped, usage limit: ${stopped}`);
  writeFileSync(join(dir, "REPORT.md"), text + "\n");
  return { iterations, best, text };
}
