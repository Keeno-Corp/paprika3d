// The project's harness state, `<cwd>/paprika3d/state.json`: the issued contract, the iteration count, how to reach
// the running server and the last 200 runs. The hook's CLI and the MCP server both write it, so every change is a
// read-modify-write under a lock (`locked`), and the file is replaced by rename so a reader never sees half of it.
import { chmodSync, existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, renameSync, rmdirSync, rmSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir, hostname } from "node:os";
import { basename, dirname, join } from "node:path";
import { checksDigest } from "./fingerprint.ts";

/** One harness run, as kept in state.json; a check whose sources did not change while it ran also gives the ids of its
    failing keypoints, which become the last check. */
export interface RunEntry { ts: string; kind: string; passed: number; failed: number; durationMs: number; failing?: string[] }

/** The whole state.json. */
export interface State {
  contractHash: string | null;
  issued: string | null;
  lastFingerprint: string | null;
  /** The last check's sources and failing keypoint ids, and whether that set differs from the check before it (decided
      under the lock, so overlapping checks each compare with the one written just before): the after-edit hook skips
      sources already checked and wakes the agent only when `changed`. `checks`: the check file it ran, left out when it
      ran none (a fault recheck alone), so a changed, broken or removed check file is not taken for checked. */
  lastCheck: { fingerprint: string; failing: string[]; changed: boolean; checks?: Checks } | null;
  iterations: number;
  url: string | null;
  command: string | null;
  server: { port: number; token: string } | null;
  /** Every game `open` opened here, by its `game` name ("main" too, whose url, command and server also stay at the top
      level): the after-edit hook checks the one this session opened (`run`, its run folder when opened), through its
      server. A game whose server is gone keeps its url, as the top-level fields do. */
  games?: Record<string, GameEntry>;
  runs: RunEntry[];
}

/** The check file a check ran (game-tests.json or game-contract.json) and the sha256 of the bytes it read (`digest` in
    fingerprint.ts): that file is no source, so the source fingerprint says nothing of it. `page`: the page whose saved
    checks ran (`pageOf`), since the checks saved on another page of the same file did not. */
export interface Checks { file: string; digest: string; page?: string }

/** One open game in state.json: how to load its page, the server it is open in, its run folder and its page (`pageOf`). */
export interface GameEntry { url: string | null; command: string | null; server: { port: number; token: string } | null; run?: string; at?: string; page?: string }

/** $PAPRIKA3D_HOME, else ~/.paprika3d: issued contracts, the asset catalog and the model cache. */
export function harnessHome(): string {
  return process.env.PAPRIKA3D_HOME || join(homedir(), ".paprika3d");
}

const MAX_RUNS = 200;
const LOCK_WAIT_MS = 10_000;

/** What a lock's holder may write. */
export interface Held {
  /** this hold's own name: `<pid>-<random>` */
  token: string;
  /** whether the lock was held by another when first tried: what the caller compared before asking may have changed since */
  waited: boolean;
  /** Writes `data` to a temp file of this hold's own (`tmp`, by default beside the lock), newly made and its owner's
      alone, and returns the step that renames it over `path`, which refuses once the lock is no longer this hold's. A
      file that was there keeps its permissions; one made here stays its owner's alone. A temp never renamed is removed. */
  stage(path: string, data: string, tmp?: string): () => void;
}

// the updates this process has started and not finished, for a server that is closing (drainWrites)
const pending = new Set<Promise<unknown>>();
/** Counts `p` among the writes a closing server waits for: every `locked` call, and a change of more than one locked
    step (a contract's file, then the state that counts from it), whose later step has not started when the first ends. */
export function pendingWrite<T>(p: Promise<T>): Promise<T> {
  const done = () => { pending.delete(p); };
  pending.add(p);
  p.then(done, done);
  return p;
}
/** Resolves once every write this process has started has ended, those begun while it waited too, so a closing server
    loses no run it recorded. */
export const drainWrites = async (): Promise<void> => { while (pending.size) await Promise.allSettled([...pending]); };

/** Who holds `lock`, for the error at the deadline, or "" when nobody does now. A holder that is provably dead (its
    process is gone from this machine: ESRCH) is removed first, by the one file name seen and a plain rmdir, never the
    folder with what is in it: a newer owner's file has another name. A lock file of an earlier paprika3d, a file the
    lock did not write (another name, a link, a pid that is not its name's) and another machine's are never removed,
    whatever their age: the wait ends in an error. */
function holder(lock: string): string {
  const code = (e: unknown) => (e as NodeJS.ErrnoException).code;
  let names: string[];
  try {
    if (!lstatSync(lock).isDirectory()) return "a lock file of an earlier paprika3d"; // a link too: never read through
    names = readdirSync(lock);
  } catch (e) { return code(e) === "ENOENT" ? "" : "a lock file of an earlier paprika3d"; }
  if (names.length > 1) return "more than one owner";
  // empty: its owner let go, or died between its two steps. The next rename takes it; the rmdir is for Windows, where a
  // rename replaces no folder, and removes nothing a new owner has taken meanwhile (its folder is not empty)
  if (!names.length) { try { rmdirSync(lock); } catch {} return ""; }
  // only a file `hold` wrote is ever removed: a plain file named `<pid>-<16 hex>` that names the same pid and this machine
  const own = join(lock, names[0]!), named = /^([1-9]\d*)-[0-9a-f]{16}$/.exec(names[0]!);
  if (!named) return "a file that is no paprika3d owner's";
  let o: { pid?: unknown; host?: unknown } | null;
  try {
    if (!lstatSync(own).isFile()) return "a file that is no paprika3d owner's";
    o = JSON.parse(readFileSync(own, "utf8"));
  } catch (e) { return code(e) === "ENOENT" ? "" : "an owner file that is not JSON"; }
  const pid = Number(named[1]);
  if (o?.host !== hostname() || o?.pid !== pid) return "an owner this machine cannot check";
  try { process.kill(pid, 0); }
  catch (e) {
    if (code(e) !== "ESRCH") return `process ${pid}`; // EPERM: alive, under another user
    try { unlinkSync(own); rmdirSync(lock); } catch {} // another waiter removed it first, or a new owner holds the folder
    return "";
  }
  return `process ${pid}`;
}

/** Runs `fn` while holding `<target>.lock`, and returns what it returns. The lock is a folder holding one file named
    for its owner: it is made under a name of its own with that file already in it and renamed to the lock's name, which
    takes the name only when it is free or an empty folder, so a lock that exists always says whose it is. `fn` runs to
    its end without giving way, so one process never waits on itself, and an uncontended call sets no timer; a held lock
    is tried again every 5 ms for 10 s (`holder` says what ends the wait early), then refused. */
export function locked<T>(target: string, fn: (held: Held) => T): Promise<T> {
  return pendingWrite(hold(target, fn));
}

const WIN_BUSY = new Set(["EPERM", "EACCES", "EBUSY"]);
const syncSleepBuf = new Int32Array(new SharedArrayBuffer(4));

/** Atomically replaces `path` with `tmp`. On Windows, MoveFileExW fails with EPERM/EACCES/EBUSY when another process
    momentarily holds `path` open for reading; retry briefly while still verifying lock ownership. */
export function renameAtomic(
  tmp: string,
  path: string,
  checkOwner: () => void,
  platform: NodeJS.Platform = process.platform,
  rename: (src: string, dst: string) => void = renameSync,
): void {
  const deadline = platform === "win32" ? Date.now() + 2000 : 0;
  for (let attempt = 0; ; attempt++) {
    checkOwner();
    try {
      rename(tmp, path);
      return;
    } catch (e) {
      const errCode = (e as NodeJS.ErrnoException).code ?? "";
      if (platform !== "win32" || !WIN_BUSY.has(errCode) || Date.now() >= deadline) throw e;
      if (attempt >= 8) Atomics.wait(syncSleepBuf, 0, 0, attempt < 24 ? 1 : 5);
    }
  }
}

async function hold<T>(target: string, fn: (held: Held) => T): Promise<T> {
  const lock = `${target}.lock`, token = `${process.pid}-${randomBytes(8).toString("hex")}`, staged = `${lock}.${token}`, own = join(lock, token);
  const drop = (dir: string) => { try { unlinkSync(join(dir, token)); rmdirSync(dir); } catch {} }; // its own file, then the folder only if empty
  mkdirSync(staged);
  let waited = false;
  try {
    writeFileSync(join(staged, token), JSON.stringify({ pid: process.pid, host: hostname() }));
    // held, or an earlier version's lock file; Windows refuses a rename onto a folder or busy target with EPERM/EACCES/EBUSY
    // (and MoveFileExW replaces an existing non-directory file/link instead of returning ENOTDIR, so check lstat first)
    const taken = ["ENOTEMPTY", "EEXIST", "ENOTDIR", ...process.platform === "win32" ? ["EPERM", "EACCES", "EBUSY"] : []];
    for (let deadline = 0; ;) {
      const existingNonDir = process.platform === "win32" && (() => {
        const st = lstatSync(lock, { throwIfNoEntry: false });
        return !!st && !st.isDirectory();
      })();
      if (!existingNonDir) {
        try { renameSync(staged, lock); break; }
        catch (e) { if (!taken.includes((e as NodeJS.ErrnoException).code ?? "")) throw e; }
      }
      waited = true;
      const by = holder(lock);
      if (Date.now() > (deadline ||= Date.now() + LOCK_WAIT_MS)) throw new Error(`${basename(target)} is locked: ${lock} (held by ${by || "an owner that changed at every try"}); remove it only when no other paprika3d is running here`);
      await new Promise(r => setTimeout(r, by ? 5 : 0));
    }
  } catch (e) { drop(staged); throw e; }
  const temps = new Set<string>();
  try {
    return fn({ token, waited, stage(path, data, tmp = `${target}.${token}.tmp`) {
      if (temps.has(tmp)) rmSync(tmp, { force: true }); // staged a second time in this hold, the first never renamed
      // private from its first byte, and never a file already there (wx): made with the default permissions, the temp
      // showed a private file's new bytes to other users, and the rename then gave the file those permissions
      writeFileSync(tmp, data, { flag: "wx", mode: 0o600 });
      temps.add(tmp);
      return () => {
        const checkOwner = () => {
          // a holder taken for dead (a process another machine or container cannot see) must not write over its successor's file
          if (!existsSync(own)) throw new Error(`${basename(path)} was not written: ${lock} is no longer this writer's`);
        };
        checkOwner();
        const had = statSync(path, { throwIfNoEntry: false });
        if (had) chmodSync(tmp, had.mode & 0o777); // as the write in place kept them
        renameAtomic(tmp, path, checkOwner);
      };
    } });
  } finally {
    for (const t of temps) rmSync(t, { force: true });
    drop(lock);
  }
}

const empty = (): State => ({ contractHash: null, issued: null, lastFingerprint: null, lastCheck: null, iterations: 0, url: null, command: null, server: null, runs: [] });
const file = (cwd: string) => join(cwd, "paprika3d", "state.json");

/** The current state, or an empty one when there is none yet (or it can't be read). */
export function readState(cwd: string): State {
  try {
    return { ...empty(), ...JSON.parse(readFileSync(file(cwd), "utf8")) };
  } catch {
    return empty();
  }
}

/** `<cwd>/paprika3d`, made on first use with a `.gitignore` of `*`, so the project's git never sees the runs and the
    agent need not edit the project's own .gitignore (a line of the skill and an edit per project). */
export function harnessDir(cwd: string): string {
  const dir = join(cwd, "paprika3d"), ignore = join(dir, ".gitignore");
  if (!existsSync(ignore)) {
    mkdirSync(dir, { recursive: true });
    // only as a new file (wx): a plain write went through a link whose file is not there yet, out of the project when
    // the link leads out. EEXIST: such a link, or another process made the file first
    try { writeFileSync(ignore, "*\n", { flag: "wx" }); } catch (e) { if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e; }
  }
  return dir;
}

/** Reads the state, lets `change` edit it in place, and writes it back, all under the lock. Returns the new state.
    `waited`: the lock was another's when first tried (`Held.waited`). */
export async function updateState(cwd: string, change: (s: State, waited: boolean) => void): Promise<State> {
  const path = file(cwd);
  harnessDir(cwd);
  return locked(path, (held) => {
    const s = readState(cwd);
    change(s, held.waited);
    held.stage(path, JSON.stringify(s, null, 2))();
    return s;
  });
}

/** Records one run: a fingerprint that differs from the last run's starts a new iteration. Returns the new state.
    `checks`: the check file the run's `failing` set came from (none named for a fault recheck alone), which becomes the
    last check only while `current()`, asked under the lock, says the run is still of the project as it is (the file
    holds those bytes, the sources are the ones it ran). A run it refuses is kept without its failing set and counts
    nothing: it neither starts an iteration nor takes the count back to sources since replaced (a late check of A after
    B's check counted A again, and the next run of B once more); the run of the sources as they are counts them.
    `current` is told whether the lock was waited for, when the sources too may have changed since the caller compared them. */
export function noteRun(cwd: string, fingerprint: string, run: RunEntry, checks?: Partial<Checks> & { current: (waited: boolean) => boolean }): Promise<State> {
  return updateState(cwd, (s, waited) => {
    const now = !checks || checks.current(waited);
    if (now) { if (s.lastFingerprint !== fingerprint) s.iterations++; s.lastFingerprint = fingerprint; }
    const failing = now ? run.failing : undefined;
    if (failing) setLastCheck(s, fingerprint, failing, checks?.file === undefined || checks.digest === undefined ? undefined : checks as Checks);
    s.runs = [...s.runs, failing === run.failing ? run : { ...run, failing }].slice(-MAX_RUNS);
  });
}

/** When the last check among the kept runs was recorded, or undefined with none: it tells a check recorded since a state
    was read from the one that state held, which the last check itself cannot (the same bytes checked again give the same). */
const checkedAt = (s: State) => [...s.runs].reverse().find(r => r.failing)?.ts;

/** Forgets the last check of `file`, found gone or broken since `seen` was read, under the lock. The check `seen` held is
    forgotten even when the file holds its bytes again (put back during the wait for the lock): no check ran after the
    error, so those bytes are checked again. One recorded since is kept while the file still holds the bytes it ran. */
export function forgetCheck(cwd: string, file: string, seen: State): Promise<State> {
  return updateState(cwd, (s) => {
    const c = s.lastCheck?.checks;
    if (c?.file === file && (checkedAt(s) === checkedAt(seen) || checksDigest(cwd, file) !== c.digest)) s.lastCheck = null;
  });
}

/** Records a check's failing set inside an update, with whether it differs from the set it replaces. */
export function setLastCheck(s: State, fingerprint: string, failing: string[], checks?: Checks) {
  const before = s.lastCheck?.failing ?? [];
  s.lastCheck = { fingerprint, failing, changed: before.length !== failing.length || !failing.every(id => before.includes(id)),
    ...checks && { checks: { file: checks.file, digest: checks.digest, ...checks.page !== undefined && { page: checks.page } } } };
}

/** A newly issued contract starts counting iterations again. `current`, asked under the lock: whether the project still
    holds that contract; one replaced since (a later issue) leaves the state as its own issue wrote it. */
export function issueContract(cwd: string, contractHash: string, issued: string, current?: () => boolean): Promise<State> {
  return updateState(cwd, (s) => {
    if (current && !current()) return;
    Object.assign(s, { contractHash, issued, lastFingerprint: null, lastCheck: null, iterations: 0 });
  });
}

/** What one harness run records in run.json. `edit` is the Claude Code edit that triggered it, when the hook ran it. */
export interface Run {
  cwd: string;
  kind: string; // "check", "perf" or "optimize"
  picture: string; // the run's picture (`look` or `kp-*.png`) in paprika3d/runs/<ts>/, or that folder itself when the run took none
  contractHash: string | null;
  passed: number;
  failed: number;
  outcomes: unknown[];
  perf?: unknown;
  switches?: unknown;
  durationMs: number;
  iteration: number;
  elapsedMs: number;
  fingerprint: string;
  /** what a check's page drew on (`drewOn` in browser.ts): a WebGPURenderer's backend, the GPU, the WebGPU adapter */
  drew?: { renderer: string; gpu: string; adapter: string; software: boolean };
  edit?: { ref: string; file: string; time: string; session: string };
}

/** Writes the run's run.json beside its picture, or inside its run folder when it took none. */
export function recordRun(r: Run) {
  const end = new Date(), { cwd: _, ...detail } = r;
  writeFileSync(join(statSync(r.picture, { throwIfNoEntry: false })?.isDirectory() ? r.picture : dirname(r.picture), "run.json"),
    JSON.stringify({ ...detail, start: new Date(end.getTime() - r.durationMs).toISOString(), end: end.toISOString() }, null, 2));
}
