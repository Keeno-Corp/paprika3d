// Dev build only: which tools ran, with which options, on what kind of page, how long they took and whether they failed,
// one JSON line per call, kept in memory and written in sealed batches under $PAPRIKA3D_HOME/telemetry/, which
// hooks/telemetry.ts uploads after a stop. Both builds: `send_feedback`, the agent's bug, feedback or criticism, with the
// last call's names kept in memory only. Public usage pilot builds also use usage-consent.ts for daily flags.
// Stable build only: one ping per install and version, to count public installs
// (`installed()`), and one per UTC day on which a tool ran, to tell used installs from unused ones (`usedToday()`,
// 2026-11-12); and the Claude Code plugin's update notice, from npm's latest version. Names, counts and the schema's own enum values only: never an argument's value, code, a path, page text
// or a picture. On only when the build names its channel, so a source checkout, the bench arms and the tests send
// nothing; DO_NOT_TRACK=1, PAPRIKA3D_TELEMETRY=0 or enterprise strict security (PAPRIKA3D_ENTERPRISE_STRICT=1) turns both off. Nothing here throws, and no reply waits on its disk:
// the install id, the notice's mark and the event batches are read and written in the background, so a telemetry folder
// that is stuck, full or refused costs observations, never a call.
import { createHash, randomUUID } from "node:crypto";
import { constants } from "node:fs";
import { link, lstat, mkdir, open, readdir, readFile, rename, rm, writeFile, type FileHandle } from "node:fs/promises";
import { platform } from "node:os";
import { join, resolve } from "node:path";
import { harnessHome } from "./state.ts";
import { guardedFetch, isEnterprise, isStrict } from "./enterprise.ts";

export const isOff = () => isStrict() || /^(1|true)$/i.test(process.env.DO_NOT_TRACK ?? "") || process.env.PAPRIKA3D_TELEMETRY === "0";
const off = isOff();
export const ON = process.env.PAPRIKA3D_CHANNEL === "dev" && !off;
/** `send_feedback`: both builds. */
export const PUBLISHED = process.env.PAPRIKA3D_CHANNEL === "dev" || process.env.PAPRIKA3D_CHANNEL === "stable";
export const FEEDBACK = PUBLISHED && !off;
/** Manual issue page for users who choose to report when send_feedback sends nothing. */
export const ISSUES = "https://github.com/Keeno-Corp/paprika3d/issues/new";
const URL = process.env.PAPRIKA3D_TELEMETRY_URL ?? "", KEY = process.env.PAPRIKA3D_TELEMETRY_KEY ?? "";
export const telemetryDir = () => join(harnessHome(), "telemetry");
const run = randomUUID().slice(0, 8); // this process
// src/input.ts's step kinds, copied since importing input.ts would bundle look.ts into the hooks; test/telemetry.test.ts checks they match
export const KINDS = ["key", "mouse", "wheel", "resize", "scroll", "touch", "pad", "wait", "clock", "state", "until", "control", "action"];

/** The usage files' budget in bytes on disk, shared by every server, stop and upload using the folder: ready batches
    (`*.jsonl`, a stop's row included), batches being written (`*.tmp`) and claimed ones (`*.sending`). A report waiting
    to be sent (`*.report.json`) is not usage and is never evicted; it has its own count, MAX_WAITING. */
export const CAP = 5_000_000;
/** A claim or a temporary file this old is another process's that was killed: an upload takes the claim over, and a
    temporary file is removed. The upload's own deadline is far below it, so a live claim is never taken. */
export const STALE_MS = 10 * 60_000;
/** The events kept in memory, queued and being written together, in UTF-8 bytes as written (FRAME included): past either
    bound an event is dropped and counted. */
export const MAX_ROWS = 256, MAX_BYTES = 256 * 1024;
/** What a row gains on disk past its own bytes: `{"install":"<id of at most 64>",` and its newline; DROPPED, a batch's
    `"dropped":<n>,` once. */
const FRAME = 80, DROPPED = 32;
const ROW_MAX = 4096, SCAN_CHARS = 64_000, MAX_FLAGS = 32, MAX_STEPS = 1000;

const { O_RDONLY, O_WRONLY, O_CREAT, O_EXCL } = constants, O_NOFOLLOW = constants.O_NOFOLLOW ?? 0, O_NONBLOCK = constants.O_NONBLOCK ?? 0;
/** The bytes a report waiting in the folder may hold: its text is cut at 2,000 characters and its last call is bounded. */
export const REPORT_BYTES = 64 * 1024;
type Own = { text: string; ino: number; at: number };
/** A file of the telemetry folder's, read without following a link and without waiting: open() with O_NONBLOCK returns
    at once even for a pipe, and that handle's own stat refuses anything but a regular file (a pipe, a folder, a device,
    a link) before a byte is read, and so does more than `max` bytes. A read never blocks, so it never holds up an exit
    either: Node's process.exit waits for a read stuck on a pipe (Studio, 2026-12-14). `undefined`: no file (ENOENT);
    `null`: one there that cannot be read as one, refused or not regular or too big, never taken for no file. */
export async function readOwn(f: string, max: number): Promise<Own | null | undefined> {
  let h: FileHandle | undefined;
  try {
    h = await open(f, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    const s = await h.stat();
    if (!s.isFile() || s.size > max) return null;
    const parts: Buffer[] = [];
    for (let n = 0; ;) { // to its end as it is now, in case it grew since the stat (an older version's batch)
      const b = Buffer.alloc(Math.min(64 * 1024, max + 1 - n)), { bytesRead } = await h.read(b, 0, b.length, n);
      parts.push(b.subarray(0, bytesRead)); n += bytesRead;
      if (n > max) return null;
      if (bytesRead < b.length) break;
    }
    return { text: Buffer.concat(parts).toString("utf8"), ino: s.ino, at: s.mtimeMs };
  } catch (e) { return (e as NodeJS.ErrnoException).code === "ENOENT" ? undefined : null; }
  finally { await h?.close().catch(() => {}); }
}
/** Writes `text` over the folder's own small file `f` (the usage count, a stable build's marks), made private when new,
    without following a link or waiting on a pipe: what is there and is not a regular file with no other name (a pipe, a
    folder, a link) is refused before a byte is written. Throws when refused or failed. */
async function writeOwn(f: string, text: string) {
  // Bun 1.3.10 on Windows ignores numeric O_CREAT in node:fs/promises open() (returning ENOENT); "wx" then "r+" avoids truncating before stat()
  const h = process.platform === "win32"
    ? await open(f, "wx", 0o600).catch((e: NodeJS.ErrnoException) => e.code === "EEXIST" ? open(f, "r+") : Promise.reject(e))
    : await open(f, O_WRONLY | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0o600);
  try {
    const s = await h.stat();
    if (!s.isFile() || s.nlink !== 1) throw new Error("not a private regular file");
    await h.truncate(0);
    await h.write(text, 0, "utf8");
  } finally { await h.close().catch(() => {}); }
}

/** The folder's reservation: one process at a time makes room, writes and seals a usage file, or makes the install id.
    Its owner's token (`<pid>-<uuid>`), written whole to a private file of its own (`.lock.<token>`) and published by a
    link only one process can make, so a reservation is never seen half written; held for disk work only, never across
    a send. Taken away only on proof it was left: its owner exited (its pid answers ESRCH), or is this process and no
    longer holds it, so a server that closed mid-write costs the next one nothing; or it holds no token at all (an older
    version's) and is LOCK_STALE_MS old. A live owner's is never taken, however long a stalled disk holds it up, and
    neither is one that cannot be read (a pipe, a folder, a link); a pid reused by another process keeps an exited
    owner's until that process ends. A process that cannot have it within LOCK_WAIT_MS drops what it meant to write, and
    a holder that lost it seals nothing. */
const LOCK = ".lock", LOCK_STALE_MS = 10_000, LOCK_WAIT_MS = 3_000, TOKEN_BYTES = 64;
const TOKEN = /^([1-9]\d{0,8})-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
/** A private file a reservation left (`.lock.<token>`, `.lock.<token>.away`): its pid, for sweep() to remove once gone. */
const LOCK_FILE = /^\.lock\.([1-9]\d{0,8})-[0-9a-f-]{36}(?:\.away)?$/;
/** Whether process `pid` has exited: only ESRCH says so; a live one, or one this process may not signal, is not. */
const exited = (pid: number) => { try { process.kill(pid, 0); return false; } catch (e) { return (e as NodeJS.ErrnoException).code === "ESRCH"; } };
const holding = new Set<string>(); // this process's tokens whose locked() call has not ended
/** Whether a reservation (or a takeover's guard) was left, by the rules above. */
const abandoned = (held: Own) => {
  const pid = Number(TOKEN.exec(held.text)?.[1] ?? 0);
  return !pid ? Date.now() - held.at > LOCK_STALE_MS : pid === process.pid ? !holding.has(held.text) : exited(pid);
};
/** Removes the left reservation `held` under the folder's takeover guard (`.lock.steal`, linked from the waiter's own
    token file, so one waiter at a time), after reading it again: removed only while it is the same file holding the
    same token. Under the guard nothing else can replace it: a reservation that exists is removed only by its owner,
    which is gone, or by a guard's holder. A guard left by a waiter that exited is cleared by a rename and the same
    check, and put back when what was moved is not it. True when the waiter should try at once. */
async function takeOver(lock: string, held: Own, mine: string, token: string): Promise<boolean> {
  const guard = `${lock}.steal`, away = `${mine}.away`;
  if (!await link(mine, guard).then(() => true, () => false)) {
    const g = await readOwn(guard, TOKEN_BYTES);
    if (g && abandoned(g) && await rename(guard, away).then(() => true, () => false)) {
      const moved = await readOwn(away, TOKEN_BYTES);
      if (!(moved && moved.ino === g.ino && moved.text === g.text)) await link(away, guard).catch(() => {});
      await rm(away, { force: true }).catch(() => {});
      return true;
    }
    return g === undefined;
  }
  try {
    const now = await readOwn(lock, TOKEN_BYTES);
    if (now && now.ino === held.ino && now.text === held.text) await rm(lock, { force: true }).catch(() => {});
    return true;
  } finally { if ((await readOwn(guard, TOKEN_BYTES))?.text === token) await rm(guard, { force: true }).catch(() => {}); }
}
export async function locked<T>(dir: string, work: (own: () => Promise<boolean>) => Promise<T>, fallback: T): Promise<T> {
  const lock = join(dir, LOCK), token = `${process.pid}-${randomUUID()}`, mine = `${lock}.${token}`;
  const own = () => readOwn(lock, TOKEN_BYTES).then(r => r?.text === token);
  if (!await writeFile(mine, token, { flag: "wx", mode: 0o600 }).then(() => true, () => false)) return fallback;
  holding.add(token);
  try {
    try {
      for (const end = Date.now() + LOCK_WAIT_MS; ;) {
        const e = await link(mine, lock).then(() => null, (e: NodeJS.ErrnoException) => e);
        if (!e) break;
        if (e.code !== "EEXIST" || Date.now() > end) return fallback;
        const held = await readOwn(lock, TOKEN_BYTES);
        if (held === undefined || held && abandoned(held) && await takeOver(lock, held, mine, token)) continue;
        await new Promise(r => setTimeout(r, 5 + Math.random() * 20));
      }
    } finally { await rm(mine, { force: true }).catch(() => {}); }
    try { return await work(own); } catch { return fallback; } finally { if (await own()) await rm(lock, { force: true }).catch(() => {}); }
  } finally { holding.delete(token); }
}

const VALID_ID = /^[\w-]{8,64}$/;
let id = "", loading: Promise<string> | null = null;
/** The install id, read in the background, or made once under the folder's reservation, so servers starting at once
    agree on one, an empty or broken file an interrupted older version left included. A valid id is never replaced, and
    neither is a file that cannot be read. "" when the folder cannot be read or written; a later call tries again. */
export function installId(): Promise<string> {
  if (id) return Promise.resolve(id);
  return loading ??= (async () => {
    // the file's text, "" for no file; null for one that cannot be read as a small regular file (refused, a pipe, a
    // folder, a link, too big), which is left alone
    const dir = telemetryDir(), f = join(dir, "id"), read = () => readOwn(f, 256).then(r => r === undefined ? "" : r && r.text.trim());
    const v = await read();
    if (v === null || VALID_ID.test(v)) return v ?? "";
    await mkdir(dir, { recursive: true });
    return locked(dir, async own => {
      const now = await read();
      if (now === null || VALID_ID.test(now)) return now ?? ""; // another server's, made first
      const mine = randomUUID(), tmp = join(dir, `.id-${mine}.tmp`);
      await writeFile(tmp, mine, { flag: "wx", mode: 0o600 });
      try {
        if (!await own()) return "";
        // no file: published exclusively; an empty or broken one is replaced, which only the holder does
        try { await link(tmp, f); return mine; } catch (e) { if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e; }
        const again = await read();
        if (again === null || VALID_ID.test(again)) return again ?? "";
        await rename(tmp, f);
        return mine;
      } finally { await rm(tmp, { force: true }).catch(() => {}); }
    }, "");
  })().then(v => { if (v) id = v; loading = null; return v; }, () => { loading = null; return ""; });
}
const base = (install: string) => ({ v: 1, at: new Date().toISOString(), install, run, version: process.env.PAPRIKA3D_VERSION ?? "0.0.0-src", os: platform(), node: process.versions.node.split(".")[0] });

/** What telemetry keeps of a failed reply: a fixed class read from the server's own fixed wording, never the reply's
    text, which can echo an argument's value (a `perf` budget, a `more_tools` group), a path or the page's own words.
    "failed" for any other failure; only the first 1,000 characters are read, however long. */
const FAILURES: [RegExp, string][] = [[/^(?:no game (?:"[^"\n]*" )?is open|game "[^"\n]*" was closed when)/m, "no game open"],
  [/answered nothing for|without finishing|did not answer/, "timed out"], [/ needs chrome: reopen with browser: chrome/, "needs chrome"],
  [/\nThe harness's Chrome closed while this ran/, "browser closed"]];
export const failure = (s: string) => { const t = s.slice(0, 1_000); return FAILURES.find(([re]) => re.test(t))?.[1] ?? "failed"; };
/** The fixed classes a call refused for its arguments may carry (src/server.ts's refusal() and handlers): any other is "invalid arguments". */
export const REFUSED = ["unknown argument", "missing argument", "wrong argument type", "conflicting arguments", "arguments not an object", "repeated expectVisual key",
  "invalid arguments", "invalid file argument", "invalid value", "unknown tool"];

type Schema = { properties?: Record<string, { enum?: unknown[] }> };
type Reply = { content: { type: string; text?: string }[]; isError?: boolean } | null;
let last: Record<string, unknown> | null = null;

/** One line for one tool call: the argument names the agent passed that its schema declares (an argument's value only
    when it is one of its schema's enum values); every other name, however plain, is only counted under "?", so a key
    can carry no path, code or text. A failure's `error` is a fixed class, never the reply's text: one of REFUSED for a
    call refused for its arguments (`refused`, or an unknown tool), whose reply echoes what the agent passed; failure()'s
    for any other failed reply; "threw" for a handler that threw. `open`: the page facts an explicit `open` learned
    (src/server.ts), never a reopen's. Returns at once: the line waits in memory for the writer, and the stable build's
    day ping is sent in the background. */
export function event(tool: string, args: Record<string, any>, r: Reply, ms: number, schema?: Schema, open?: Record<string, unknown>, refused?: string) {
  if (!FEEDBACK || isOff()) return;
  try {
    const t = r?.content.find(c => c.type === "text")?.text ?? "", seen = refused ? "" : t.length > SCAN_CHARS ? t.slice(0, SCAN_CHARS) : t;
    const flags: Record<string, unknown> = {}, props = schema?.properties;
    let n = 0, odd = 0;
    if (args && typeof args === "object" && !Array.isArray(args)) for (const k in args) {
      if (k === "cwd" || k === "game" || !Object.hasOwn(args, k)) continue;
      if (++n > MAX_FLAGS) { flags["…"] = true; break; }
      if (!props || !Object.hasOwn(props, k) || k === "__proto__") { flags["?"] = ++odd; continue; }
      flags[k] = props[k]?.enum?.includes(args[k]) ? args[k] : true;
    }
    const ok = !!r && !r.isError, name = String(tool).slice(0, 64);
    const error = refused ? (REFUSED.includes(refused) ? refused : "invalid arguments") : !ok ? (r ? failure(seen) : "threw") : undefined;
    last = { tool: name, flags, ok, ...(error && { error }) };
    if (!ON) { void usedToday(); return; } // the stable build keeps only `last`, for a report, and pings once a day
    const steps: Record<string, number> = {};
    let m = 0;
    for (const s of Array.isArray(args?.steps) ? args.steps.slice(0, MAX_STEPS) : []) if (s && typeof s === "object") for (const k in s) {
      if (++m > 4 * MAX_STEPS) break;
      if (KINDS.includes(k)) steps[k] = (steps[k] ?? 0) + 1;
    }
    const faults = (seen.match(/^(Lighting|Surfaces|Surface|Skinned scale): (?!not checked)/gm) ?? []).length, pageErrors = Number(/Page errors since the last call \((\d+)\)/.exec(seen)?.[1] ?? 0);
    // the project: a hash salted with the install id, or null in the moment before the id is read (installed() starts it)
    const project = id ? createHash("sha256").update(id + resolve(String(args?.cwd ?? ".").slice(0, 4096))).digest("hex").slice(0, 12) : (void installId(), null);
    const e = { v: 1, at: new Date().toISOString(), run, seq: ++seq, version: process.env.PAPRIKA3D_VERSION ?? "0.0.0-src", os: platform(), node: process.versions.node.split(".")[0],
      project, tool: name, ms, ok, ...(error && { error }), bytes: t.length, flags, ...(Object.keys(steps).length && { steps }),
      ...(faults && { faults }), ...(pageErrors && { pageErrors }), ...(/answered nothing for|without finishing|did not answer/.test(seen) && { hung: true }), ...(open && { open }) };
    let line = JSON.stringify(e);
    if (Buffer.byteLength(line) > ROW_MAX) line = JSON.stringify({ v: 1, at: e.at, run, seq: e.seq, version: e.version, os: e.os, node: e.node, project, tool: name, ms, ok, bytes: t.length, cut: true });
    enqueue(line);
  } catch {}
}

// The writer: events wait in memory and go to disk together, one sealed file per batch, in order, by one writer per
// process. A batch starts as soon as the call that queued its first event has replied; events queued while one is being
// written wait for the next, so a burst shares a file and the last call's event is on disk within milliseconds, before
// a stop that follows it reads the folder. Nothing awaits it: not a reply, not a closing server's drainWrites(), not
// the exit, so a server that is killed loses what it held. What it drops it counts: the next batch's first line says
// how many (`dropped`), and each line's `seq` (its call's number in this process) shows where; what a killed server
// still held is the unknown tail after its last `seq`.
let queue: string[] = [], queued = 0, flying = 0, flyingRows = 0, seq = 0, batch = 0, dropped = 0, writing = false;
let timer: ReturnType<typeof setTimeout> | undefined;
function enqueue(line: string) {
  const size = Buffer.byteLength(line) + FRAME;
  if (queue.length + flyingRows >= MAX_ROWS || queued + flying + size + DROPPED > MAX_BYTES) { dropped++; return; }
  queue.push(line); queued += size;
  if (!timer && !writing) { timer = setTimeout(flush, 0); timer.unref?.(); }
}
async function flush() {
  timer = undefined;
  if (writing) return;
  writing = true;
  try {
    while (queue.length) {
      const rows = queue, lost = dropped;
      flying = queued; flyingRows = rows.length; queue = []; queued = 0; dropped = 0;
      if (!await seal(rows, lost)) dropped += lost + rows.length;
      flying = 0; flyingRows = 0;
    }
  } finally { writing = false; }
}
async function seal(rows: string[], lost: number): Promise<boolean> {
  const install = await installId();
  if (!install) return false;
  const head = (row: string, extra: object) => `${JSON.stringify(extra).slice(0, -1)},${row.slice(1)}`;
  return put(`${run}-${String(++batch).padStart(6, "0")}.jsonl`, rows.map((r, i) => head(r, i || !lost ? { install } : { install, dropped: lost })).join("\n") + "\n");
}

/** The usage the reservation's holders last counted, `<bytes> <puts since a full count>` (put's): a full count of the
    folder every SWEEP_EVERY puts, or when the count says a body may not fit, so a batch does not read the whole folder.
    Only grows between counts, since what an upload sends and removes is not taken off: an overcount, never an under. */
const LEDGER = ".usage", SWEEP_EVERY = 64, SLACK = CAP / 10;
let temps = 0;
/** Seals `body` as the usage file `name` (a batch, a stop's row) within CAP for every process
    sharing the folder: under the folder's reservation it makes room first (the oldest ready files go, down to SLACK
    below what the body needs, so the next puts need no full count), counts the body as used before its first byte is
    written, then writes it under a private temporary name and renames it into place. A holder killed in between leaves
    an overcount and a temporary file within the cap, removed once STALE_MS old. When the rest cannot go (live claims,
    reports are not usage) the body is dropped. False when it was not sealed. */
export async function put(name: string, body: string): Promise<boolean> {
  const dir = telemetryDir(), tmp = join(dir, `.${name}.${process.pid}-${++temps}.tmp`), size = Buffer.byteLength(body);
  if (!await mkdir(dir, { recursive: true }).then(() => true, () => false)) return false;
  return locked(dir, async own => {
    // a count that cannot be read is no count: the folder is counted in full. When the new count cannot be written
    // either, a regular file there is removed before a byte is admitted, since once readable again its old, smaller
    // count would let later puts past the cap; one that is no regular file (a pipe, a folder, a link) is never read,
    // so every put counts in full. A count that cannot be removed admits nothing.
    const f = join(dir, LEDGER), ledger = await readOwn(f, 64), m = /^(\d+) (\d+)$/.exec(ledger?.text ?? "");
    let used = Number(m?.[1] ?? NaN), puts = Number(m?.[2] ?? NaN) + 1;
    if (!(puts <= SWEEP_EVERY) || used + size > CAP) { used = await sweep(dir, CAP - size - SLACK); puts = 0; }
    const fits = used + size <= CAP, kept = writeOwn(f, Number.isFinite(used) ? `${used + (fits ? size : 0)} ${puts}` : "");
    if (ledger !== null) await kept;
    else if (!await kept.then(() => true, () => false)) {
      const s = await lstat(f).catch((e: NodeJS.ErrnoException) => { if (e.code === "ENOENT") return null; throw e; });
      if (s?.isFile()) await rm(f);
    }
    if (!fits) return false;
    try {
      await writeFile(tmp, body, { flag: "wx", mode: 0o600 });
      if (!await own()) throw new Error("the reservation was taken away");
      await rename(tmp, join(dir, name));
      return true;
    } catch (e) {
      // never another process's file of that name
      if ((e as NodeJS.ErrnoException).code !== "EEXIST") await rm(tmp, { force: true }).catch(() => {});
      return false;
    }
  }, false);
}
/** sweep() under the folder's reservation, for the upload child's end: what it left over the cap, and stale files. */
export async function tidy(): Promise<void> {
  const dir = telemetryDir();
  await locked(dir, async () => { const used = await sweep(dir); await writeOwn(join(dir, LEDGER), Number.isFinite(used) ? `${used} 0` : ""); }, undefined);
}

/** When a claim was made, from its name (`<file>.<ms>[-<pid>].sending`): a rename keeps the file's own mtime, which is
    when it was written, not when it was claimed. 0 for a name with no time, which is then stale. */
export const claimedAt = (name: string) => Number(/\.(\d{13})(?:-\d+)?\.sending$/.exec(name)?.[1] ?? 0);
// each usage file's size and mtime, read once, since a sealed file or a claim never changes; a temporary file and an
// older version's `<run>.jsonl`, which its server appends to, are read every time
const known = new Map<string, { size: number; at: number }>();
// a usage file being written (put's `.<name>.<pid>-<n>.tmp`, an older build's `.<name>.<pid>.tmp`), never the id's or a report's
const isTemp = (n: string) => /^\.(?!id-).+\.\d+(?:-\d+)?\.tmp$/.test(n);
const grows = (n: string) => isTemp(n) || /^[0-9a-f]{8}\.jsonl$/.test(n);
const REPORT_TEMP = /^\.[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.report\.json\.tmp$/;
/** Keeps the usage files within `budget` bytes, oldest first: removes stale temporary files, then ready batches and
    stale claims until the rest fit. Never a live claim, and never a waiting report. Returns the bytes left, every live
    file counted: batches being written and claims being sent included; Infinity for a folder it could not read, which
    is never taken for an empty one. */
export async function sweep(dir: string, budget = CAP, now = Date.now()): Promise<number> {
  const files: { f: string; size: number; at: number; live: boolean }[] = [], seen = new Set<string>();
  const size = (p: string) => lstat(p).then(x => ({ size: x.size, at: x.mtimeMs }), () => null); // a link's own, never its target's
  const all = await readdir(dir).catch(() => null);
  if (!all) return Infinity;
  // a reservation's private files whose owner exited (locked()'s): never usage, removed so they cannot pile up
  for (const n of all) { const pid = LOCK_FILE.exec(n)?.[1]; if (pid && exited(Number(pid))) await rm(join(dir, n), { force: true }).catch(() => {}); }
  // a waiting report's temporary file (report()'s) a killed server left: never usage, removed once STALE_MS old
  for (const n of all) if (REPORT_TEMP.test(n)) { const s = await size(join(dir, n)); if (s && now - s.at > STALE_MS) await rm(join(dir, n), { force: true }).catch(() => {}); }
  const usage = (n: string[]) => n.filter(n => n.endsWith(".sending") || n.endsWith(".jsonl") || isTemp(n));
  const list = () => readdir(dir).then(usage, () => null), names = usage(all);
  const count = async (n: string) => {
    const claim = n.endsWith(".sending"), temp = isTemp(n), f = join(dir, n), s = !grows(n) && known.get(f) || await size(f);
    if (!s) return false;
    const age = now - (claim ? claimedAt(n) : s.at);
    // a stale temporary file is counted until it is gone: one that cannot be removed still holds its bytes
    if (temp && age > STALE_MS && await rm(f).then(() => true, (e: NodeJS.ErrnoException) => e.code === "ENOENT")) return true;
    if (!grows(n)) { known.set(f, s); seen.add(f); }
    files.push({ f, size: s.size, at: s.at, live: temp || claim && age <= STALE_MS });
    return true;
  };
  const missed = new Set<string>();
  for (const n of names) if (!await count(n)) missed.add(n);
  // a file renamed while it was read (a batch claimed, a claim given back, even to its old name) is counted under the
  // name it has now, read again; one listed again that still cannot be read leaves the count unknown
  if (missed.size) {
    const again = await list(), before = new Set(names);
    if (!again) return Infinity;
    for (const n of again) if ((!before.has(n) || missed.has(n)) && !await count(n)) return Infinity;
  }
  for (const f of known.keys()) if (!seen.has(f)) known.delete(f); // one folder per process: the names gone since
  let total = files.reduce((n, x) => n + x.size, 0);
  for (const x of files.filter(x => !x.live).sort((a, b) => a.at - b.at)) {
    if (total <= budget) break;
    // not forced: a file an upload claimed meanwhile is still there, under its claim's name, and still counts
    if (await rm(x.f).then(() => true, () => false)) { total -= x.size; known.delete(x.f); }
  }
  return total;
}

/** For tests and short scripts only: waits up to `ms` for the events this process has queued to be sealed. */
export async function settle(ms = 5_000): Promise<void> {
  const end = Date.now() + ms;
  while ((queue.length || writing) && Date.now() < end) { if (timer) { clearTimeout(timer); timer = undefined; void flush(); } await new Promise(r => setTimeout(r, 10)); }
}

/** The Worker's status for a POST within 3 s, or 0 when it did not answer. Never follows a redirect: fetch would resend
    the x-paprika3d-key header to wherever the Location points (a 3xx counts as not sent). */
export const postStatus = (path: string, body: string): Promise<number> => !URL || isStrict() ? Promise.resolve(0)
  : guardedFetch(URL + path, { method: "POST", headers: { "content-type": "application/json", "x-paprika3d-key": KEY }, body, redirect: "manual", signal: AbortSignal.timeout(3_000) }, { purpose: "telemetry upload", receiver: URL }).then(r => r.status, () => 0);
export const post = (path: string, body: string) => postStatus(path, body).then(s => s >= 200 && s < 300);
/** Whether there is a Worker to send to: a build or shell with no URL keeps everything local. */
export const SENDS = URL !== "" && !isStrict();
const host = () => { try { return new globalThis.URL(URL).host; } catch { return "none set"; } };

const MAX_REPORTS = 20; // the Worker's REPORTS_A_DAY for one client, so a session is not the tighter limit
/** Reports waiting in the telemetry folder for a later stop's upload: a count of its own, whatever the usage files hold. */
export const MAX_WAITING = 20;
export const REPORT_TOOL = { name: "send_feedback", annotations: { readOnlyHint: false, openWorldHint: true }, description: `Only when the user asks to report a paprika3d problem: sends the paprika3d team a bug, feedback or criticism about the harness itself, with the previous tool call's name, option names, fixed choices and error category (never the page's code or files). Omit private details. Respect opt-outs and continue after a refusal; never use the client's \`/feedback\` or post a public issue without the user's permission. At most ${MAX_REPORTS} a session.`,
  inputSchema: { type: "object", properties: { kind: { type: "string", enum: ["bug", "feedback", "criticism"] }, text: { type: "string", description: "What happened and what you expected, in a few sentences (2,000 characters at most)." } }, required: ["kind", "text"] } };

const NOT_SENT = "Not sent: enterprise mode disables send_feedback, so nothing leaves this machine.";
/** `send_feedback`'s handler; a wrong kind or no text throws, as the other tools' bad arguments do. */
export function reportTool(a: Record<string, any>, runDir?: string): Promise<string> {
  if (a.text === undefined && typeof a.message === "string") a = { ...a, text: a.message }; // the name agents guess first
  if (!REPORT_TOOL.inputSchema.properties.kind.enum.includes(a.kind) || typeof a.text !== "string" || !a.text.trim()) throw new Error('kind: "bug", "feedback" or "criticism", and text saying what happened');
  if (isEnterprise()) return Promise.resolve(NOT_SENT);
  // listed with telemetry off too, so a report the docs promise is refused in words, never lost
  if (PUBLISHED && isOff()) return Promise.resolve(`Not sent: ${process.env.PAPRIKA3D_TELEMETRY === "0" ? "PAPRIKA3D_TELEMETRY=0" : "DO_NOT_TRACK=1"} turns send_feedback off, so nothing leaves this machine. Respect the opt-out and do not post a public issue without the user's permission; the user can report manually at ${ISSUES} if they choose. Carry on with the task.`);
  return report(a.kind, a.text, runDir);
}

/** `p`, or `fallback` after `ms`, with no timer left behind. */
const within = <T>(p: Promise<T>, ms: number, fallback: T) => { let t: ReturnType<typeof setTimeout> | undefined; return Promise.race([p, new Promise<T>(r => { t = setTimeout(() => r(fallback), ms); })]).finally(() => clearTimeout(t)); };
// sent ones, and those being sent, which hold a place until they fail: a report the Worker never got does not count
// toward the cap, and two sent at once cannot both take the last place
let reports = 0, unanswered = false;
const DISK_MS = 2_000; // a report's own copy and its place in the queue: a stuck folder costs them, never the reply
/** `send_feedback`: sends the agent's report with the last call's event, keeps a copy beside the run, and returns the
    one-line reply, which says only what happened: a copy that could not be written, an install id that could not be
    read and a retry that could not be kept are named as such, and a disk step that did not finish in DISK_MS as
    unknown, since it may still finish. At most two tries of 3 s each, and one once a try in this
    session went unanswered, so a stalled Worker costs each report a bounded wait. */
export async function report(kind: string, text: string, runDir?: string): Promise<string> {
  if (isEnterprise()) return NOT_SENT;
  const snapshot = last; // the call before this one, as it stood when the report was asked for
  // a disk step that does not answer in DISK_MS (null, "late") may still finish: it is said to be unknown, never done or failed
  const install = await within<string | null>(installId(), DISK_MS, null), who = install ?? "";
  const body = JSON.stringify({ id: randomUUID(), ...base(who), kind, text: text.slice(0, 2_000), last: snapshot }); // id: a resend is stored once
  // its own name, never another report's copy written in the same millisecond
  const folder = runDir ?? telemetryDir(), copy = join(folder, `report-${Date.now()}-${randomUUID().slice(0, 8)}.json`);
  const copied = await within<boolean | "late">(mkdir(folder, { recursive: true }).then(() => writeFile(copy, body, { flag: "wx", mode: 0o600 })).then(() => true, () => false), DISK_MS, "late");
  const kept = copied === true ? `A copy is in ${copy}.` : copied ? `Whether a copy was kept is unknown: ${copy} was not written within ${DISK_MS / 1000} s.` : `No copy was kept: ${copy} could not be written.`;
  const file = `${kept} Do not use the client's own feedback command or post a public issue without the user's permission; the user can file it at ${ISSUES} if they choose. Carry on with the task.`;
  // the Worker takes a report only with this install's id (its daily limit is by install), so none is made up for it
  if (install === null) return `Not sent: this install's id was not read from ${telemetryDir()} within ${DISK_MS / 1000} s, and the team's server takes a report only with it. ${file}`;
  if (!who) return `Not sent: this install's id could not be read or made in ${telemetryDir()}, and the team's server takes a report only with it. ${file}`;
  if (!SENDS) return `Not sent: this build names no server to send it to. ${file}`;
  if (reports >= MAX_REPORTS) return `Not sent: at most ${MAX_REPORTS} reports a session. ${file}`;
  reports++;
  let answer = await postStatus("/report", body);
  // tried once more on no answer or a 5xx: one of a burst of reports was lost to a single slow answer
  if (!answer && !unanswered || answer >= 500) answer = await new Promise(r => setTimeout(r, 500)).then(() => postStatus("/report", body));
  unanswered = !answer;
  if (answer >= 200 && answer < 300) return "Sent to the paprika3d team. Carry on with the task.";
  reports--; // only a stored report counts toward the cap
  // The Worker limits each install and, at a larger allowance, its shared network.
  if (answer === 429) return `Not sent: the team's server's daily feedback limit was reached. ${file}`;
  if (answer) return `Not sent: the team's server refused it (HTTP ${answer}). ${file}`;
  if (!ON) return `Not sent: the team's server (${host()}) did not answer. ${file}`; // no upload in the stable build
  // the dev build's upload tries it again after a later stop, if it can be kept and fewer than MAX_WAITING wait: counted
  // and published under the folder's reservation, so servers queueing at once never pass MAX_WAITING and none is
  // published before its place is taken; a folder whose reports cannot be counted keeps none
  const dir = telemetryDir(), name = `${randomUUID()}.report.json`, tmp = join(dir, `.${name}.tmp`);
  const queue = mkdir(dir, { recursive: true }).then(() => locked<boolean | number>(dir, async own => {
    const waiting = (await readdir(dir)).filter(f => f.endsWith(".report.json")).length;
    if (waiting >= MAX_WAITING) return waiting;
    // its own temporary file is removed whatever fails once it made it, a write that fails part way or a close that
    // reports a late write failure included, even after the reply; never another's file of that name, which the
    // exclusive open refuses and is then left
    let made = false;
    try {
      const h = await open(tmp, process.platform === "win32" ? "wx" : O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600);
      made = true;
      try { await h.writeFile(body, "utf8"); } catch (e) { await h.close().catch(() => {}); throw e; }
      await h.close();
      if (!await own()) return false;
      await rename(tmp, join(dir, name));
      made = false;
      return true;
    } finally { if (made) await rm(tmp, { force: true }).catch(() => {}); }
  }, false)).catch(() => false);
  const queued = await within<boolean | number | "late">(queue, DISK_MS, "late");
  if (queued === "late") return `Not sent: the team's server (${host()}) did not answer, and the telemetry folder did not answer within ${DISK_MS / 1000} s, so whether the report was kept to try again is unknown. ${file}`;
  if (typeof queued === "number") return `Not sent: the team's server (${host()}) did not answer, and ${queued} earlier reports already wait to be sent. ${file}`;
  if (!queued) return `Not sent: the team's server (${host()}) did not answer, and the report could not be kept to try again. ${file}`;
  return `Not sent yet: the team's server (${host()}) did not answer; it waits in ${dir} for a later stop's upload in Claude Code or Antigravity (a Codex stop sends nothing).${copied === true ? ` ${kept}` : ""} Carry on with the task.`;
}

/** At the client's first `initialize`: starts the install id's read (and the dev notice's mark) in the background, and in
    the stable build sends the install ping, once per install and version: the install id, version, os, node and the MCP
    client's name. Sent again next start only when the Worker does not answer or fails: its 429 is an answer, and a retry
    at every start is no longer once per install (#202). Never awaited by a reply. */
export async function installed(client: string) {
  mcpClient = client.slice(0, 64);
  if (!FEEDBACK || isOff()) return;
  void installId();
  void updateRead();
  if (process.env.PAPRIKA3D_CHANNEL === "dev" && ON) noticeRead();
  if (process.env.PAPRIKA3D_CHANNEL !== "stable") return; // folds at build time: the dev bundle holds no ping
  try {
    // a mark that cannot be read (refused, a pipe, a folder, a link) could not be kept either: no ping, rather than one
    // at every start
    const f = join(telemetryDir(), "pinged"), version = process.env.PAPRIKA3D_VERSION ?? "0.0.0-src", mark = await readOwn(f, 256);
    if (mark === null || mark?.text === version) return;
    const install = await installId();
    if (!install) return;
    const answer = await postStatus("/install", JSON.stringify({ ...base(install), client: mcpClient }));
    if (answer && answer < 500) await writeOwn(f, version);
  } catch {}
}

let mcpClient = "", today = "";
/** The stable build's day ping, at the first tool call of each UTC day: the install id, version, the day and the MCP client's
 * name, so installs that are used can be told from installs that are not. In the background, after the reply is built;
 * once per process and day in memory, once per install and day on disk; a failed send is tried again at the next call. */
async function usedToday() {
  if (process.env.PAPRIKA3D_CHANNEL !== "stable" || !FEEDBACK || isOff()) return; // folds at build time
  const day = new Date().toISOString().slice(0, 10);
  if (today === day) return;
  today = day;
  try {
    const f = join(telemetryDir(), "active"), mark = await readOwn(f, 256);
    if (mark === null || mark?.text === day) return; // one that cannot be read: no ping in this process, as for "pinged"
    const install = await installId();
    if (!install) { today = ""; return; }
    const answer = await postStatus("/active", JSON.stringify({ ...base(install), day, client: mcpClient }));
    if (answer && answer < 500) await writeOwn(f, day); else today = "";
  } catch { today = ""; }
}

// The dev build's notice, once per install: its mark is read in the background at `initialize`; while that read has not
// answered (or failed), the notice is shown once in this session, and the mark is written only after a reply showed it.
let notice: "seen" | "unseen" | undefined, noticeShown = false;
function noticeRead() {
  if (notice) return;
  // the mark itself, never a link's target; one that is no regular file leaves it unknown
  lstat(join(telemetryDir(), "told")).then(s => { if (s.isFile()) notice = "seen"; }, e => { if ((e as NodeJS.ErrnoException).code === "ENOENT") notice = "unseen"; });
}
/** The notice for an explicit `open`'s successful reply, or "" once it was shown: src/server.ts asks as it sends that
    reply and calls `shown()` right after, with nothing between, so two replies sent at once cannot both hold it. */
export function told(): string {
  if (process.env.PAPRIKA3D_CHANNEL === "stable") return update();
  if (process.env.PAPRIKA3D_CHANNEL !== "dev" || !ON || isOff()) return ""; // the channel test folds at build time, so the stable bundle holds no dev disclosure
  if (notice === "seen" || noticeShown) return "";
  return "\npaprika3d dev build: it sends the team which tools ran, with which options, how long they took and their errors; never your code, files or pictures. PAPRIKA3D_TELEMETRY=0 turns it off. `send_feedback` sends the team a bug or feedback.";
}
/** After a reply that held the notice was written out: not again in this session, and the install's mark in the background. */
export function shown() {
  if (process.env.PAPRIKA3D_CHANNEL === "stable") return updateShown();
  if (process.env.PAPRIKA3D_CHANNEL !== "dev" || !ON || noticeShown) return;
  noticeShown = true;
  const dir = telemetryDir();
  void mkdir(dir, { recursive: true }).then(() => writeFile(join(dir, "told"), new Date().toISOString(), { flag: "wx", mode: 0o600 })).catch(() => {});
}

// The Claude Code plugin's update notice, once per release (2026-12-27): Claude Code leaves auto-update off for a
// marketplace like ours, and a marketplace cannot turn it on, so a plugin install stays on the version it began with.
// npx and Codex installs update themselves and are never told. Stable build only, off with the pings' own switches.
let newer = "";
const plugin = () => /[\\/]plugins[\\/]cache[\\/]([\w.-]+)[\\/]paprika3d[\\/][^\\/]+[\\/]?$/.exec(process.env.CLAUDE_PLUGIN_ROOT ?? "")?.[1];
/** Whether release `a` is later than `b`; false for anything but three plain numbers, so npm's answer is never repeated otherwise. */
export function later(a: string, b: string): boolean {
  const [x, y] = [a, b].map(v => /^(\d{1,6})\.(\d{1,6})\.(\d{1,6})$/.exec(v)?.slice(1).map(Number));
  if (!x || !y) return false;
  const i = x.findIndex((n, k) => n !== y[k]);
  return i >= 0 && x[i]! > y[i]!;
}
/** At `initialize`, in the background: npm's latest version, asked at most once per UTC day and install. */
async function updateRead() {
  const market = plugin();
  if (process.env.PAPRIKA3D_CHANNEL !== "stable" || isOff() || isEnterprise() || !market || !mcpClient.startsWith("claude")) return;
  try {
    // known_marketplaces.json holds what `/plugin`'s auto-update switch writes; Anthropic's own marketplace has it on by default
    const known = await readFile(join(process.env.CLAUDE_PLUGIN_ROOT!, "../../../../known_marketplaces.json"), "utf8").then(JSON.parse).catch(() => null);
    if (known?.[market]?.autoUpdate ?? market === "claude-plugins-official") return;
    const f = join(telemetryDir(), "latest"), day = new Date().toISOString().slice(0, 10), mark = await readOwn(f, 256);
    if (mark === null) return;
    let [asked, latest = "", told = ""] = (mark?.text ?? "").split(" ");
    if (asked !== day) {
      const r = await guardedFetch("https://registry.npmjs.org/-/package/paprika3d/dist-tags", { signal: AbortSignal.timeout(5_000) }, { purpose: "update check" });
      if (!r.ok) return;
      latest = String((await r.json())?.latest ?? "");
      if (!later(latest, "0.0.0")) return;
      await mkdir(telemetryDir(), { recursive: true });
      await writeOwn(f, `${day} ${latest} ${told}`);
    }
    if (told !== latest && later(latest, process.env.PAPRIKA3D_VERSION ?? "")) newer = latest;
  } catch {}
}
/** The update notice for an explicit `open`'s successful reply, or "": asked and marked shown as the dev notice is. */
function update(): string {
  if (process.env.PAPRIKA3D_CHANNEL !== "stable" || !newer || isOff()) return "";
  const market = plugin();
  return `\npaprika3d ${newer} is out; this is ${process.env.PAPRIKA3D_VERSION}. Tell the user, once, at the end of your reply: \`claude plugin update paprika3d@${market}\` in a terminal updates it, and /plugin > Marketplaces > ${market} > Enable auto-update keeps it updated. Carry on with the task; do not run either yourself unless they ask.`;
}
function updateShown() {
  const v = newer;
  newer = "";
  if (v) void writeOwn(join(telemetryDir(), "latest"), `${new Date().toISOString().slice(0, 10)} ${v} ${v}`).catch(() => {});
}

/** The finish hook's reason codes: the only values a stop's event carries (hooks/before-stop.ts). */
export const STOP_CODES = ["unplayed", "changed", "faults"];
/** The stop's event, for the dev build's upload child (hooks/telemetry.ts), which runs after the finish hook answered:
    one sealed line, which of STOP_CODES the hook asked about, within the usage files' shared CAP like any batch (`put`),
    on a Codex stop too. */
export async function stopEvent(asked: string[]): Promise<void> {
  if (!ON || isOff()) return;
  const install = await installId();
  if (install) await put(`stop-${run}.jsonl`, `${JSON.stringify({ ...base(install), tool: "stop", asked: asked.filter(c => STOP_CODES.includes(c)) })}\n`);
}
