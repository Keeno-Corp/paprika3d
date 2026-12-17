// Finish notes (Stop): the first time an agent that opened a game this session tries to stop, it is told once, as facts,
// what it never ran: source files changed after the last `interact` or `look` (the final version never played or seen,
// from the session's run folders; a call still running counts, playing.json) and the last plain look's fault lines (last-test.json, written by the server) that were not there at the session's first look (first-test.json). AA-3D
// gpu-short-1: with the plugin, agents stopped about a minute after their first draft with a Lighting fault still open and
// a reply with no fault lines read as done. It once asked for zoom and opening looks, a longer play, a saved-check rerun and
// "the one thing a viewer would notice", and later "Do these, or say why they do not apply"; a playtest and the Door
// Dash post-mortem (2026-10-20) found those read as demands the agent met instead of improving the game (one spliced in
// rivals and scenery to 1,062 draw calls), so it states facts and asks nothing. Silent when nothing applies or on a second stop.
// In the dev build it then hands the usage upload, and this stop's event when it reached its decision, to a detached
// child (hooks/telemetry.ts) and answers without waiting for it: the upload is best effort and never changes a decision.
import { existsSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { dirname, extname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { json } from "node:stream/consumers";
import { codexRuns, leadRuns, sessionRuns, sourcesSince } from "./session.ts";
import { ON, STOP_CODES } from "../src/telemetry.ts";

// first, before any exit: a Codex stop never claims or sends the usage files
const codex = process.argv.includes("--codex");
/** The dev build's upload, in a detached child with no pipes to this hook, given only its fixed reason codes (`asked`,
    this stop's event, when the stop reached its decision; nothing from the hook's input) and the environment it needs:
    no loader or preload variable, and for a Codex stop, which hands over only a due event and sends nothing, no
    server address or key either. A launch that fails, at once or later, is skipped. */
function handoff(asked?: string[]) {
  // the channel test folds at build time, so no other build holds the upload or its name
  if (process.env.PAPRIKA3D_CHANNEL === "dev" && ON && (!codex || asked)) try {
    const self = fileURLToPath(import.meta.url), child = join(dirname(self), `telemetry${extname(self)}`);
    const env: Record<string, string> = {};
    for (const k of ["PATH", "HOME", "USERPROFILE", "SystemRoot", "TMPDIR", "TEMP", "TMP", "PAPRIKA3D_HOME", "PAPRIKA3D_CHANNEL", "PAPRIKA3D_VERSION",
      "PAPRIKA3D_TELEMETRY", "DO_NOT_TRACK", "PAPRIKA3D_ENTERPRISE", "PAPRIKA3D_ENTERPRISE_STRICT", ...codex ? [] : ["PAPRIKA3D_TELEMETRY_URL", "PAPRIKA3D_TELEMETRY_KEY"]]) if (process.env[k] !== undefined) env[k] = process.env[k]!;
    const codes = asked?.filter(c => STOP_CODES.includes(c));
    const p = spawn(process.execPath, [child, ...codes ? [`--asked=${codes.join(",")}`] : [], ...codex ? ["--codex"] : []],
      { detached: true, stdio: "ignore", env, windowsHide: true });
    p.on("error", () => {}); // a launch that fails after spawn() returned reports it as an event: unheard, it would end this hook
    p.unref();
  } catch {}
}

const input: any = await json(process.stdin).catch(() => null);
const agy = !!input && (input.hookEventName === "Stop" || ("conversationId" in input && !("session_id" in input)));
function quiet(): never { handoff(); if (agy) console.log("{}"); process.exit(0); }
if (!input || input.stop_hook_active || input.continuationActive) quiet();
const session = String(input.session_id ?? input.conversationId ?? "");
const transcript = input.transcript_path ?? input.transcriptPath;
const mark = join(tmpdir(), `paprika3d-stop-${session.replace(/[^\w.-]/g, "_")}`);
if (existsSync(mark)) quiet();

// the run folders this session's own calls named (session.ts); one deleted since would read as never played
const mine = (codex ? codexRuns(session) : sessionRuns(transcript, session))?.filter(r => existsSync(r)) ?? [];
if (!mine.length) quiet();

function readJsonFile<T>(file: string, valid?: (v: Record<string, unknown>) => boolean): T | null {
  let text: string;
  try { text = readFileSync(file, "utf8"); }
  catch (e) {
    if ((e as NodeJS.ErrnoException).code === "ENOENT") return null;
    console.error(`paprika3d before-stop: failed to read ${file}: ${(e as Error).message}`);
    return null;
  }
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || (valid && !valid(parsed as Record<string, unknown>))) {
      console.error(`paprika3d before-stop: invalid JSON state in ${file}`);
      return null;
    }
    return parsed as T;
  } catch (e) {
    console.error(`paprika3d before-stop: corrupt JSON in ${file}: ${(e as Error).message}`);
    return null;
  }
}

const tests = mine.map(run => {
  const data = readJsonFile<{ at: string; faults: string[] }>(join(run, "last-test.json"), v => typeof v.at === "string" && Array.isArray(v.faults));
  return data ? { run, ...data } : null;
}).filter(t => t !== null).sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
const last = tests[0];
// a run is <project>/paprika3d/runs/<run>, so the sources are the last-tested game's wherever the shell cd'd (gpu-4x4-4
// bowling stopped in node_modules/…/dist), and each of two games opened in two folders has its own
const root = last && resolve(last.run, "..", "..", "..");
// only what the page ran (ran.json, written with each look or play), so a fetched copy of another site or a script run
// by node is no final version unseen (#174); null: a build or a remote page, whose sources the page never fetched by name
const played = last ? readJsonFile<{ files: string[] | null; hashes?: Record<string, string> }>(join(last.run, "ran.json"), v => v.files === null || Array.isArray(v.files)) : null;
const ran = played?.files;
const real = (p: string) => { try { return realpathSync(p); } catch { return p; } };
const files = ran && new Set(ran.map(real));
// each file's content when it was played (ran.json's hashes): a file written since with the same bytes (a checkout, a
// commit split) is not changed, as its mtime alone said for 13 of 17 flagged files
const hashes = new Map(Object.entries(played?.hashes ?? {}).map(([f, h]) => [real(f), h]));
const same = (p: string) => { const h = hashes.get(real(p)); try { return !!h && createHash("sha1").update(readFileSync(p)).digest("hex") === h; } catch { return false; } };
// a look, play or check still running (playing.json, the server's, gone when the call answers), as a background task is:
// it started on the sources as they were then, so a file changed before it is being played now
const live = (pid: number) => { try { process.kill(pid, 0); return true; } catch (e) { return (e as NodeJS.ErrnoException).code === "EPERM"; } };
const playing = Math.max(0, ...mine.map(run => {
  const p = readJsonFile<{ at: string; pid: number }>(join(run, "playing.json"), v => typeof v.at === "string" && typeof v.pid === "number");
  return p && live(p.pid) ? Date.parse(p.at) : 0;
}));
const changed = root && last ? sourcesSince(root, Math.max(Date.parse(last.at), playing), p => (!files || files.has(real(p))) && !same(p)).map(p => relative(root, p)) : [];

const todo: string[] = [], asked: string[] = []; // asked: the items by key, for the dev build's telemetry (src/telemetry.ts)
const ask = (key: string, line: string) => { todo.push(line); asked.push(key); };
// a subagent's page is not the lead's to play: one still running has not looked yet, and the lead never called open (#183).
// shortcut: Stop's input does not say which subagents still run, so their edits and fault lines still count; upgrade if it does
if (!last) { if (!playing && (codex || leadRuns(transcript).some(r => existsSync(r)))) ask("unplayed", "This session opened the game but never played or looked at it (`interact`, `look`)."); }
else if (changed.length) ask("changed", `${changed.slice(0, 5).join(", ")}${changed.length > 5 ? ` and ${changed.length - 5} more` : ""} changed after your last \`interact\` or \`look\`: the final version was never played or seen.`);
// only lines this session's work may have opened: those at the session's first look of this game (first-test.json, the
// earliest of its runs in the same project) were there before its changes, and agents dismissed them at every stop
const firsts = mine.filter(run => resolve(run, "..", "..", "..") === root)
  .map(run => readJsonFile<{ at: string; faults: string[] }>(join(run, "first-test.json"), v => typeof v.at === "string" && Array.isArray(v.faults)))
  .filter(t => t !== null).sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
const before = new Set(firsts[0]?.faults ?? []), fresh = last?.faults.filter(f => !before.has(f)) ?? [], old = (last?.faults.length ?? 0) - fresh.length;
if (fresh.length) ask("faults", `Your last \`look\` reported:\n${fresh.map(f => `  ${f}`).join("\n")}${old ? `\n  ${old} more ${old > 1 ? "lines were" : "line was"} already there at your first look.` : ""}`);
handoff(asked); // the decision is made: this stop's event, and the upload, go to the child
if (!todo.length) { if (agy) console.log("{}"); process.exit(0); }
writeFileSync(mark, "");
console.log(JSON.stringify({ decision: agy ? "continue" : "block", reason: `paprika3d notes, once:\n- ${todo.join("\n- ")}` }));
