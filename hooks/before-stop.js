import { createRequire } from "node:module";
var __create = Object.create;
var { getPrototypeOf: __getProtoOf, defineProperty: __defProp, getOwnPropertyNames: __getOwnPropNames } = Object;
var __hasOwnProp = Object.prototype.hasOwnProperty;
function __accessProp(key) {
  return this[key];
}
var __toESMCache_node, __toESMCache_esm, __toESM = (mod, isNodeMode, target) => {
  var canCache = mod != null && typeof mod === "object";
  if (canCache) {
    var cache = isNodeMode ? __toESMCache_node ??= /* @__PURE__ */ new WeakMap : __toESMCache_esm ??= /* @__PURE__ */ new WeakMap, cached = cache.get(mod);
    if (cached)
      return cached;
  }
  target = mod != null ? __create(__getProtoOf(mod)) : {};
  let to = isNodeMode || !mod || !mod.__esModule || !__hasOwnProp.call(mod, "default") ? __defProp(target, "default", { value: mod, enumerable: !0 }) : target;
  if (mod && typeof mod === "object" || typeof mod === "function") {
    for (let key of __getOwnPropNames(mod))
      if (!__hasOwnProp.call(to, key))
        __defProp(to, key, {
          get: __accessProp.bind(mod, key),
          enumerable: !0
        });
  }
  if (canCache)
    cache.set(mod, to);
  return to;
};
var __commonJS = (cb, mod) => () => (mod || cb((mod = { exports: {} }).exports, mod), mod.exports);
var __returnValue = (v) => v;
function __exportSetter(name, newValue) {
  this[name] = __returnValue.bind(null, newValue);
}
var __export = (target, all) => {
  for (var name in all)
    __defProp(target, name, {
      get: all[name],
      enumerable: !0,
      configurable: !0,
      set: __exportSetter.bind(all, name)
    });
};
var __esm = (fn, res, err) => () => {
  if (fn)
    try {
      res = fn(fn = 0);
    } catch (e) {
      err = [e];
    }
  if (err)
    throw err[0];
  return res;
};
var __require = /* @__PURE__ */ createRequire(import.meta.url);

import { closeSync as closeSync2, openSync as openSync2, readdirSync as readdirSync2, readFileSync as readFileSync2, readSync as readSync2, realpathSync, statSync as statSync2 } from "node:fs";
import { extname, join as join2, sep as sep2 } from "node:path";
import { createHash } from "node:crypto";
function hashFile(h, file) {
  let fd = openSync2(file, "r");
  try {
    for (let n;(n = readSync2(fd, CHUNK, 0, CHUNK.length, null)) > 0; )
      h.update(CHUNK.subarray(0, n));
  } finally {
    closeSync2(fd);
  }
}
function fingerprints(cwd, { assets = !1 } = {}) {
  let h = createHash("sha256"), ha = createHash("sha256");
  return sourceFiles(cwd, (path, binary) => {
    if (!binary) {
      h.update(`${path}\x00`), hashFile(h, join2(cwd, path)), h.update("\x00");
      return;
    }
    let st = statSync2(join2(cwd, path)), line = `${path}\x00${st.size}\x00${st.mtimeMs}\x00`;
    if (h.update(line), assets)
      ha.update(line);
  }), { sources: h.digest("hex"), assets: ha.digest("hex") };
}
function sourceFiles(cwd, visit) {
  let real, linked = /* @__PURE__ */ new Set, follow = (path) => {
    try {
      let st = statSync2(join2(cwd, path));
      if (!st.isDirectory())
        return { dir: !1, file: st.isFile() };
      let to = realpathSync(join2(cwd, path)), root = real ??= realpathSync(cwd);
      if (to === root || to.startsWith(root + sep2) || linked.has(to))
        return { dir: !1, file: !1 };
      return linked.add(to), { dir: !0, file: !1 };
    } catch {
      return { dir: !1, file: !1 };
    }
  }, walk = (rel) => {
    let entries = gone(() => readdirSync2(join2(cwd, rel), { withFileTypes: !0 }), rel !== "");
    if (!entries)
      return;
    entries.sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
    for (let e of entries) {
      let path = rel ? `${rel}/${e.name}` : e.name;
      if (SKIP_TOP.has(path) || isStoreCopy(e.name, entries) || /\.(md|log)$/i.test(e.name))
        continue;
      let { dir, file } = e.isSymbolicLink() ? follow(path) : { dir: e.isDirectory(), file: e.isFile() };
      if (dir) {
        if (!e.name.startsWith(".") && !SKIP_DIRS.has(e.name))
          walk(path);
      } else if (file)
        gone(() => visit(path, BINARY.has(extname(e.name).toLowerCase())));
    }
  };
  walk("");
}
function contentHashes(cwd, files) {
  let out = {}, add = (f) => {
    try {
      out[f] = createHash("sha1").update(readFileSync2(f)).digest("hex");
    } catch {}
  };
  if (files)
    for (let f of files)
      add(f);
  else
    sourceFiles(cwd, (path, binary) => {
      if (!binary)
        add(join2(cwd, path));
    });
  return out;
}
var SKIP_DIRS, SKIP_TOP, isStoreCopy = (name, entries) => name === "game-state.js" || name === "paprika-mp.js" || name === "paprika-mp.d.ts" || name === "physics-worker.js" && entries.some((e) => e.name === "game-state.js"), BINARY, digest = (bytes) => createHash("sha256").update(bytes).digest("hex"), checksDigest = (cwd, file) => {
  try {
    return digest(readFileSync2(join2(cwd, file)));
  } catch {
    return;
  }
}, CHUNK, fingerprint = (cwd) => fingerprints(cwd).sources, gone = (fn, skip = !0) => {
  try {
    return fn();
  } catch (e) {
    if (!skip || e.code !== "ENOENT")
      throw e;
  }
};
var init_fingerprint = __esm(() => {
  SKIP_DIRS = /* @__PURE__ */ new Set(["node_modules", "dist", "build", "paprika3d", "paprika-loop", "paprika-swarm"]), SKIP_TOP = /* @__PURE__ */ new Set(["paprika3d", "paprika-loop", "paprika-swarm", "geo.js", "fx.js", "fx.d.ts", "navmesh.js", "three-runtime.js", "game-contract.json", "game-tests.json", "game-runtime.json", "public/game-runtime.json"]), BINARY = /* @__PURE__ */ new Set([
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".bmp",
    ".ico",
    ".ktx2",
    ".basis",
    ".dds",
    ".hdr",
    ".exr",
    ".glb",
    ".gltf",
    ".bin",
    ".fbx",
    ".obj",
    ".blend",
    ".mp3",
    ".ogg",
    ".wav",
    ".m4a",
    ".mp4",
    ".webm",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".wasm",
    ".zip"
  ]), CHUNK = Buffer.allocUnsafe(65536);
});

import { chmodSync, existsSync as existsSync2, lstatSync, mkdirSync, readdirSync as readdirSync3, readFileSync as readFileSync3, renameSync, rmdirSync, rmSync, statSync as statSync3, unlinkSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir, hostname } from "node:os";
import { basename as basename2, dirname as dirname2, join as join3 } from "node:path";
function harnessHome() {
  return process.env.PAPRIKA3D_HOME || join3(homedir(), ".paprika3d");
}
function pendingWrite(p) {
  let done = () => {
    pending.delete(p);
  };
  return pending.add(p), p.then(done, done), p;
}
function holder(lock) {
  let code = (e) => e.code, names;
  try {
    if (!lstatSync(lock).isDirectory())
      return "a lock file of an earlier paprika3d";
    names = readdirSync3(lock);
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
  let own = join3(lock, names[0]), named = /^([1-9]\d*)-[0-9a-f]{16}$/.exec(names[0]);
  if (!named)
    return "a file that is no paprika3d owner's";
  let o;
  try {
    if (!lstatSync(own).isFile())
      return "a file that is no paprika3d owner's";
    o = JSON.parse(readFileSync3(own, "utf8"));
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
function renameAtomic(tmp, path, checkOwner, platform = process.platform, rename = renameSync) {
  let deadline = platform === "win32" ? Date.now() + 250 : 0;
  for (;; ) {
    checkOwner();
    try {
      rename(tmp, path);
      return;
    } catch (e) {
      let errCode = e.code ?? "";
      if (platform !== "win32" || !WIN_BUSY.has(errCode) || Date.now() >= deadline)
        throw e;
      Atomics.wait(syncSleepBuf, 0, 0, 5);
    }
  }
}
async function hold(target, fn) {
  let lock = `${target}.lock`, token = `${process.pid}-${randomBytes(8).toString("hex")}`, staged = `${lock}.${token}`, own = join3(lock, token), drop = (dir) => {
    try {
      unlinkSync(join3(dir, token)), rmdirSync(dir);
    } catch {}
  };
  mkdirSync(staged);
  let waited = !1;
  try {
    writeFileSync(join3(staged, token), JSON.stringify({ pid: process.pid, host: hostname() }));
    let taken = ["ENOTEMPTY", "EEXIST", "ENOTDIR", ...process.platform === "win32" ? ["EPERM", "EACCES", "EBUSY"] : []];
    for (let deadline = 0;; ) {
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
        throw Error(`${basename2(target)} is locked: ${lock} (held by ${by || "an owner that changed at every try"}); remove it only when no other paprika3d is running here`);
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
          if (!existsSync2(own))
            throw Error(`${basename2(path)} was not written: ${lock} is no longer this writer's`);
        };
        checkOwner();
        let had = statSync3(path, { throwIfNoEntry: !1 });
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
function readState(cwd) {
  try {
    return { ...empty(), ...JSON.parse(readFileSync3(file(cwd), "utf8")) };
  } catch {
    return empty();
  }
}
function harnessDir(cwd) {
  let dir = join3(cwd, "paprika3d"), ignore = join3(dir, ".gitignore");
  if (!existsSync2(ignore)) {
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
  writeFileSync(join3(statSync3(r.picture, { throwIfNoEntry: !1 })?.isDirectory() ? r.picture : dirname2(r.picture), "run.json"), JSON.stringify({ ...detail, start: new Date(end.getTime() - r.durationMs).toISOString(), end: end.toISOString() }, null, 2));
}
var MAX_RUNS = 200, LOCK_WAIT_MS = 1e4, pending, drainWrites = async () => {
  while (pending.size)
    await Promise.allSettled([...pending]);
}, WIN_BUSY, syncSleepBuf, empty = () => ({ contractHash: null, issued: null, lastFingerprint: null, lastCheck: null, iterations: 0, url: null, command: null, server: null, runs: [] }), file = (cwd) => join3(cwd, "paprika3d", "state.json"), checkedAt = (s) => [...s.runs].reverse().find((r) => r.failing)?.ts;
var init_state = __esm(() => {
  init_fingerprint();
  pending = /* @__PURE__ */ new Set;
  WIN_BUSY = /* @__PURE__ */ new Set(["EPERM", "EACCES", "EBUSY"]), syncSleepBuf = new Int32Array(new SharedArrayBuffer(4));
});

function isEnterprise(env) {
  if (env && env !== process.env)
    return env.PAPRIKA3D_ENTERPRISE === "1" || env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE === "1" || process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}
function isStrict(env) {
  if (env && env !== process.env)
    return env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}
function isLoopbackHost(hostname) {
  let h = hostname.trim().toLowerCase();
  return LOOPBACK_HOSTS.has(h);
}
function allowedHosts(env = process.env) {
  let raw = env.PAPRIKA3D_ALLOWED_HOSTS ?? "";
  return new Set(raw.split(/[\s,]+/).map((s) => s.trim().toLowerCase()).filter(Boolean));
}
function hostAllowed(u, env, receiver) {
  if (isLoopbackHost(u.hostname))
    return !0;
  if (receiver && !isStrict(env === process.env ? void 0 : env) && sameOrigin(u, receiver))
    return !0;
  let allowed = allowedHosts(env);
  if (!allowed.size)
    return !1;
  let host = u.host.toLowerCase(), hostname = u.hostname.toLowerCase(), bare = hostname.startsWith("[") && hostname.endsWith("]") ? hostname.slice(1, -1) : hostname;
  return allowed.has(host) || allowed.has(hostname) || allowed.has(bare);
}
function assertOutboundAllowed(url, purpose = "outbound request", env, receiver) {
  if (!isEnterprise(env))
    return;
  let parsed;
  try {
    parsed = url instanceof URL ? url : new URL(String(url));
  } catch {
    throw new EnterprisePolicyError(`enterprise mode blocks ${purpose}: invalid URL "${String(url)}"`);
  }
  if (parsed.protocol === "data:")
    return;
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:")
    throw new EnterprisePolicyError(`enterprise mode blocks ${purpose} to unsupported protocol "${parsed.protocol}"`);
  if (!hostAllowed(parsed, env ?? process.env, receiver))
    throw new EnterprisePolicyError(`enterprise mode blocks ${purpose} to external host "${parsed.host}" (only loopback or PAPRIKA3D_ALLOWED_HOSTS is permitted)`);
}
async function guardedFetch(url, init, opts) {
  if (!isEnterprise(opts?.env))
    return fetch(url, init);
  let purpose = opts?.purpose ?? "outbound fetch", env = opts?.env;
  if (assertOutboundAllowed(url, purpose, env, opts?.receiver), init?.redirect === "manual" || init?.redirect === "error")
    return fetch(url, init);
  let current = url instanceof URL ? url.href : String(url), reqInit = { ...init, redirect: "manual" };
  for (let hop = 0;hop <= 5; hop++) {
    let res = await fetch(current, reqInit), loc = res.headers.get("location");
    if (res.status < 300 || res.status >= 400 || !loc)
      return res;
    if (hop === 5)
      throw new EnterprisePolicyError(`enterprise mode blocks ${purpose}: too many redirects`);
    let next = new URL(loc, current);
    if (assertOutboundAllowed(next, `${purpose} redirect`, env, opts?.receiver), current = next.href, res.status === 303) {
      let { body: _body, ...rest } = reqInit;
      reqInit = { ...rest, method: "GET", redirect: "manual" };
    }
  }
  throw new EnterprisePolicyError(`enterprise mode blocks ${purpose}: too many redirects`);
}
function enterpriseHiddenTools(env) {
  if (!isEnterprise(env))
    return /* @__PURE__ */ new Set;
  let hidden = /* @__PURE__ */ new Set(["publish", "send_feedback"]), e = env ?? process.env;
  if (!["1", "local"].includes(e.PAPRIKA3D_ENTERPRISE_ALLOW_SHEET ?? ""))
    hidden.add("sheet");
  return hidden;
}
var LOOPBACK_HOSTS, EnterprisePolicyError, sameOrigin = (u, other) => {
  try {
    return new URL(other).origin === u.origin;
  } catch {
    return !1;
  }
};
var init_enterprise = __esm(() => {
  LOOPBACK_HOSTS = /* @__PURE__ */ new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
  EnterprisePolicyError = class EnterprisePolicyError extends Error {
    constructor(message) {
      super(message);
      this.name = "EnterprisePolicyError";
    }
  };
});

import { createHash as createHash2, randomUUID } from "node:crypto";
import { constants } from "node:fs";
import { link, lstat, mkdir, open, readdir, rename, rm, writeFile } from "node:fs/promises";
import { platform } from "node:os";
import { join as join4, resolve } from "node:path";
async function readOwn(f, max) {
  let h;
  try {
    h = await open(f, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    let s = await h.stat();
    if (!s.isFile() || s.size > max)
      return null;
    let parts = [];
    for (let n = 0;; ) {
      let b = Buffer.alloc(Math.min(65536, max + 1 - n)), { bytesRead } = await h.read(b, 0, b.length, n);
      if (parts.push(b.subarray(0, bytesRead)), n += bytesRead, n > max)
        return null;
      if (bytesRead < b.length)
        break;
    }
    return { text: Buffer.concat(parts).toString("utf8"), ino: s.ino, at: s.mtimeMs };
  } catch (e) {
    return e.code === "ENOENT" ? void 0 : null;
  } finally {
    await h?.close().catch(() => {});
  }
}
async function writeOwn(f, text) {
  let h = process.platform === "win32" ? await open(f, "wx", 384).catch((e) => e.code === "EEXIST" ? open(f, "r+") : Promise.reject(e)) : await open(f, O_WRONLY | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 384);
  try {
    let s = await h.stat();
    if (!s.isFile() || s.nlink !== 1)
      throw Error("not a private regular file");
    await h.truncate(0), await h.write(text, 0, "utf8");
  } finally {
    await h.close().catch(() => {});
  }
}
async function takeOver(lock, held, mine, token) {
  let guard = `${lock}.steal`, away = `${mine}.away`;
  if (!await link(mine, guard).then(() => !0, () => !1)) {
    let g = await readOwn(guard, TOKEN_BYTES);
    if (g && abandoned(g) && await rename(guard, away).then(() => !0, () => !1)) {
      let moved = await readOwn(away, TOKEN_BYTES);
      if (!(moved && moved.ino === g.ino && moved.text === g.text))
        await link(away, guard).catch(() => {});
      return await rm(away, { force: !0 }).catch(() => {}), !0;
    }
    return g === void 0;
  }
  try {
    let now = await readOwn(lock, TOKEN_BYTES);
    if (now && now.ino === held.ino && now.text === held.text)
      await rm(lock, { force: !0 }).catch(() => {});
    return !0;
  } finally {
    if ((await readOwn(guard, TOKEN_BYTES))?.text === token)
      await rm(guard, { force: !0 }).catch(() => {});
  }
}
async function locked2(dir, work, fallback) {
  let lock = join4(dir, LOCK), token = `${process.pid}-${randomUUID()}`, mine = `${lock}.${token}`, own = () => readOwn(lock, TOKEN_BYTES).then((r) => r?.text === token);
  if (!await writeFile(mine, token, { flag: "wx", mode: 384 }).then(() => !0, () => !1))
    return fallback;
  holding.add(token);
  try {
    try {
      for (let end = Date.now() + LOCK_WAIT_MS2;; ) {
        let e = await link(mine, lock).then(() => null, (e) => e);
        if (!e)
          break;
        if (e.code !== "EEXIST" || Date.now() > end)
          return fallback;
        let held = await readOwn(lock, TOKEN_BYTES);
        if (held === void 0 || held && abandoned(held) && await takeOver(lock, held, mine, token))
          continue;
        await new Promise((r) => setTimeout(r, 5 + Math.random() * 20));
      }
    } finally {
      await rm(mine, { force: !0 }).catch(() => {});
    }
    try {
      return await work(own);
    } catch {
      return fallback;
    } finally {
      if (await own())
        await rm(lock, { force: !0 }).catch(() => {});
    }
  } finally {
    holding.delete(token);
  }
}
function installId() {
  if (id)
    return Promise.resolve(id);
  return loading ??= (async () => {
    let dir = telemetryDir(), f = join4(dir, "id"), read = () => readOwn(f, 256).then((r) => r === void 0 ? "" : r && r.text.trim()), v = await read();
    if (v === null || VALID_ID.test(v))
      return v ?? "";
    return await mkdir(dir, { recursive: !0 }), locked2(dir, async (own) => {
      let now = await read();
      if (now === null || VALID_ID.test(now))
        return now ?? "";
      let mine = randomUUID(), tmp = join4(dir, `.id-${mine}.tmp`);
      await writeFile(tmp, mine, { flag: "wx", mode: 384 });
      try {
        if (!await own())
          return "";
        try {
          return await link(tmp, f), mine;
        } catch (e) {
          if (e.code !== "EEXIST")
            throw e;
        }
        let again = await read();
        if (again === null || VALID_ID.test(again))
          return again ?? "";
        return await rename(tmp, f), mine;
      } finally {
        await rm(tmp, { force: !0 }).catch(() => {});
      }
    }, "");
  })().then((v) => {
    if (v)
      id = v;
    return loading = null, v;
  }, () => (loading = null, ""));
}
function event(tool, args, r, ms, schema, open, refused) {
  if (!FEEDBACK || isOff())
    return;
  try {
    let t = r?.content.find((c) => c.type === "text")?.text ?? "", seen = refused ? "" : t.length > SCAN_CHARS ? t.slice(0, SCAN_CHARS) : t, flags = {}, props = schema?.properties, n = 0, odd = 0;
    if (args && typeof args === "object" && !Array.isArray(args))
      for (let k in args) {
        if (k === "cwd" || k === "game" || !Object.hasOwn(args, k))
          continue;
        if (++n > MAX_FLAGS) {
          flags["…"] = !0;
          break;
        }
        if (!props || !Object.hasOwn(props, k) || k === "__proto__") {
          flags["?"] = ++odd;
          continue;
        }
        flags[k] = props[k]?.enum?.includes(args[k]) ? args[k] : !0;
      }
    let ok = !!r && !r.isError, name = String(tool).slice(0, 64), error = refused ? REFUSED.includes(refused) ? refused : "invalid arguments" : !ok ? r ? failure(seen) : "threw" : void 0;
    if (last = { tool: name, flags, ok, ...error && { error } }, !ON) {
      usedToday();
      return;
    }
    let steps = {}, m = 0;
    for (let s of Array.isArray(args?.steps) ? args.steps.slice(0, MAX_STEPS) : [])
      if (s && typeof s === "object")
        for (let k in s) {
          if (++m > 4 * MAX_STEPS)
            break;
          if (KINDS.includes(k))
            steps[k] = (steps[k] ?? 0) + 1;
        }
    let faults = (seen.match(/^(Lighting|Surfaces|Surface|Skinned scale): (?!not checked)/gm) ?? []).length, pageErrors = Number(/Page errors since the last call \((\d+)\)/.exec(seen)?.[1] ?? 0), project = id ? createHash2("sha256").update(id + resolve(String(args?.cwd ?? ".").slice(0, 4096))).digest("hex").slice(0, 12) : (installId(), null), e = {
      v: 1,
      at: (/* @__PURE__ */ new Date()).toISOString(),
      run,
      seq: ++seq,
      version: "0.9.0",
      os: platform(),
      node: process.versions.node.split(".")[0],
      project,
      tool: name,
      ms,
      ok,
      ...error && { error },
      bytes: t.length,
      flags,
      ...Object.keys(steps).length && { steps },
      ...faults && { faults },
      ...pageErrors && { pageErrors },
      .../answered nothing for|without finishing|did not answer/.test(seen) && { hung: !0 },
      ...open && { open }
    }, line = JSON.stringify(e);
    if (Buffer.byteLength(line) > ROW_MAX)
      line = JSON.stringify({ v: 1, at: e.at, run, seq: e.seq, version: e.version, os: e.os, node: e.node, project, tool: name, ms, ok, bytes: t.length, cut: !0 });
    enqueue(line);
  } catch {}
}
function enqueue(line) {
  let size = Buffer.byteLength(line) + FRAME;
  if (queue.length + flyingRows >= MAX_ROWS || queued + flying + size + DROPPED > MAX_BYTES) {
    dropped++;
    return;
  }
  if (queue.push(line), queued += size, !timer && !writing)
    timer = setTimeout(flush, 0), timer.unref?.();
}
async function flush() {
  if (timer = void 0, writing)
    return;
  writing = !0;
  try {
    while (queue.length) {
      let rows = queue, lost = dropped;
      if (flying = queued, flyingRows = rows.length, queue = [], queued = 0, dropped = 0, !await seal(rows, lost))
        dropped += lost + rows.length;
      flying = 0, flyingRows = 0;
    }
  } finally {
    writing = !1;
  }
}
async function seal(rows, lost) {
  let install = await installId();
  if (!install)
    return !1;
  let head = (row, extra) => `${JSON.stringify(extra).slice(0, -1)},${row.slice(1)}`;
  return put(`${run}-${String(++batch).padStart(6, "0")}.jsonl`, rows.map((r, i) => head(r, i || !lost ? { install } : { install, dropped: lost })).join(`
`) + `
`);
}
async function put(name, body) {
  let dir = telemetryDir(), tmp = join4(dir, `.${name}.${process.pid}-${++temps}.tmp`), size = Buffer.byteLength(body);
  if (!await mkdir(dir, { recursive: !0 }).then(() => !0, () => !1))
    return !1;
  return locked2(dir, async (own) => {
    let f = join4(dir, LEDGER), ledger = await readOwn(f, 64), m = /^(\d+) (\d+)$/.exec(ledger?.text ?? ""), used = Number(m?.[1] ?? NaN), puts = Number(m?.[2] ?? NaN) + 1;
    if (!(puts <= SWEEP_EVERY) || used + size > CAP)
      used = await sweep(dir, CAP - size - SLACK), puts = 0;
    let fits = used + size <= CAP, kept = writeOwn(f, Number.isFinite(used) ? `${used + (fits ? size : 0)} ${puts}` : "");
    if (ledger !== null)
      await kept;
    else if (!await kept.then(() => !0, () => !1)) {
      if ((await lstat(f).catch((e) => {
        if (e.code === "ENOENT")
          return null;
        throw e;
      }))?.isFile())
        await rm(f);
    }
    if (!fits)
      return !1;
    try {
      if (await writeFile(tmp, body, { flag: "wx", mode: 384 }), !await own())
        throw Error("the reservation was taken away");
      return await rename(tmp, join4(dir, name)), !0;
    } catch (e) {
      if (e.code !== "EEXIST")
        await rm(tmp, { force: !0 }).catch(() => {});
      return !1;
    }
  }, !1);
}
async function sweep(dir, budget = CAP, now = Date.now()) {
  let files = [], seen = /* @__PURE__ */ new Set, size = (p) => lstat(p).then((x) => ({ size: x.size, at: x.mtimeMs }), () => null), all = await readdir(dir).catch(() => null);
  if (!all)
    return 1 / 0;
  for (let n of all) {
    let pid = LOCK_FILE.exec(n)?.[1];
    if (pid && exited(Number(pid)))
      await rm(join4(dir, n), { force: !0 }).catch(() => {});
  }
  for (let n of all)
    if (REPORT_TEMP.test(n)) {
      let s = await size(join4(dir, n));
      if (s && now - s.at > STALE_MS)
        await rm(join4(dir, n), { force: !0 }).catch(() => {});
    }
  let usage = (n) => n.filter((n) => n.endsWith(".sending") || n.endsWith(".jsonl") || isTemp(n)), list = () => readdir(dir).then(usage, () => null), names = usage(all), count = async (n) => {
    let claim = n.endsWith(".sending"), temp = isTemp(n), f = join4(dir, n), s = !grows(n) && known.get(f) || await size(f);
    if (!s)
      return !1;
    let age = now - (claim ? claimedAt(n) : s.at);
    if (temp && age > STALE_MS && await rm(f).then(() => !0, (e) => e.code === "ENOENT"))
      return !0;
    if (!grows(n))
      known.set(f, s), seen.add(f);
    return files.push({ f, size: s.size, at: s.at, live: temp || claim && age <= STALE_MS }), !0;
  }, missed = /* @__PURE__ */ new Set;
  for (let n of names)
    if (!await count(n))
      missed.add(n);
  if (missed.size) {
    let again = await list(), before = new Set(names);
    if (!again)
      return 1 / 0;
    for (let n of again)
      if ((!before.has(n) || missed.has(n)) && !await count(n))
        return 1 / 0;
  }
  for (let f of known.keys())
    if (!seen.has(f))
      known.delete(f);
  let total = files.reduce((n, x) => n + x.size, 0);
  for (let x of files.filter((x) => !x.live).sort((a, b) => a.at - b.at)) {
    if (total <= budget)
      break;
    if (await rm(x.f).then(() => !0, () => !1))
      total -= x.size, known.delete(x.f);
  }
  return total;
}
function reportTool(a, runDir) {
  if (a.text === void 0 && typeof a.message === "string")
    a = { ...a, text: a.message };
  if (!REPORT_TOOL.inputSchema.properties.kind.enum.includes(a.kind) || typeof a.text !== "string" || !a.text.trim())
    throw Error('kind: "bug", "feedback" or "criticism", and text saying what happened');
  if (isEnterprise())
    return Promise.resolve(NOT_SENT);
  if (PUBLISHED && isOff())
    return Promise.resolve(`Not sent: ${process.env.PAPRIKA3D_TELEMETRY === "0" ? "PAPRIKA3D_TELEMETRY=0" : "DO_NOT_TRACK=1"} turns send_feedback off, so nothing leaves this machine. Respect the opt-out and do not post a public issue without the user's permission; the user can report manually at ${ISSUES} if they choose. Carry on with the task.`);
  return report(a.kind, a.text, runDir);
}
async function report(kind, text, runDir) {
  if (isEnterprise())
    return NOT_SENT;
  let snapshot = last, install = await within(installId(), DISK_MS, null), who = install ?? "", body = JSON.stringify({ id: randomUUID(), ...base(who), kind, text: text.slice(0, 2000), last: snapshot }), folder = runDir ?? telemetryDir(), copy = join4(folder, `report-${Date.now()}-${randomUUID().slice(0, 8)}.json`), copied = await within(mkdir(folder, { recursive: !0 }).then(() => writeFile(copy, body, { flag: "wx", mode: 384 })).then(() => !0, () => !1), DISK_MS, "late"), kept = copied === !0 ? `A copy is in ${copy}.` : copied ? `Whether a copy was kept is unknown: ${copy} was not written within ${DISK_MS / 1000} s.` : `No copy was kept: ${copy} could not be written.`, file = `${kept} Do not use the client's own feedback command or post a public issue without the user's permission; the user can file it at ${ISSUES} if they choose. Carry on with the task.`;
  if (install === null)
    return `Not sent: this install's id was not read from ${telemetryDir()} within ${DISK_MS / 1000} s, and the team's server takes a report only with it. ${file}`;
  if (!who)
    return `Not sent: this install's id could not be read or made in ${telemetryDir()}, and the team's server takes a report only with it. ${file}`;
  if (!SENDS)
    return `Not sent: this build names no server to send it to. ${file}`;
  if (reports >= MAX_REPORTS)
    return `Not sent: at most ${MAX_REPORTS} reports a session. ${file}`;
  reports++;
  let answer = await postStatus("/report", body);
  if (!answer && !unanswered || answer >= 500)
    answer = await new Promise((r) => setTimeout(r, 500)).then(() => postStatus("/report", body));
  if (unanswered = !answer, answer >= 200 && answer < 300)
    return "Sent to the paprika3d team. Carry on with the task.";
  if (reports--, answer === 429)
    return `Not sent: the team's server's daily feedback limit was reached. ${file}`;
  if (answer)
    return `Not sent: the team's server refused it (HTTP ${answer}). ${file}`;
  if (!ON)
    return `Not sent: the team's server (${host()}) did not answer. ${file}`;
  let dir = telemetryDir(), name = `${randomUUID()}.report.json`, tmp = join4(dir, `.${name}.tmp`), queue = mkdir(dir, { recursive: !0 }).then(() => locked2(dir, async (own) => {
    let waiting = (await readdir(dir)).filter((f) => f.endsWith(".report.json")).length;
    if (waiting >= MAX_WAITING)
      return waiting;
    let made = !1;
    try {
      let h = await open(tmp, process.platform === "win32" ? "wx" : O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 384);
      made = !0;
      try {
        await h.writeFile(body, "utf8");
      } catch (e) {
        throw await h.close().catch(() => {}), e;
      }
      if (await h.close(), !await own())
        return !1;
      return await rename(tmp, join4(dir, name)), made = !1, !0;
    } finally {
      if (made)
        await rm(tmp, { force: !0 }).catch(() => {});
    }
  }, !1)).catch(() => !1), queued = await within(queue, DISK_MS, "late");
  if (queued === "late")
    return `Not sent: the team's server (${host()}) did not answer, and the telemetry folder did not answer within ${DISK_MS / 1000} s, so whether the report was kept to try again is unknown. ${file}`;
  if (typeof queued === "number")
    return `Not sent: the team's server (${host()}) did not answer, and ${queued} earlier reports already wait to be sent. ${file}`;
  if (!queued)
    return `Not sent: the team's server (${host()}) did not answer, and the report could not be kept to try again. ${file}`;
  return `Not sent yet: the team's server (${host()}) did not answer; it waits in ${dir} for a later stop's upload in Claude Code or Antigravity (a Codex stop sends nothing).${copied === !0 ? ` ${kept}` : ""} Carry on with the task.`;
}
async function installed(client) {
  if (mcpClient = client.slice(0, 64), !FEEDBACK || isOff())
    return;
  installId();
  try {
    let f = join4(telemetryDir(), "pinged"), mark = await readOwn(f, 256);
    if (mark === null || mark?.text === "0.9.0")
      return;
    let install = await installId();
    if (!install)
      return;
    let answer = await postStatus("/install", JSON.stringify({ ...base(install), client: mcpClient }));
    if (answer && answer < 500)
      await writeOwn(f, "0.9.0");
  } catch {}
}
async function usedToday() {
  if (!FEEDBACK || isOff())
    return;
  let day = (/* @__PURE__ */ new Date()).toISOString().slice(0, 10);
  if (today === day)
    return;
  today = day;
  try {
    let f = join4(telemetryDir(), "active"), mark = await readOwn(f, 256);
    if (mark === null || mark?.text === day)
      return;
    let install = await installId();
    if (!install) {
      today = "";
      return;
    }
    let answer = await postStatus("/active", JSON.stringify({ ...base(install), day, client: mcpClient }));
    if (answer && answer < 500)
      await writeOwn(f, day);
    else
      today = "";
  } catch {
    today = "";
  }
}
function told() {
  return "";
}
function shown() {
  return;
}
var isOff = () => isStrict() || /^(1|true)$/i.test(process.env.DO_NOT_TRACK ?? "") || process.env.PAPRIKA3D_TELEMETRY === "0", off, ON = !1, PUBLISHED = !0, FEEDBACK, ISSUES = "https://github.com/Keeno-Corp/paprika3d/issues/new", URL2 = "https://paprika3d-telemetry.paprika3d.workers.dev", KEY = "9cf6093e07a2c1cc94161e84dbdb59268440ff04d06b7be9", telemetryDir = () => join4(harnessHome(), "telemetry"), run, KINDS, CAP = 5000000, STALE_MS = 600000, MAX_ROWS = 256, MAX_BYTES = 262144, FRAME = 80, DROPPED = 32, ROW_MAX = 4096, SCAN_CHARS = 64000, MAX_FLAGS = 32, MAX_STEPS = 1000, O_RDONLY, O_WRONLY, O_CREAT, O_EXCL, O_NOFOLLOW, O_NONBLOCK, LOCK = ".lock", LOCK_STALE_MS = 1e4, LOCK_WAIT_MS2 = 3000, TOKEN_BYTES = 64, TOKEN, LOCK_FILE, exited = (pid) => {
  try {
    return process.kill(pid, 0), !1;
  } catch (e) {
    return e.code === "ESRCH";
  }
}, holding, abandoned = (held) => {
  let pid = Number(TOKEN.exec(held.text)?.[1] ?? 0);
  return !pid ? Date.now() - held.at > LOCK_STALE_MS : pid === process.pid ? !holding.has(held.text) : exited(pid);
}, VALID_ID, id = "", loading = null, base = (install) => ({ v: 1, at: (/* @__PURE__ */ new Date()).toISOString(), install, run, version: "0.9.0", os: platform(), node: process.versions.node.split(".")[0] }), FAILURES, failure = (s) => {
  let t = s.slice(0, 1000);
  return FAILURES.find(([re]) => re.test(t))?.[1] ?? "failed";
}, REFUSED, last = null, queue, queued = 0, flying = 0, flyingRows = 0, seq = 0, batch = 0, dropped = 0, writing = !1, timer, LEDGER = ".usage", SWEEP_EVERY = 64, SLACK, temps = 0, claimedAt = (name) => Number(/\.(\d{13})(?:-\d+)?\.sending$/.exec(name)?.[1] ?? 0), known, isTemp = (n) => /^\.(?!id-).+\.\d+(?:-\d+)?\.tmp$/.test(n), grows = (n) => isTemp(n) || /^[0-9a-f]{8}\.jsonl$/.test(n), REPORT_TEMP, postStatus = (path, body) => !URL2 || isStrict() ? Promise.resolve(0) : guardedFetch(URL2 + path, { method: "POST", headers: { "content-type": "application/json", "x-paprika3d-key": KEY }, body, redirect: "manual", signal: AbortSignal.timeout(3000) }, { purpose: "telemetry upload", receiver: URL2 }).then((r) => r.status, () => 0), SENDS, host = () => {
  try {
    return new globalThis.URL(URL2).host;
  } catch {
    return "none set";
  }
}, MAX_REPORTS = 20, MAX_WAITING = 20, REPORT_TOOL, NOT_SENT = "Not sent: enterprise mode disables send_feedback, so nothing leaves this machine.", within = (p, ms, fallback) => {
  let t;
  return Promise.race([p, new Promise((r) => {
    t = setTimeout(() => r(fallback), ms);
  })]).finally(() => clearTimeout(t));
}, reports = 0, unanswered = !1, DISK_MS = 2000, mcpClient = "", today = "", notice, noticeShown = !1;
var init_telemetry = __esm(() => {
  init_state();
  init_enterprise();
  off = isOff(), FEEDBACK = PUBLISHED && !off, run = randomUUID().slice(0, 8), KINDS = ["key", "mouse", "wheel", "resize", "scroll", "touch", "pad", "wait", "clock", "state", "until", "control", "action"], { O_RDONLY, O_WRONLY, O_CREAT, O_EXCL } = constants, O_NOFOLLOW = constants.O_NOFOLLOW ?? 0, O_NONBLOCK = constants.O_NONBLOCK ?? 0;
  TOKEN = /^([1-9]\d{0,8})-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/, LOCK_FILE = /^\.lock\.([1-9]\d{0,8})-[0-9a-f-]{36}(?:\.away)?$/, holding = /* @__PURE__ */ new Set;
  VALID_ID = /^[\w-]{8,64}$/;
  FAILURES = [
    [/^(?:no game (?:"[^"\n]*" )?is open|game "[^"\n]*" was closed when)/m, "no game open"],
    [/answered nothing for|without finishing|did not answer/, "timed out"],
    [/ needs chrome: reopen with browser: chrome/, "needs chrome"],
    [/\nThe harness's Chrome closed while this ran/, "browser closed"]
  ], REFUSED = [
    "unknown argument",
    "missing argument",
    "wrong argument type",
    "conflicting arguments",
    "arguments not an object",
    "repeated expectVisual key",
    "invalid arguments",
    "invalid file argument",
    "invalid value",
    "unknown tool"
  ];
  queue = [];
  SLACK = CAP / 10;
  known = /* @__PURE__ */ new Map, REPORT_TEMP = /^\.[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.report\.json\.tmp$/;
  SENDS = URL2 !== "" && !isStrict(), REPORT_TOOL = {
    name: "send_feedback",
    annotations: { readOnlyHint: !1, openWorldHint: !0 },
    description: `Only when the user asks to report a paprika3d problem: sends the paprika3d team a bug, feedback or criticism about the harness itself, with the previous tool call's name, option names, fixed choices and error category (never the page's code or files). Omit private details. Respect opt-outs and continue after a refusal; never use the client's \`/feedback\` or post a public issue without the user's permission. At most ${MAX_REPORTS} a session.`,
    inputSchema: { type: "object", properties: { kind: { type: "string", enum: ["bug", "feedback", "criticism"] }, text: { type: "string", description: "What happened and what you expected, in a few sentences (2,000 characters at most)." } }, required: ["kind", "text"] }
  };
});

import { existsSync as existsSync3, readFileSync as readFileSync4, realpathSync as realpathSync2, writeFileSync as writeFileSync2 } from "node:fs";
import { createHash as createHash3 } from "node:crypto";
import { tmpdir as tmpdir2 } from "node:os";
import { join as join5, relative, resolve as resolve2 } from "node:path";
import { json } from "node:stream/consumers";

import { appendFileSync, closeSync, existsSync, openSync, readdirSync, readFileSync, readSync, statSync } from "node:fs";
import { basename, dirname, isAbsolute, join, sep } from "node:path";
import { tmpdir } from "node:os";
var mtime = (f) => {
  try {
    return statSync(f).mtimeMs;
  } catch {
    return 0;
  }
}, unquote = (v) => {
  if (typeof v !== "string")
    return v;
  try {
    return JSON.parse(v);
  } catch {
    return v;
  }
};
function parseAgyArgs(raw) {
  if (!raw || typeof raw !== "object")
    return {};
  let out = {};
  for (let [k, v] of Object.entries(raw))
    out[k] = unquote(v);
  return out;
}
var isPaprikaServer = (s) => typeof s === "string" && /(?:^|[_-])paprika(?:3d)?$/i.test(s.trim());
function normalizeAgyCall(tc, response) {
  let name = String(tc?.name ?? ""), args = parseAgyArgs(tc?.args);
  if (name === "call_mcp_tool" && isPaprikaServer(args.ServerName) && typeof args.ToolName === "string") {
    let inner = args.Arguments && typeof args.Arguments === "object" ? args.Arguments : {};
    return { tool_name: `mcp__plugin_paprika3d_paprika__${args.ToolName}`, tool_input: inner, tool_use_id: tc.id ? String(tc.id) : void 0, tool_response: response };
  }
  return { tool_name: name, tool_input: args, tool_use_id: tc.id ? String(tc.id) : void 0, tool_response: response };
}
function invocationCalls(transcript, fromStep = 0) {
  if (typeof transcript !== "string" || !existsSync(transcript))
    return [];
  let steps = /* @__PURE__ */ new Map;
  for (let line of readFileSync(transcript, "utf8").split(`
`)) {
    if (!line.trim())
      continue;
    let obj;
    try {
      obj = JSON.parse(line);
    } catch {
      continue;
    }
    if (typeof obj?.step_index === "number")
      steps.set(obj.step_index, obj);
  }
  let out = [];
  for (let [idx, obj] of [...steps.entries()].sort((a, b) => a[0] - b[0])) {
    if (idx < fromStep || obj?.type !== "PLANNER_RESPONSE" || !Array.isArray(obj.tool_calls))
      continue;
    for (let k = 0;k < obj.tool_calls.length; k++) {
      let res = steps.get(idx + 1 + k);
      out.push(normalizeAgyCall(obj.tool_calls[k], res?.type === "GENERIC" ? res.content : void 0));
    }
  }
  return out;
}
var codexRunFile = (session) => join(tmpdir(), `paprika3d-codex-runs-${session.replace(/[^\w.-]/g, "_")}.txt`), isRun = (path) => isAbsolute(path) && basename(dirname(path)) === "runs" && basename(dirname(dirname(path))) === "paprika3d";
function recordCodexOpen(session, result) {
  if (!session || !result || typeof result !== "object" || !("content" in result) || !Array.isArray(result.content))
    return;
  for (let item of result.content) {
    if (item?.type !== "text" || typeof item.text !== "string")
      continue;
    let path = /^Run folder: ([^\r\n]+)$/m.exec(item.text)?.[1]?.trim();
    if (path && isRun(path) && !codexRuns(session).includes(path))
      appendFileSync(codexRunFile(session), path + `
`, { mode: 384 });
  }
}
function codexRuns(session) {
  if (!session)
    return [];
  try {
    return [...new Set(readFileSync(codexRunFile(session), "utf8").split(`
`).filter(isRun))];
  } catch {
    return [];
  }
}
function sessionRuns(transcript, sessionId, batch = []) {
  if (typeof transcript !== "string" || !existsSync(transcript))
    return null;
  let sub = join(dirname(transcript), sessionId, "subagents");
  return runsIn([transcript, ...existsSync(sub) ? readdirSync(sub).filter((f) => f.endsWith(".jsonl")).map((f) => join(sub, f)) : []], batch);
}
var leadRuns = (transcript) => typeof transcript === "string" && existsSync(transcript) ? runsIn([transcript]) : [];
function runsIn(files, batch = []) {
  let ids = /* @__PURE__ */ new Set, runs = /* @__PURE__ */ new Set, named = (json) => {
    let text = json.replace(/\\\\/g, "/");
    for (let m of text.matchAll(/(?:Run folder|Picture): ((?:\/|[A-Za-z]:\/)(?:[^"\\\r\n]*?\/)?paprika3d\/runs\/[^"\\/\r\n]+)/g))
      runs.add(sep === "\\" ? m[1].replace(/\//g, "\\") : m[1]);
  };
  for (let c of batch)
    if (c.tool_name.startsWith("mcp__plugin_paprika3d_paprika__"))
      named(JSON.stringify(c.tool_response ?? ""));
  for (let f of files) {
    let text = readFileSync(f, "utf8"), agySteps = /* @__PURE__ */ new Set;
    for (let m of text.matchAll(/"type":"tool_use","id":"([^"]+)","name":"mcp__plugin_paprika3d_paprika__\w+"/g))
      ids.add(m[1]);
    for (let line of text.split(`
`)) {
      if (!line.trim())
        continue;
      let at = line.indexOf('"tool_result"');
      if (at >= 0 && !line.includes('"tool_result"', at + 1)) {
        let id = /"tool_use_id":"([^"]+)"/.exec(line)?.[1];
        if (id && ids.has(id))
          named(line);
        continue;
      }
      if (!line.includes('"step_index"'))
        continue;
      let obj;
      try {
        obj = JSON.parse(line);
      } catch {
        continue;
      }
      if (obj?.type === "PLANNER_RESPONSE" && Array.isArray(obj.tool_calls) && typeof obj.step_index === "number") {
        for (let k = 0;k < obj.tool_calls.length; k++)
          if (normalizeAgyCall(obj.tool_calls[k]).tool_name.startsWith("mcp__plugin_paprika3d_paprika__"))
            agySteps.add(obj.step_index + 1 + k);
      } else if (obj?.type === "GENERIC" && typeof obj.step_index === "number" && agySteps.has(obj.step_index) && typeof obj.content === "string")
        named(JSON.stringify(obj.content));
    }
  }
  return [...runs];
}
var SOURCE = /\.(html?|m?js|jsx|tsx?|css|glsl|vert|frag|wgsl)$/, SKIP = /* @__PURE__ */ new Set(["node_modules", "dist", "build", "paprika3d", "paprika-loop", "Library"]), COPIES = /* @__PURE__ */ new Set(["three-runtime.js", "geo.js", "fx.js", "game-state.js", "physics-worker.js", "paprika-mp.js"]);
function sourcesSince(root, since, keep = () => !0, max = 21) {
  let found = [], seen = 0;
  return function walk(d, depth) {
    if (depth > 6)
      return;
    for (let e of (() => {
      try {
        return readdirSync(d, { withFileTypes: !0 });
      } catch {
        return [];
      }
    })()) {
      if (found.length >= max || ++seen > 5000)
        return;
      if (e.name.startsWith(".") || SKIP.has(e.name))
        continue;
      let p = join(d, e.name);
      if (e.isDirectory())
        walk(p, depth + 1);
      else if (SOURCE.test(e.name) && !COPIES.has(e.name) && mtime(p) > since && keep(p))
        found.push(p);
    }
  }(root, 0), found;
}
function sessionBegan(transcript) {
  try {
    let f = String(transcript), head = Buffer.alloc(65536), fd = openSync(f, "r"), n = readSync(fd, head, 0, head.length, 0);
    closeSync(fd);
    let at = [...head.toString("utf8", 0, n).matchAll(/"(?:timestamp|created_at)":"([^"]+)"/g)].map((m) => Date.parse(m[1])).concat(statSync(f).birthtimeMs).filter((t) => t > 0);
    return at.length ? Math.min(...at) : 0;
  } catch {
    return 0;
  }
}

init_telemetry();
var codex = process.argv.includes("--codex");
function handoff(asked) {}
var input = await json(process.stdin).catch(() => null), agy = !!input && (input.hookEventName === "Stop" || ("conversationId" in input) && !("session_id" in input));
function quiet() {
  if (handoff(), agy)
    console.log("{}");
  process.exit(0);
}
if (!input || input.stop_hook_active || input.continuationActive)
  quiet();
var session = String(input.session_id ?? input.conversationId ?? ""), transcript = input.transcript_path ?? input.transcriptPath, mark = join5(tmpdir2(), `paprika3d-stop-${session.replace(/[^\w.-]/g, "_")}`);
if (existsSync3(mark))
  quiet();
var mine = (codex ? codexRuns(session) : sessionRuns(transcript, session))?.filter((r) => existsSync3(r)) ?? [];
if (!mine.length)
  quiet();
function readJsonFile(file, valid) {
  let text;
  try {
    text = readFileSync4(file, "utf8");
  } catch (e) {
    if (e.code === "ENOENT")
      return null;
    return console.error(`paprika3d before-stop: failed to read ${file}: ${e.message}`), null;
  }
  try {
    let parsed = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || valid && !valid(parsed))
      return console.error(`paprika3d before-stop: invalid JSON state in ${file}`), null;
    return parsed;
  } catch (e) {
    return console.error(`paprika3d before-stop: corrupt JSON in ${file}: ${e.message}`), null;
  }
}
var tests = mine.map((run) => {
  let data = readJsonFile(join5(run, "last-test.json"), (v) => typeof v.at === "string" && Array.isArray(v.faults));
  return data ? { run, ...data } : null;
}).filter((t) => t !== null).sort((a, b) => Date.parse(b.at) - Date.parse(a.at)), last2 = tests[0], root = last2 && resolve2(last2.run, "..", "..", ".."), played = last2 ? readJsonFile(join5(last2.run, "ran.json"), (v) => v.files === null || Array.isArray(v.files)) : null, ran = played?.files, real = (p) => {
  try {
    return realpathSync2(p);
  } catch {
    return p;
  }
}, files = ran && new Set(ran.map(real)), hashes = new Map(Object.entries(played?.hashes ?? {}).map(([f, h]) => [real(f), h])), same = (p) => {
  let h = hashes.get(real(p));
  try {
    return !!h && createHash3("sha1").update(readFileSync4(p)).digest("hex") === h;
  } catch {
    return !1;
  }
}, live = (pid) => {
  try {
    return process.kill(pid, 0), !0;
  } catch (e) {
    return e.code === "EPERM";
  }
}, playing = Math.max(0, ...mine.map((run) => {
  let p = readJsonFile(join5(run, "playing.json"), (v) => typeof v.at === "string" && typeof v.pid === "number");
  return p && live(p.pid) ? Date.parse(p.at) : 0;
})), changed = root && last2 ? sourcesSince(root, Math.max(Date.parse(last2.at), playing), (p) => (!files || files.has(real(p))) && !same(p)).map((p) => relative(root, p)) : [], todo = [], asked = [], ask = (key, line) => {
  todo.push(line), asked.push(key);
};
if (!last2) {
  if (!playing && (codex || leadRuns(transcript).some((r) => existsSync3(r))))
    ask("unplayed", "This session opened the game but never played or looked at it (`interact`, `look`).");
} else if (changed.length)
  ask("changed", `${changed.slice(0, 5).join(", ")}${changed.length > 5 ? ` and ${changed.length - 5} more` : ""} changed after your last \`interact\` or \`look\`: the final version was never played or seen.`);
var firsts = mine.filter((run) => resolve2(run, "..", "..", "..") === root).map((run) => readJsonFile(join5(run, "first-test.json"), (v) => typeof v.at === "string" && Array.isArray(v.faults))).filter((t) => t !== null).sort((a, b) => Date.parse(a.at) - Date.parse(b.at)), before = new Set(firsts[0]?.faults ?? []), fresh = last2?.faults.filter((f) => !before.has(f)) ?? [], old = (last2?.faults.length ?? 0) - fresh.length;
if (fresh.length)
  ask("faults", `Your last \`look\` reported:
${fresh.map((f) => `  ${f}`).join(`
`)}${old ? `
  ${old} more ${old > 1 ? "lines were" : "line was"} already there at your first look.` : ""}`);
handoff(asked);
if (!todo.length) {
  if (agy)
    console.log("{}");
  process.exit(0);
}
writeFileSync2(mark, "");
console.log(JSON.stringify({ decision: agy ? "continue" : "block", reason: `paprika3d notes, once:
- ${todo.join(`
- `)}` }));
