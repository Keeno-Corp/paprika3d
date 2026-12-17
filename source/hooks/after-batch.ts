// After-edit hook (PostToolBatch, asyncRewake): once per batch of tool calls that edited files, rerun the project's
// saved checks (game-tests.json, from `interact`'s `save`), or its game contract when started with `--contract`, and tell
// the agent only when the set of failing checks changed (new failures or fixes), naming them, so silence means "same as
// the last report". Without `--contract` the running server also rechecks the page's fault lines (`Lighting:`,
// `Surfaces:`) on the freshly reloaded page, in any project `open` has run (its paprika3d/state.json), saved checks or
// not, and the hook names the lines that closed or opened since the last look or recheck, again only when one did: a
// fresh install that never saved a check gets the recheck too, on a page this session opened (another session's page
// is not reloaded from here). A batch counts when it edited a file or ran a shell command (which may have written
// one). Before the first `open` call (state.json has no url or command) it runs no check and records nothing.
// Sources the last check already saw (one fingerprint, the same that counts iterations) exit at once. A project with
// nothing to rerun (no saved checks, and no server running this session's page) gets one factual line per session, after
// the first write of a page or script that loads three.js, by an edit or by a shell command (a page under the session's
// folder changed since the session began, which the command or the script it runs names), when this session has not opened it: with the tools installed and no line at
// all, Sonnet opened its page in 0 of 6 runs. It states what the
// tools show and asks for nothing: the old cadence of look reminders (every 10k-100k characters, "stop writing new
// parts") made agents grow a small first draft instead of building the whole page (a playtest and the Door Dash
// post-mortem, 2026-10-20). The check goes through the running MCP server's control socket when there is one, so Chrome
// keeps a single owner; only without one, and only for saved checks, does it run `paprika3d check` in a Chrome of its own.
import { existsSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { dirname, extname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { json } from "node:stream/consumers";
import { checksDigest, fingerprint } from "../src/fingerprint.ts";
import { forgetCheck, readState, type Checks, type GameEntry } from "../src/state.ts";
import { checkTarget, recordedGames } from "../src/contract.ts";
import { askServer, type CheckReply } from "../src/control.ts";
import { codexRuns, recordCodexOpen, invocationCalls, normalizeAgyCall, sessionBegan, sessionRuns, sourcesSince, type HookCall } from "./session.ts";

const FILE_TOOLS = new Set(["Edit", "Write", "NotebookEdit", "write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content", "sed_file", "notebook_edit"]);
const SHELL_TOOLS = new Set(["Bash", "run_command"]);

const input: any = await json(process.stdin).catch(() => null);
if (!input) process.exit(0);
const agy = input.hookEventName === "PostInvocation" || !!input.toolCall || ("conversationId" in input && !("session_id" in input));
function quiet(): never { if (agy) console.log("{}"); process.exit(0); }
const sessionId = String(input.session_id ?? input.conversationId ?? "");
const codex = process.argv.includes("--codex");
if (codex && input.tool_name === "mcp__paprika__open") {
  recordCodexOpen(sessionId, input.tool_response);
  process.exit(0);
}
const transcript = input.transcript_path ?? input.transcriptPath;
const inputCwd = String(input.cwd ?? input.workspacePaths?.[0] ?? ".");
// PostToolBatch carries tool_calls; Claude Code PostToolUse is one call; Antigravity PostInvocation reads this invocation's calls from transcriptPath
const calls: HookCall[] = input.tool_calls
  ?? (input.tool_name ? [input] : null)
  ?? (input.toolCall ? [normalizeAgyCall(input.toolCall)] : null)
  ?? (input.hookEventName === "PostInvocation" ? invocationCalls(transcript, Number(input.initialNumSteps ?? 0)) : []);
const fileOf = (i?: Record<string, unknown>) => String(i?.file_path ?? i?.notebook_path ?? i?.Path ?? i?.TargetFile ?? i?.path ?? "");
const edits = calls.flatMap(c => codex && c.tool_name === "apply_patch"
  ? [...String(c.tool_input?.command ?? "").matchAll(/^\*\*\* (?:Add File: |Update File: |Delete File: |Move to: )([^\r\n]+)$/gm)]
    .map(match => ({ ref: c.tool_use_id ?? "", file: match[1]! }))
  : FILE_TOOLS.has(c.tool_name) ? [{ ref: c.tool_use_id ?? "", file: fileOf(c.tool_input) }] : [])
  .filter(edit => edit.file);
// Agents write much of a game from the shell (heredocs, python, sed: 36 of 44 edits in one AA-3D cell), so a shell batch
// counts too, with no file named; the fingerprint below skips it when it changed no source
const shell = calls.filter(c => SHELL_TOOLS.has(c.tool_name));
const session = input.agent_id ? `${sessionId}/${input.agent_id}` : sessionId;

// names the page: a line naming none read as about the agent's own page in a worktree that had none (4 of 7 were false)
const REMIND = (page: string) => `paprika3d: ${page} loads three.js and has not been opened in this session. \`open\` runs it in headless Chrome on a paused clock, \`look\` shows what a viewer sees, and \`interact\` plays it and returns the state.`;
// a page or script that loads three.js (an import, an import map entry, a script src), not one that only mentions it: a
// benchmark runner whose comments say "three.js" got the reminder before
const THREE = /from\s*["'](?:three|three\/[^"']+|@react-three\/[^"']+)["']|import\s*\(\s*["']three["']|require\(\s*["']three["']\)|["']three["']\s*:|three\.module(?:\.min)?\.js|\/build\/three\./;
const readOr = (f: string) => { try { return readFileSync(f, "utf8"); } catch { return ""; } };

if (!edits.length && !shell.length) quiet();

// only the bench's contract arm runs contracts (its hooks.json passes --contract); the plugin reruns the saved checks
const CONTRACT = process.argv.includes("--contract"), FILE = CONTRACT ? "game-contract.json" : "game-tests.json";
/** The nearest folder at or above `from` that holds FILE or the paprika3d/state.json `open` writes (a fresh install's
    project, with no check saved), or null. With --contract a state.json counts only while its last check is the
    contract's: the contract was removed since, and that check is to be forgotten (below), never taken for the same
    contract put back. */
function project(from: string): string | null {
  for (let d = resolve(from); ; d = dirname(d)) {
    if (existsSync(join(d, FILE)) || existsSync(join(d, "paprika3d", "state.json")) && (!CONTRACT || readState(d).lastCheck?.checks?.file === FILE)) return d;
    if (dirname(d) === d) return null;
  }
}
const dir = edits.map(e => project(dirname(resolve(inputCwd, e.file)))).find(Boolean) ?? project(inputCwd);
/** Wakes the agent with `text`. In Antigravity PostInvocation, injects a systemMessage step; in Claude Code, exit 2 wakes
    the model with stderr in background mode and additionalContext + exit 0 runs inline (`claude -p`). */
function deliver(text: string): never {
  if (agy) {
    console.log(JSON.stringify(input.hookEventName === "PostInvocation" || input.hookEventName === "PreInvocation"
      ? { injectSteps: [{ systemMessage: { systemMessage: text } }] } : {}));
    process.exit(0);
  }
  // shortcut: Claude Code (2.1.296) gives hooks no flag for "ran inline", so this reads the session's command line;
  // replace it if Claude Code ever passes that in the hook input or environment
  let inline = false;
  if (!codex && process.env.CLAUDE_PID) {
    if (process.platform === "win32") inline = true;
    else {
      const p = spawnSync("ps", ["-o", "args=", "-p", process.env.CLAUDE_PID], { encoding: "utf8" });
      // blocked or missing `ps` (sandbox-exec, minimal container) defaults safely to JSON delivery instead of exit 2
      inline = !!p.error || p.status !== 0 || !(p.stdout ?? "").trim()
        || (/(^|\s)(-p|--print)(\s|$)/.test(p.stdout) && !/--input-format[ =]stream-json/.test(p.stdout));
    }
  }
  if (codex || inline) {
    console.log(JSON.stringify({ hookSpecificOutput: { hookEventName: input.hook_event_name ?? "PostToolBatch", additionalContext: text } }));
    process.exit(0);
  }
  console.error(text);
  process.exit(2);
}

// a command that only reads or stages a file (`git add`, a `cat`) names it but wrote nothing, so the line stayed for a
// script holding a page as text (#217); a redirect into it, or any other command that names it, may have written it
// sed and awk read unless told to edit in place (`sed -n 40,80p x.html` counted as a write); `nl` prints numbered lines
// (`nl -ba scripts/smoke.ts | sed -n '1,8p'` counted as a write, and its false line spent the session's one reminder)
const READS = /^\s*(?:sudo\s+)?(?:git|cat|nl|head|tail|less|more|grep|egrep|rg|wc|ls|diff|stat|file|bat|open|code|du|md5sum|shasum|(?:sed|g?awk)(?!.*\s(?:-[a-zA-Z]*i|--in-place)\b))\b/;
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
/** The commands in a shell text: split at `&&`, `||`, `|`, `;` and line ends outside quotes, with here-document bodies
    left out, since they are text (a heredoc whose body named index.html counted as writing it). */
function segments(text: string): string[] {
  const out: string[] = [], tags: { tag: string; tabs: boolean }[] = [];
  let cur = "", q = "";
  const push = () => { if (cur.trim()) out.push(cur); cur = ""; };
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]!;
    if (q) { cur += ch; if (ch === "\\" && q === '"') cur += text[++i] ?? ""; else if (ch === q) q = ""; continue; }
    if (ch === "\\") { cur += ch + (text[++i] ?? ""); continue; }
    if (ch === "'" || ch === '"') { q = ch; cur += ch; continue; }
    const doc = ch === "<" ? /^<<(-?)\s*(['"]?)([\w.-]+)\2/.exec(text.slice(i)) : null;
    if (doc) { tags.push({ tag: doc[3]!, tabs: !!doc[1] }); cur += doc[0]; i += doc[0].length - 1; continue; }
    if (ch === "\n") {
      push();
      // each pending here-document's body runs to its own delimiter line
      for (const { tag, tabs } of tags.splice(0)) for (;;) {
        const end = text.indexOf("\n", i + 1), line = text.slice(i + 1, end < 0 ? text.length : end);
        i = end < 0 ? text.length : end;
        if ((tabs ? line.replace(/^\t+/, "") : line).trimEnd() === tag || end < 0) break;
      }
      continue;
    }
    if (ch === ";" || ch === "|" || ch === "&" && text[i + 1] === "&") { push(); if (text[i + 1] === ch) i++; continue; }
    cur += ch;
  }
  push();
  return out;
}
// a generator (`node make-page.mjs`) names only itself, so the page it writes counts when the script's own source names
// it: the line never came for a script-written page once a command had to name the page (#214), until #382
const SCRIPT = /(?:^|\s)(?:node|bun|deno|tsx|ts-node|python3?)\s+(?:run\s+)?(?:-\S+\s+)*(['"]?)([^\s'"]+\.(?:m?[jt]s|cjs|py))\1/;
/** The ways a command run in `from` names `file`: its absolute path, its path from `from` (by its bare name only when it
    is directly there: a same-named page in another folder of a worktree counted), or from a folder the command cd's into. */
function namesOf(file: string, from: string, commands: string[]): string[] {
  const dirs = [from, ...commands.flatMap(c => { const m = /^\s*cd\s+(['"]?)([^'"\s]+)\1\s*$/.exec(c); return m ? [resolve(from, m[2]!)] : []; })];
  const raw = [file, ...dirs.map(d => relative(d, file)).filter(r => r && !r.startsWith("..") && !isAbsolute(r))];
  return [...new Set(raw.flatMap(n => n.includes("\\") ? [n, n.replace(/\\/g, "/")] : [n]))];
}
function writes(commands: string, file: string, cwd: string): boolean {
  const list = segments(commands), names = namesOf(file, cwd, list);
  const named = (name: string) => new RegExp(`(?:^|[\\s'"=(<>])(?:\\./)?${esc(name)}(?:$|[\\s'")<>;|&,])`);
  return list.some(c => {
    const hit = names.find(n => named(n).test(c));
    if (hit) return !READS.test(c) || new RegExp(`>\\s*['"]?(?:\\./)?${esc(hit)}`).test(c);
    const script = READS.test(c) ? undefined : SCRIPT.exec(c)?.[2];
    // a generator's source names the page from its own folder, or from where it runs
    const source = script && readOr(resolve(cwd, script));
    const rel = relative(cwd, file);
    return !!source && namesOf(file, dirname(resolve(cwd, script!)), []).concat(rel.includes("\\") ? [rel, rel.replace(/\\/g, "/")] : [rel])
      .some(n => new RegExp(`(?:^|[^\\w.-])(?:\\./)?${esc(n)}(?:$|[^\\w.-])`).test(source));
  });
}

const real = (p: string) => { try { return realpathSync(p); } catch { return p; } }; // /tmp and /private/tmp name one folder
const projectOf = (run: string) => real(resolve(run, "..", "..", "..")); // a run is <project>/paprika3d/runs/<run>
/** The run folders this session's own paprika3d calls named (session.ts), this batch's included, or null with no
    transcript to read. Read only when asked: a transcript runs to 60 MB, and most batches never ask. */
let runs: string[] | null | undefined; // read once: the transcript can be tens of MB, and remind() asks again
const ownRuns = () => runs !== undefined ? runs : (runs = (codex ? codexRuns(sessionId) : sessionRuns(transcript, sessionId, calls)) ?? null);
/** The projects of those runs, or null with no transcript to read. */
const opened = () => ownRuns()?.map(projectOf) ?? null;
/** What a project with nothing to rerun gets: one line per session after the first write of a page or script that loads
    three.js, by an edit or by a shell command, when this session has not opened it, and otherwise nothing. */
function remind(): never {
  // the session's, never a subagent's: each subagent's own mark repeated the line at every subagent's first batch (#214)
  const mark = join(tmpdir(), `paprika3d-reminded-${sessionId.replace(/[^\w.-]/g, "_")}`);
  if (existsSync(mark)) quiet();
  const cwd = resolve(inputCwd), page = (f: string) => /\.(html|jsx?|tsx?)$/.test(f) && THREE.test(readOr(f));
  const pages = edits.map(e => resolve(cwd, e.file)).filter(page);
  // a shell command reports no file it wrote: a page under cwd written since the session began, whose name the command
  // holds (a heredoc's, a sed's) or the script it runs names (a generator's, #382), since another session's edit under
  // the same folder is not this session's page (#214). Not from inside a package a shell cd'd into
  // (before-stop's gpu-4x4-4 bowling stopped in node_modules)
  const commands = shell.map(c => String(c.tool_input?.command ?? c.tool_input?.CommandLine ?? "")).join("\n");
  const since = !pages.length && shell.length && !cwd.split(sep).includes("node_modules") ? sessionBegan(transcript) : 0;
  if (since) pages.push(...sourcesSince(cwd, since, f => writes(commands, f, cwd) && page(f), 1));
  if (!pages.length) quiet();
  // wx: two subagents' batches can both pass the check above, since the walk between takes time; only one may speak
  try { writeFileSync(mark, "", { flag: "wx" }); } catch { quiet(); }
  // a project this session already opened (one of its own runs' projects, at the session's cwd or above the page) needs
  // no line; with no transcript to read, the line comes
  const roots = [cwd, ...pages.map(p => dirname(p))], mine = opened();
  const ran = !!mine && roots.some(r => { const p = real(r); return mine.some(o => p === o || p.startsWith(o + sep)); });
  if (ran) quiet();
  const rel = relative(cwd, pages[0]!).replace(/\\/g, "/");
  deliver(REMIND(rel && !rel.startsWith("..") && !isAbsolute(rel) ? rel : pages[0]!));
}

if (!dir) remind();
// with no saved checks only the fault lines are left to recheck, and only on this session's own page in the running
// server: a project whose server is gone (closed, or never opened) has nothing to rerun, and neither has one this
// session never opened, since another session opened its page and a reload would reset that session's game; with no
// transcript to read (null), it asks
const state = readState(dir), saved = existsSync(join(dir, FILE));
// the checks the last result ran were removed: it is no result for the project as it is, with or without a server to
// say so, and the same file put back is checked again
if (!saved && state.lastCheck?.checks?.file === FILE) {
  // asked again under the lock: a check that finished meanwhile on the file put back is kept, never erased by this late
  // look; the one read above is forgotten even with its bytes back by then, since none ran after the removal (forgetCheck)
  const now = await forgetCheck(dir, FILE, state).catch(() => null);
  state.lastCheck = now?.lastCheck ?? null;
  if (CONTRACT) remind(); // found by its state alone: with no contract there is nothing to run, as before
}
// every game `open` recorded here, by name, the newest first: only "main" was recorded once, so a game opened under a name
// (2,332 of 2,337 opens on the Studio) was never checked, and the main game's leftover state from another session
// was (a dead dev server's url woke a session that only read files with ERR_CONNECTION_REFUSED). The one list
// `paprika3d check` chooses from too (contract.ts recordedGames)
const games = recordedGames(state);
// this session's games: the run folder `open` recorded is one its own calls named (a game recorded with none, by the
// project); with no transcript to read, every one
const own = (g: GameEntry) => { const mine = ownRuns(); return !mine || (g.run ? mine.some(r => real(r) === real(g.run!)) : opened()!.includes(real(dir))); };
const ours = games.filter(own);
if (!saved && !ours.some(g => g.server)) remind();
// before the first `open` call (no url or command recorded) there is no game to check: the CLI would guess index.html and
// run a whole check in its own Chrome next to the agent's work (an 89 s one in the AA-3D black hole opus cell)
const ready = ours.filter(g => g.url || g.command);
if (!ready.length) quiet();
// only a shortcut past sources already checked; whether to speak is decided when the result is written (below)
// and past checks already run: game-tests.json is no source (a saved check reloads nothing), so the last check names
// the check file it ran with a digest of its bytes, and a threshold edited there, or a file put back, is checked again;
// a last check that ran none (the fault recheck alone) covers these sources only while there are none to run.
// The file must be the one this hook reruns (a `check` of the contract says nothing of game-tests.json edited since), and
// the page the one of the game asked below, where both are recorded: one page's check ran none of another page's
// The one game this batch checks, through a server or in the CLI's own Chrome: the newest a server is recorded for, else
// the newest, read as `paprika3d check` reads the --url and --command it is given below (contract.ts checkTarget), over
// this session's games alone. Each of `ready` was asked in turn, so a newer game's dead server passed the check to an
// older, unrelated game's, which ran none of its checks, while the CLI with no server opened the newer one.
// Exact: a game recorded with a command and no url is that game alone, never a newer one on the same command with a url
const chosen = ready.find(g => g.server) ?? ready[0]!;
const { mine, target } = checkTarget({ url: null, command: null, server: null, games: Object.fromEntries(ready.map(g => [g.name, g])) }, chosen.url ?? undefined, chosen.command ?? undefined, true);
const print = fingerprint(dir), last = state.lastCheck, page = (mine[0] ?? chosen).page;
const ran = (c: Checks) => c.file === FILE && checksDigest(dir, FILE) === c.digest && (!c.page || !page || c.page === page);
if (last?.fingerprint === print && (last.checks ? ran(last.checks) : !saved)) quiet();

const edit = edits.at(-1) ?? { ref: shell.at(-1)!.tool_use_id ?? "", file: "" };
const ref = { ref: edit.ref, file: edit.file ? resolve(inputCwd, edit.file) : "", time: new Date().toISOString(), session };
// the running MCP server answers in-process, so the common case starts no second process; only without one does the
// CLI open its own Chrome, for the saved checks only (cli.ts beside this source under Bun, cli.js beside the Node build's
// after-batch.js)
/** Runs the fallback `cli check` in its own process group so SIGTERM/SIGINT on this hook also kills Chrome and any dev server. */
async function runFallbackCli(args: string[]): Promise<{ stdout: string; stderr: string; status: number | null; timedOut: boolean }> {
  const win = process.platform === "win32";
  const child = spawn(process.execPath, args, { detached: !win, stdio: ["ignore", "pipe", "pipe"], windowsHide: true });
  let stdout = "", stderr = "", timedOut = false, killed = false;
  const MAX = 64 << 20;
  child.stdout!.setEncoding("utf8").on("data", (s: string) => { if (stdout.length < MAX) stdout += s; });
  child.stderr!.setEncoding("utf8").on("data", (s: string) => { if (stderr.length < MAX) stderr += s; });
  const killGroup = (sig: NodeJS.Signals) => {
    if (killed || !child.pid || child.exitCode !== null || child.signalCode !== null) return;
    killed = true;
    if (win) {
      try { spawn("taskkill", ["/pid", String(child.pid), "/t", "/f"], { stdio: "ignore", windowsHide: true, detached: true }).unref(); }
      catch { try { child.kill(); } catch {} }
    } else {
      try { process.kill(-child.pid, sig); } catch { try { child.kill(sig); } catch {} }
    }
  };
  const onSignal = (sig: NodeJS.Signals) => {
    killGroup("SIGTERM");
    const code = sig === "SIGINT" ? 130 : 143;
    if (win) { process.exit(code); return; }
    const force = setTimeout(() => {
      if (child.pid && child.exitCode === null && child.signalCode === null) try { process.kill(-child.pid, "SIGKILL"); } catch {}
      process.exit(code);
    }, 1_000);
    child.once("close", () => { clearTimeout(force); process.exit(code); });
  };
  const onTerm = () => onSignal("SIGTERM"), onInt = () => onSignal("SIGINT");
  process.on("SIGTERM", onTerm);
  process.on("SIGINT", onInt);
  // Claude Code kills this hook at its 180 s timeout (hooks.json) but not the check under it, which ran on in its own Chrome;
  // SIGKILL ends Chrome (its pipe closes) and a dev command (its watcher) with it
  const timer = setTimeout(() => { timedOut = true; killGroup("SIGKILL"); }, 170_000);
  try {
    const status = await new Promise<number | null>((ok, fail) => {
      child.once("error", fail);
      child.once("close", code => ok(code));
    });
    return { stdout, stderr, status, timedOut };
  } finally {
    clearTimeout(timer);
    process.off("SIGTERM", onTerm);
    process.off("SIGINT", onInt);
  }
}

let out = "", err = "", status: number | null = 0, canFallback = true;
for (const g of mine) { // that game's server, or one that has the same page open under another name
  if (!g.server) continue;
  const r = await askServer(dir, { game: g.name, edit: ref, ...(!CONTRACT && { tests: saved, faults: true }) }, g.server);
  if (r.kind === "ok") { out = JSON.stringify(r.reply); break; }
  if (r.kind === "cancelled") quiet();
  if (r.kind === "gone" || r.kind === "refused") continue;
  canFallback = false;
  err = `paprika3d check: ${r.message ?? (r.kind === "timeout" ? "control socket timed out" : `control socket error${r.status ? ` (${r.status})` : ""}`)}`;
  status = 1;
  break;
}
if (!out && !err) {
  if (!canFallback) quiet();
  if (!saved) remind(); // no server answered for this project, and the fault lines are never rechecked in a second Chrome
  const g = target; // the game the servers were asked for, both named so the CLI reads the same one
  // a page served from elsewhere that no longer answers (a dev server since stopped) has nothing to check
  if (g.url && !g.command && /^https?:\/\//.test(g.url) && !await fetch(g.url, { signal: AbortSignal.timeout(3000) }).then(() => true, () => false)) quiet();
  const cli = join(import.meta.dirname, "../src", `cli${extname(import.meta.filename)}`);
  // --tests: the saved checks, as the server was asked for above, even in a project that also holds a contract
  const p = await runFallbackCli([cli, "check", "--cwd", dir, "--json", ...(CONTRACT ? [] : ["--tests"]), ...(g.url ? ["--url", g.url] : []), ...(g.command ? ["--command", g.command] : []),
    "--edit-ref", ref.ref, ...(ref.file ? ["--edit-file", ref.file] : []), "--edit-time", ref.time, "--session", session]);
  ({ stdout: out, stderr: err, status } = p);
  if (p.timedOut) { out = ""; err = `paprika3d check: did not finish in 170 s: ${CONTRACT ? "a keypoint's" : "a saved check's"} page may hang; run \`${CONTRACT ? "check" : "test"}\` to see which`; }
}

// `changed` compares with the check recorded just before this one, under the state lock, so two hooks whose checks
// overlap never both report one change, and a later check that undoes an earlier one is still reported; a check whose
// sources changed while it ran is never `changed`, since the batch that changed them runs its own
const after = edit.file ? "edit" : "shell command";
// the reason the checks last could not run, said once to this session for this project until a check runs
const unchecked = join(tmpdir(), `paprika3d-unchecked-${sessionId.replace(/[^\w.-]/g, "_")}-${createHash("sha1").update(dir).digest("hex").slice(0, 12)}`);
let changed: boolean, report: string, faults: CheckReply["faults"];
if (out.trim()) { // the check ran and recorded its failing set
  ({ changed, text: report, faults } = JSON.parse(out) as CheckReply);
  rmSync(unchecked, { force: true });
} else if (err.includes("paprika3d check: game not ready")) { // no game is open yet and the page is not a game yet: nothing to say
  quiet();
} else { // it could not run (a page closed after a hang, a refused connection, killed at 170 s, a hand-edited contract)
  // with no saved checks only the fault lines were asked for: say nothing and record nothing, so the next batch asks again
  if (!saved) quiet();
  // its own line, never recorded as the failing set: as one, it read "the failing checks changed", and the next clean run
  // woke the agent again with "all still pass"
  const reason = (err.trim().split("\n").filter(l => l.startsWith("paprika3d")).join("\n") || err.trim() || `the check exited ${status}`).replace(/^paprika3d check: /gm, "");
  if (readOr(unchecked) === reason) quiet();
  writeFileSync(unchecked, reason);
  deliver(`paprika3d: ${CONTRACT ? "the game contract" : "the saved checks"} could not run after your ${after}: ${reason}`);
}
// with no saved checks the server reran only the fault lines, so its failing set says nothing
changed &&= saved;
const f = (faults?.closed.length || faults?.opened.length) ? faults : undefined;
if (!changed && !f) quiet();

// the saved checks' ✓ and ✗ lines, each said against the check before: `jump now fails (player.y 1.4, expected ≥ 2); pickup still passes`
// (the CLI's own check, with no server, is asked for the saved checks with --tests, as the server is)
const was = new Set(state.lastCheck?.failing ?? []);
const said = CONTRACT ? [] : report.split("\n").flatMap(l => { const m = /^([✓✗]) ([\w-]+)(?:: (.*))?$/.exec(l);
  return !m ? [] : m[1] === "✗" ? [`${m[2]} ${was.has(m[2]!) ? "still fails" : "now fails"} (${m[3]})`] : [`${m[2]} ${was.has(m[2]!) ? "now passes" : "still passes"}`]; });
// the frame line is left out unless it is over budget, since the hook reports keypoint changes, not performance
const lines = report.split("\n").filter(l => !l.startsWith("Frames:") || l.includes("over budget"));
const checks = !changed ? [] : said.length ? [`paprika3d: game-tests.json after your ${after}: ${said.join("; ")}. \`test\` reruns them.`]
  : [`paprika3d: ${CONTRACT ? "game contract" : "saved checks (game-tests.json)"} after your ${after} (the failing ${CONTRACT ? "keypoints" : "checks"} changed):`, ...lines];
// a line the edit opened is said once, as new
const recheck = !f ? [] : [`paprika3d: fault lines after your ${after}, on the freshly reloaded page, without a picture (a fault that needs play to show is not seen here):`,
  ...f.closed.map(l => `  closed: ${l}`), ...f.opened.map(l => `  new: ${l}`), ...f.open.filter(l => !f.opened.includes(l)).map(l => `  still open: ${l}`)];
deliver([...checks, ...recheck].join("\n"));
