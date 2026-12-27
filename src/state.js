import { chmodSync, existsSync, lstatSync, mkdirSync, readdirSync as readdirSync2, readFileSync as readFileSync2, renameSync, rmdirSync, rmSync, statSync as statSync2, unlinkSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir, hostname } from "node:os";
import { basename, dirname, join as join2 } from "node:path";

import { closeSync, openSync, readdirSync, readFileSync, readSync, realpathSync, statSync } from "node:fs";
import { extname, join, sep } from "node:path";
import { createHash } from "node:crypto";
var digest = (bytes) => createHash("sha256").update(bytes).digest("hex"), checksDigest = (cwd, file) => {
  try {
    return digest(readFileSync(join(cwd, file)));
  } catch {
    return;
  }
}, CHUNK = Buffer.allocUnsafe(65536);

function harnessHome() {
  return process.env.PAPRIKA3D_HOME || join2(homedir(), ".paprika3d");
}
var MAX_RUNS = 200, LOCK_WAIT_MS = 1e4, pending = /* @__PURE__ */ new Set;
function pendingWrite(p) {
  let done = () => {
    pending.delete(p);
  };
  return pending.add(p), p.then(done, done), p;
}
var drainWrites = async () => {
  while (pending.size)
    await Promise.allSettled([...pending]);
};
function holder(lock) {
  let code = (e) => e.code, names;
  try {
    if (!lstatSync(lock).isDirectory())
      return "a lock file of an earlier paprika3d";
    names = readdirSync2(lock);
  } catch (e) {
    return code(e) === "ENOENT" ? "" : "a lock file of an earlier paprika3d";
  }
  if (names.length > 1)
    return "more than one owner";
  if (!names.length) {
    try {
      rmdirSync(lock);
    } catch {}
    return "";
  }
  let own = join2(lock, names[0]), named = /^([1-9]\d*)-[0-9a-f]{16}$/.exec(names[0]);
  if (!named)
    return "a file that is no paprika3d owner's";
  let o;
  try {
    if (!lstatSync(own).isFile())
      return "a file that is no paprika3d owner's";
    o = JSON.parse(readFileSync2(own, "utf8"));
  } catch (e) {
    return code(e) === "ENOENT" ? "" : "an owner file that is not JSON";
  }
  let pid = Number(named[1]);
  if (o?.host !== hostname() || o?.pid !== pid)
    return "an owner this machine cannot check";
  try {
    process.kill(pid, 0);
  } catch (e) {
    if (code(e) !== "ESRCH")
      return `process ${pid}`;
    try {
      unlinkSync(own), rmdirSync(lock);
    } catch {}
    return "";
  }
  return `process ${pid}`;
}
function locked(target, fn) {
  return pendingWrite(hold(target, fn));
}
var WIN_BUSY = /* @__PURE__ */ new Set(["EPERM", "EACCES", "EBUSY"]), syncSleepBuf = new Int32Array(new SharedArrayBuffer(4));
function renameAtomic(tmp, path, checkOwner, platform = process.platform, rename = renameSync) {
  let deadline = platform === "win32" ? Date.now() + 2000 : 0;
  for (let attempt = 0;; attempt++) {
    checkOwner();
    try {
      rename(tmp, path);
      return;
    } catch (e) {
      let errCode = e.code ?? "";
      if (platform !== "win32" || !WIN_BUSY.has(errCode) || Date.now() >= deadline)
        throw e;
      if (attempt >= 8)
        Atomics.wait(syncSleepBuf, 0, 0, attempt < 24 ? 1 : 5);
    }
  }
}
async function hold(target, fn) {
  let lock = `${target}.lock`, token = `${process.pid}-${randomBytes(8).toString("hex")}`, staged = `${lock}.${token}`, own = join2(lock, token), drop = (dir) => {
    try {
      unlinkSync(join2(dir, token)), rmdirSync(dir);
    } catch {}
  };
  mkdirSync(staged);
  let waited = !1;
  try {
    writeFileSync(join2(staged, token), JSON.stringify({ pid: process.pid, host: hostname() }));
    let taken = ["ENOTEMPTY", "EEXIST", "ENOTDIR", ...process.platform === "win32" ? ["EPERM", "EACCES", "EBUSY"] : []];
    for (let deadline = 0;; ) {
      if (!(process.platform === "win32" && (() => {
        let st = lstatSync(lock, { throwIfNoEntry: !1 });
        return !!st && !st.isDirectory();
      })()))
        try {
          renameSync(staged, lock);
          break;
        } catch (e) {
          if (!taken.includes(e.code ?? ""))
            throw e;
        }
      waited = !0;
      let by = holder(lock);
      if (Date.now() > (deadline ||= Date.now() + LOCK_WAIT_MS))
        throw Error(`${basename(target)} is locked: ${lock} (held by ${by || "an owner that changed at every try"}); remove it only when no other paprika3d is running here`);
      await new Promise((r) => setTimeout(r, by ? 5 : 0));
    }
  } catch (e) {
    throw drop(staged), e;
  }
  let temps = /* @__PURE__ */ new Set;
  try {
    return fn({ token, waited, stage(path, data, tmp = `${target}.${token}.tmp`) {
      if (temps.has(tmp))
        rmSync(tmp, { force: !0 });
      return writeFileSync(tmp, data, { flag: "wx", mode: 384 }), temps.add(tmp), () => {
        let checkOwner = () => {
          if (!existsSync(own))
            throw Error(`${basename(path)} was not written: ${lock} is no longer this writer's`);
        };
        checkOwner();
        let had = statSync2(path, { throwIfNoEntry: !1 });
        if (had)
          chmodSync(tmp, had.mode & 511);
        renameAtomic(tmp, path, checkOwner);
      };
    } });
  } finally {
    for (let t of temps)
      rmSync(t, { force: !0 });
    drop(lock);
  }
}
var empty = () => ({ contractHash: null, issued: null, lastFingerprint: null, lastCheck: null, iterations: 0, url: null, command: null, server: null, runs: [] }), file = (cwd) => join2(cwd, "paprika3d", "state.json");
function readState(cwd) {
  try {
    return { ...empty(), ...JSON.parse(readFileSync2(file(cwd), "utf8")) };
  } catch {
    return empty();
  }
}
function harnessDir(cwd) {
  let dir = join2(cwd, "paprika3d"), ignore = join2(dir, ".gitignore");
  if (!existsSync(ignore)) {
    mkdirSync(dir, { recursive: !0 });
    try {
      writeFileSync(ignore, `*
`, { flag: "wx" });
    } catch (e) {
      if (e.code !== "EEXIST")
        throw e;
    }
  }
  return dir;
}
async function updateState(cwd, change) {
  let path = file(cwd);
  return harnessDir(cwd), locked(path, (held) => {
    let s = readState(cwd);
    return change(s, held.waited), held.stage(path, JSON.stringify(s, null, 2))(), s;
  });
}
function noteRun(cwd, fingerprint, run, checks) {
  return updateState(cwd, (s, waited) => {
    let now = !checks || checks.current(waited);
    if (now) {
      if (s.lastFingerprint !== fingerprint)
        s.iterations++;
      s.lastFingerprint = fingerprint;
    }
    let failing = now ? run.failing : void 0;
    if (failing)
      setLastCheck(s, fingerprint, failing, checks?.file === void 0 || checks.digest === void 0 ? void 0 : checks);
    s.runs = [...s.runs, failing === run.failing ? run : { ...run, failing }].slice(-MAX_RUNS);
  });
}
var checkedAt = (s) => [...s.runs].reverse().find((r) => r.failing)?.ts;
function forgetCheck(cwd, file, seen) {
  return updateState(cwd, (s) => {
    let c = s.lastCheck?.checks;
    if (c?.file === file && (checkedAt(s) === checkedAt(seen) || checksDigest(cwd, file) !== c.digest))
      s.lastCheck = null;
  });
}
function setLastCheck(s, fingerprint, failing, checks) {
  let before = s.lastCheck?.failing ?? [];
  s.lastCheck = {
    fingerprint,
    failing,
    changed: before.length !== failing.length || !failing.every((id) => before.includes(id)),
    ...checks && { checks: { file: checks.file, digest: checks.digest, ...checks.page !== void 0 && { page: checks.page } } }
  };
}
function issueContract(cwd, contractHash, issued, current) {
  return updateState(cwd, (s) => {
    if (current && !current())
      return;
    Object.assign(s, { contractHash, issued, lastFingerprint: null, lastCheck: null, iterations: 0 });
  });
}
function recordRun(r) {
  let end = /* @__PURE__ */ new Date, { cwd: _, ...detail } = r;
  writeFileSync(join2(statSync2(r.picture, { throwIfNoEntry: !1 })?.isDirectory() ? r.picture : dirname(r.picture), "run.json"), JSON.stringify({ ...detail, start: new Date(end.getTime() - r.durationMs).toISOString(), end: end.toISOString() }, null, 2));
}
export {
  drainWrites,
  forgetCheck,
  harnessDir,
  harnessHome,
  issueContract,
  locked,
  noteRun,
  pendingWrite,
  readState,
  recordRun,
  renameAtomic,
  setLastCheck,
  updateState
};
