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

import { closeSync, openSync, readdirSync, readFileSync, readSync, realpathSync, statSync } from "node:fs";
import { extname, join, sep } from "node:path";
import { createHash } from "node:crypto";
function hashFile(h, file) {
  let fd = openSync(file, "r");
  try {
    for (let n;(n = readSync(fd, CHUNK, 0, CHUNK.length, null)) > 0; )
      h.update(CHUNK.subarray(0, n));
  } finally {
    closeSync(fd);
  }
}
function fingerprints(cwd, { assets = !1 } = {}) {
  let h = createHash("sha256"), ha = createHash("sha256");
  return sourceFiles(cwd, (path, binary) => {
    if (!binary) {
      h.update(`${path}\x00`), hashFile(h, join(cwd, path)), h.update("\x00");
      return;
    }
    let st = statSync(join(cwd, path)), line = `${path}\x00${st.size}\x00${st.mtimeMs}\x00`;
    if (h.update(line), assets)
      ha.update(line);
  }), { sources: h.digest("hex"), assets: ha.digest("hex") };
}
function sourceFiles(cwd, visit) {
  let real, linked = /* @__PURE__ */ new Set, follow = (path) => {
    try {
      let st = statSync(join(cwd, path));
      if (!st.isDirectory())
        return { dir: !1, file: st.isFile() };
      let to = realpathSync(join(cwd, path)), root = real ??= realpathSync(cwd);
      if (to === root || to.startsWith(root + sep) || linked.has(to))
        return { dir: !1, file: !1 };
      return linked.add(to), { dir: !0, file: !1 };
    } catch {
      return { dir: !1, file: !1 };
    }
  }, walk = (rel) => {
    let entries = gone(() => readdirSync(join(cwd, rel), { withFileTypes: !0 }), rel !== "");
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
      out[f] = createHash("sha1").update(readFileSync(f)).digest("hex");
    } catch {}
  };
  if (files)
    for (let f of files)
      add(f);
  else
    sourceFiles(cwd, (path, binary) => {
      if (!binary)
        add(join(cwd, path));
    });
  return out;
}
var SKIP_DIRS, SKIP_TOP, isStoreCopy = (name, entries) => name === "game-state.js" || name === "paprika-mp.js" || name === "paprika-mp.d.ts" || name === "physics-worker.js" && entries.some((e) => e.name === "game-state.js"), BINARY, digest = (bytes) => createHash("sha256").update(bytes).digest("hex"), checksDigest = (cwd, file) => {
  try {
    return digest(readFileSync(join(cwd, file)));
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

import { chmodSync, existsSync, lstatSync, mkdirSync, readdirSync as readdirSync2, readFileSync as readFileSync2, renameSync, rmdirSync, rmSync, statSync as statSync2, unlinkSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir, hostname } from "node:os";
import { basename, dirname, join as join2 } from "node:path";
function harnessHome() {
  return process.env.PAPRIKA3D_HOME || join2(homedir(), ".paprika3d");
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
var MAX_RUNS = 200, LOCK_WAIT_MS = 1e4, pending, drainWrites = async () => {
  while (pending.size)
    await Promise.allSettled([...pending]);
}, WIN_BUSY, syncSleepBuf, empty = () => ({ contractHash: null, issued: null, lastFingerprint: null, lastCheck: null, iterations: 0, url: null, command: null, server: null, runs: [] }), file = (cwd) => join2(cwd, "paprika3d", "state.json"), checkedAt = (s) => [...s.runs].reverse().find((r) => r.failing)?.ts;
var init_state = __esm(() => {
  init_fingerprint();
  pending = /* @__PURE__ */ new Set;
  WIN_BUSY = /* @__PURE__ */ new Set(["EPERM", "EACCES", "EBUSY"]), syncSleepBuf = new Int32Array(new SharedArrayBuffer(4));
});

import { existsSync as existsSync2, lstatSync as lstatSync2, mkdirSync as mkdirSync2, readFileSync as readFileSync3, realpathSync as realpathSync2 } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import { dirname as dirname2, isAbsolute, join as join3 } from "node:path";
import { createHash as createHash2 } from "node:crypto";
function contractViewport(c = {}) {
  if (c.viewport) {
    let [width, height, deviceScaleFactor] = c.viewport;
    return { width, height, deviceScaleFactor, ...c.device ? { device: c.device } : {} };
  }
  if (c.device === "phone") {
    let [width, height, deviceScaleFactor] = VIEWPORTS.phone;
    return { width, height, deviceScaleFactor, device: "phone" };
  }
  return { width: VIEWPORT.width, height: VIEWPORT.height, deviceScaleFactor: 1 };
}
function inSchema(node, parts) {
  if (!parts.length)
    return !0;
  let [p, ...rest] = parts;
  if (Array.isArray(node))
    return p === "length" ? !rest.length : /^\d+$/.test(p) && inSchema(node[0], rest);
  return isObj(node) && Object.hasOwn(node, p) && inSchema(node[p], rest);
}
function expectVisualErrors(e) {
  if (!isObj(e) || !Object.keys(e).length || Object.keys(e).length > 32)
    return ["expectVisual must name 1 to 32 objects, as { badge: { visible: true } }"];
  return Object.entries(e).flatMap(([name, want], i) => {
    let at = `expectVisual entry ${i + 1}`;
    if (!name || name.length > 256 || name !== name.trim() || /[\x00-\x1f\x7f]/.test(name))
      return [`${at}: its name must be the object's own name, at most 256 characters with no space around it`];
    if (!isObj(want) || want.visible !== !0 || Object.keys(want).some((key) => key !== "visible" && key !== "minCoverage"))
      return [`${at} must be { visible: true } or { visible: true, minCoverage }`];
    return want.minCoverage === void 0 || typeof want.minCoverage === "number" && want.minCoverage > 0 && want.minCoverage <= 1 ? [] : [`${at}: minCoverage must be over 0 and at most 1, a share of the drawing buffer`];
  });
}
function parseJson(text) {
  try {
    return JSON.parse(text);
  } catch (e) {
    let at = / in JSON at position (\d+)/.exec(String(e?.message))?.[1];
    throw Error(`a syntax error${at ? ` at position ${at}` : ""}`);
  }
}
function repeatedVisualKey(text) {
  let tokens = text.match(/"(?:[^"\\]|\\.)*"|[{}\[\]:,]/g) ?? [], open = [], next = !1;
  for (let i = 0;i < tokens.length; i++) {
    let t = tokens[i], top = open.at(-1);
    if (t === "{" || t === "[")
      open.push({ keys: t === "{" ? /* @__PURE__ */ new Set : null, visual: next || !!top?.visual }), next = !1;
    else if (t === "}" || t === "]")
      open.pop(), next = !1;
    else if (t === ",")
      next = !1;
    else if (t !== ":" && tokens[i + 1] === ":" && top?.keys) {
      let key = JSON.parse(t);
      if ((top.visual || key === "expectVisual") && top.keys.has(key))
        return !0;
      top.keys.add(key), next = key === "expectVisual";
    }
  }
  return !1;
}
function validateContract(c, { tests = !1 } = {}) {
  if (!isObj(c))
    return ["the contract must be a JSON object"];
  let errs = [], kinds = tests ? TEST_KINDS : ACTION_KINDS, v2 = tests && c.v === 2;
  if (c.v !== 1 && !v2)
    errs.push(tests ? "v must be 1 or 2" : "v must be 1");
  if (!tests && (typeof c.prompt !== "string" || !c.prompt.trim()))
    errs.push("prompt must be the user's prompt");
  if (c.issued !== void 0 && typeof c.issued !== "string")
    errs.push("issued must be an ISO time");
  if (c.budget !== void 0 && !isObj(c.budget))
    errs.push("budget must be an object");
  if (c.device !== void 0 && c.device !== "phone")
    errs.push('device must be "phone"');
  if (c.viewport !== void 0 && (!Array.isArray(c.viewport) || c.viewport.length !== 3 || !c.viewport.every(isPositiveNumber)))
    errs.push("viewport must be [width, height, dpr] of positive numbers");
  let schema = c.schema;
  if (!tests && (!isObj(schema) || !Object.keys(schema).length))
    errs.push("schema must describe the keys observe() returns");
  if (!Array.isArray(c.keypoints) || !c.keypoints.length)
    return [...errs, "keypoints must be a non-empty list"];
  let ids = /* @__PURE__ */ new Set;
  return c.keypoints.forEach((k, i) => {
    let at = isObj(k) && typeof k.id === "string" && k.id ? `keypoint "${k.id}"` : `keypoint ${i + 1}`;
    if (!isObj(k))
      return errs.push(`${at} must be an object`);
    if (typeof k.id !== "string" || !k.id)
      errs.push(`${at}: id must be a non-empty string`);
    else if (!isSafeKeypointId(k.id, tests))
      errs.push(`${at}: id "${k.id}" is not a safe keypoint id (use letters, digits, ".", "_", "-", no "..", starting with a letter or digit)`);
    else if (ids.has(k.id))
      errs.push(`${at}: id is used twice`);
    else
      ids.add(k.id);
    if (typeof k.title !== "string" || !k.title)
      errs.push(`${at}: title must be a non-empty string`);
    if (!isObj(k.state))
      errs.push(`${at}: state must be an object for setState`);
    else if (!tests) {
      for (let key of Object.keys(k.state))
        if (!inSchema(schema, [key]))
          errs.push(`${at}: state key "${key}" is not in schema`);
    }
    if (!Array.isArray(k.actions))
      errs.push(`${at}: actions must be a list (may be empty)`);
    else {
      let actionFrames = 0;
      if (k.actions.forEach((a, j) => {
        let kind = !isObj(a) ? [] : ("action" in a) ? ["action"] : kinds.filter((n) => (n in a));
        if (kind.length !== 1)
          errs.push(`${at}: action ${j + 1} ${show(a)} needs exactly one of ${kinds.join(", ")}${kind.length ? `; it has ${kind.join(" and ")}` : ""}`);
        else if (kind[0] === "wait") {
          let w = a.wait;
          if (!isCount(w))
            errs.push(`${at}: action ${j + 1} wait must be a frame count`);
          else
            actionFrames += w;
        } else if (kind[0] === "until") {
          let act = a;
          if (!isObj(act.until))
            errs.push(`${at}: action ${j + 1} until must be an object`);
          if (act.max !== void 0 && !isCount(act.max))
            errs.push(`${at}: action ${j + 1} max must be a frame count`);
        } else {
          let act = a;
          if (kind[0] === "state" && !isObj(act.state))
            errs.push(`${at}: action ${j + 1} state must be an object`);
          if ("frames" in act && act.frames !== void 0)
            if (!isCount(act.frames))
              errs.push(`${at}: action ${j + 1} frames must be a frame count`);
            else
              actionFrames += act.frames;
          else
            actionFrames += 1;
        }
      }), actionFrames > MAX_ACTION_FRAMES)
        errs.push(`${at}: actions total ${actionFrames} frames (max ${MAX_ACTION_FRAMES})`);
    }
    if (k.frames !== void 0 && (!isCount(k.frames) || k.frames > MAX_FRAMES))
      errs.push(`${at}: frames must be 0..${MAX_FRAMES}`);
    let visual = k.expectVisual !== void 0 || k.replay !== void 0;
    if (visual && !v2)
      errs.push(`${at}: expectVisual is for game-tests.json with v 2${tests ? "; `interact` with `save` writes it" : ", never a contract"}`);
    else if (visual) {
      if (errs.push(...expectVisualErrors(k.expectVisual).map((e) => `${at}: ${e}`)), !isReplay(k.replay))
        errs.push(`${at}: replay must be what \`interact\` wrote when it saved the check (viewport, device, buffer, camera, frame, software); save the check again`);
    }
    if (!Array.isArray(k.expect) || !k.expect.length && !(v2 && visual))
      return errs.push(`${at}: expect needs at least one predicate`);
    for (let p of k.expect) {
      if (!isObj(p) || typeof p.path !== "string") {
        errs.push(`${at}: each predicate needs a path`);
        continue;
      }
      if (!tests && !inSchema(schema, p.path.split(".")))
        errs.push(`${at}: expect path "${p.path}" is not in schema`);
      if (!OPS.includes(p.op))
        errs.push(`${at}: "${p.path}" op must be one of ${OPS.join(" ")}`);
      else if (p.op !== "exists" && !("value" in p))
        errs.push(`${at}: "${p.path}" ${p.op} needs a value`);
      else if (p.op === "in" && !Array.isArray(p.value))
        errs.push(`${at}: "${p.path}" in needs a list of values`);
    }
  }), errs;
}
function readIssued() {
  let text;
  try {
    text = readFileSync3(issuedFile(), "utf8");
  } catch (e) {
    if (e.code === "ENOENT")
      return [];
    throw e;
  }
  let r = null;
  try {
    r = JSON.parse(text);
  } catch {}
  if (!Array.isArray(r) || !r.every(isIssued) || new Set(r.map((x) => x.project)).size !== r.length)
    throw Error(`${issuedFile()} is not a list of issued contracts, so no contract can be issued or checked against it; it was left as it is: fix it or move it aside`);
  return r;
}
function onDisk(project) {
  try {
    let path = join3(project, FILE);
    if (realpathSync2(project) !== project || !lstatSync2(path).isFile())
      return null;
    let c = JSON.parse(readFileSync3(path, "utf8"));
    return { c, hash: hashOf(c) };
  } catch {
    return null;
  }
}
function settle(r) {
  if (!r.pending)
    return r;
  let now = onDisk(r.project)?.hash;
  return now === r.pending.hash ? { project: r.project, hash: r.pending.hash, issued: r.pending.issued } : now !== void 0 && now === r.hash ? { project: r.project, hash: r.hash, issued: r.issued } : r;
}
async function saveContract(cwd, contract) {
  let c = JSON.parse(JSON.stringify({ ...contract, issued: (/* @__PURE__ */ new Date()).toISOString() })), errs = validateContract(c);
  if (errs.length)
    throw Error(`game contract is not valid:
${errs.join(`
`)}`);
  let project = realpathSync2(cwd), registry = issuedFile(), next = { hash: hashOf(c), issued: c.issued };
  return mkdirSync2(dirname2(registry), { recursive: !0 }), locked(registry, (held) => {
    let records = readIssued().map(settle), was = records.find((r) => r.project === project);
    if (!was) {
      let had = onDisk(project);
      if (had && !validateContract(had.c).length)
        was = { hash: had.hash, issued: ((t) => isTime(t) ? t : c.issued)(had.c.issued) };
    }
    let record = (r) => held.stage(registry, JSON.stringify([...records.filter((x) => x.project !== project), r], null, 2) + `
`)(), replace = held.stage(join3(project, FILE), JSON.stringify(c, null, 2) + `
`, join3(harnessDir(project), `${FILE}.${held.token}.tmp`));
    return record({ project, hash: was?.hash ?? null, issued: was?.issued ?? null, pending: next }), replace(), record({ project, ...next }), c;
  });
}
function loadChecks(cwd, opts = {}) {
  let project = realpathSync2(cwd), file = opts.file ?? FILE, path = join3(project, file);
  if (!existsSync2(path))
    throw new MissingChecks(file === FILE ? `no ${FILE} in ${project}; run \`contract\` with the user's prompt` : `no ${file} in ${project}`);
  let bytes = readFileSync3(path), text = bytes.toString("utf8"), c;
  try {
    c = parseJson(text);
  } catch (e) {
    throw Error(`${file} is not JSON: ${e.message}`);
  }
  if (file !== FILE && repeatedVisualKey(text))
    throw Error(`${file} ${REPEATED}`);
  let rec = opts.ci || file !== FILE ? void 0 : readIssued().find((r) => r.project === project);
  if (rec) {
    let hash = hashOf(c);
    if (hash !== rec.hash && hash !== rec.pending?.hash)
      throw Error(HAND_EDITED);
  }
  let errs = validateContract(c, { tests: file !== FILE });
  if (errs.length)
    throw Error(`${file} is not valid:
${errs.join(`
`)}`);
  return { contract: c, checks: { file, digest: digest(bytes) } };
}
function checksIfPresent(cwd, opts = {}) {
  return existsSync2(join3(realpathSync2(cwd), opts.file ?? FILE)) ? loadChecks(cwd, opts) : null;
}
function visualVerdict(want, seen, saved) {
  if ("unavailable" in seen)
    return { ok: !1, unavailable: seen.unavailable, detail: `no evidence of the picture (${seen.unavailable})` };
  let v = seen.view, at = (b, camera, frame) => `a ${b.join(" × ")} px buffer, ${camera} camera, frame ${frame}`;
  if (v.skipped)
    return { ok: !1, unavailable: "stale", detail: "no evidence of the picture (stale): the play's last frame was not drawn" };
  if (saved && (v.buffer[0] !== saved.buffer[0] || v.buffer[1] !== saved.buffer[1] || v.camera !== saved.camera || v.frame !== saved.frame))
    return { ok: !1, unavailable: "replay", detail: `no evidence of the picture (replay): saved on ${at(saved.buffer, saved.camera, saved.frame)}, and this play ended on ${at(v.buffer, v.camera, v.frame)}` };
  let wrong = Object.entries(want).flatMap(([name, w], i) => {
    let px = seen.pixels[i] ?? 0;
    return px > 0 && (w.minCoverage === void 0 || px / seen.area >= w.minCoverage) ? [] : [px > 0 ? `${name} shows in ${px} of ${seen.area} px, expected a share of at least ${w.minCoverage}` : `${name} shows in no pixel`];
  });
  return { ok: !wrong.length, detail: wrong.join("; ") };
}
function replayRefusal(saved, now, software) {
  let at = (w, h, d, phone) => `${w} × ${h} at pixel ratio ${d}${phone ? " on a phone" : ""}`, [w, h, d] = saved.viewport, phone = saved.device === "phone";
  if (!now || now.width !== w || now.height !== h || (now.deviceScaleFactor ?? 1) !== d || !!now.isMobile !== phone)
    return `saved at ${at(w, h, d, phone)} and the page is ${now ? at(now.width, now.height, now.deviceScaleFactor ?? 1, !!now.isMobile) : "of no known size"}: \`open\` it with that size, dpr and device, or save the check again`;
  if (software === null)
    return `saved on a ${saved.software ? "software renderer" : "GPU"} and the page's renderer is named as neither a GPU nor a software renderer, so nothing says it draws the same: open it where WebGL names its renderer`;
  return saved.software === software ? "" : `saved on a ${saved.software ? "software renderer" : "GPU"} and the page draws on a ${software ? "software renderer" : "GPU"}, whose pixels may differ: save the check again here`;
}
function predicates(e, field = "expect") {
  if (!isObj(e) || !Object.keys(e).length)
    throw Error(`${field} must be an object of dotted paths into observe() and their values, as { score: 1, "player.x": [2.9, 3.1] }`);
  return Object.entries(e).flatMap(([path, v]) => {
    if (v === null)
      return [{ path, op: "exists" }];
    if (Array.isArray(v) && v.length === 2 && v.every((n) => typeof n === "number"))
      return [{ path, op: ">=", value: v[0] }, { path, op: "<=", value: v[1] }];
    if (Array.isArray(v) && v.length)
      return [{ path, op: "in", value: v }];
    if (Array.isArray(v))
      return [{ path, op: "==", value: [] }];
    if (["number", "string", "boolean"].includes(typeof v))
      return [{ path, op: "==", value: v }];
    throw Error(`${field} "${path}": use a number, string or boolean (equal), [min, max] (a range; two numbers are always a range), a list of other values (one of them; [null] is null), [] (an empty list) or null (exists)`);
  });
}
function holds(p, got) {
  if (got === void 0)
    return !1;
  if (p.op === "exists")
    return !0;
  let v = p.value, g = got, eq = (x) => typeof g === "number" && typeof x === "number" ? Math.abs(g - x) < 0.000001 : isDeepStrictEqual(got, x);
  return p.op === "in" ? Array.isArray(v) && v.some(eq) : p.op === "==" ? eq(v) : p.op === "!=" ? !eq(v) : p.op === "<" ? g < v : p.op === "<=" ? g <= v : p.op === ">" ? g > v : g >= v;
}
function verdicts(preds, state) {
  let by = /* @__PURE__ */ new Map;
  for (let p of preds)
    by.set(p.path, [...by.get(p.path) ?? [], p]);
  return [...by].map(([path, ps]) => {
    let got = pathValue(state, path), lo = ps.find((p) => p.op === ">="), hi = ps.find((p) => p.op === "<="), want = ps.length === 2 && lo && hi ? `${show(lo.value)} to ${show(hi.value)}` : ps.map((p) => p.op === "exists" ? "to exist" : p.op === "==" ? show(p.value) : p.op === "in" ? `one of ${p.value.map(show).join(", ")}` : `${SYM[p.op]} ${show(p.value)}`).join(" and "), cond = want === "to exist" ? "exists" : ps.length === 1 && ps[0].op === "==" ? `== ${want}` : want;
    return { path, ok: ps.every((p) => holds(p, got)), got, want, cond };
  });
}
function pageOf(url) {
  let u = new URL(url), path = u.pathname.replace(/\/index\.html$/, "/");
  return (["127.0.0.1", "localhost"].includes(u.hostname) ? path : u.origin + path) + u.search;
}
function onPage(c, page) {
  let elsewhere = {}, here = (k) => !k.page || pathOf(k.page) === pathOf(page) && (!queryOf(k.page) || queryOf(k.page) === queryOf(page));
  for (let k of c.keypoints)
    if (!here(k))
      elsewhere[k.page] = (elsewhere[k.page] ?? 0) + 1;
  let keypoints = c.keypoints.filter(here);
  return { contract: { ...c, keypoints }, elsewhere };
}
function elsewhereLine(elsewhere, page) {
  let at = Object.entries(elsewhere);
  if (!at.length)
    return "";
  let n = at.reduce((t, [, c]) => t + c, 0);
  return `${n === 1 ? "1 check was" : `${n} checks were`} saved on ${at.map(([p]) => p).join(", ")}, not the open page (${page}), so ${n === 1 ? "it was" : "they were"} not run; open ${at.length === 1 ? "that page" : "each page"} to rerun ${n === 1 ? "it" : "them"}.`;
}
function savedPlay(steps) {
  let n = leadCount(steps), lead = steps.slice(0, n);
  if (lead.some((s) => !isObj(s.state)))
    throw Error("state step needs an object for window.__game.setState, as { state: { player: { x: 2, z: 0 } } }");
  let wait = lead.reduce((t, s) => t + Number(s.frames ?? 1), 0);
  return { state: leadState(steps), actions: [...wait ? [{ wait }] : [], ...steps.slice(n)] };
}
function checkTarget(s, url, command, exact = !1) {
  let named = recordedGames(s).filter((g) => exact ? (g.url ?? void 0) === url && (g.command ?? void 0) === command : (!url || url === g.url) && (command ? command === g.command : !url || !g.command)), from = named.find((g) => g.url || g.command), target = exact ? { url, command } : { url: url ?? from?.url ?? void 0, command: command ?? from?.command ?? void 0 };
  return { mine: named.filter((g) => (g.url ?? void 0) === target.url && (g.command ?? void 0) === target.command && (!g.page || !from?.page || g.page === from.page)), target };
}
function savedCheck(cwd, id) {
  try {
    return JSON.parse(readFileSync3(join3(cwd, TESTS_FILE), "utf8")).keypoints.find((k) => k?.id === id) ?? null;
  } catch {
    return null;
  }
}
async function saveTest(cwd, id, steps, expect, page, drawn, seen, visual) {
  let path = join3(cwd, TESTS_FILE);
  return locked(join3(harnessDir(cwd), TESTS_FILE), (held) => {
    let c = { v: 1, keypoints: [] }, text = existsSync2(path) ? readFileSync3(path, "utf8") : null;
    if (text !== null) {
      try {
        c = parseJson(text);
      } catch (e) {
        throw Error(`${TESTS_FILE} is not JSON (${e.message}); fix it before saving another check`);
      }
      if (repeatedVisualKey(text))
        throw Error(`${TESTS_FILE} ${REPEATED}; fix it before saving another check`);
    }
    let had = c?.keypoints === void 0 ? [] : c.keypoints;
    if (!c || typeof c !== "object" || Array.isArray(c) || !Array.isArray(had))
      throw Error(`${TESTS_FILE} is not an object with a keypoints list; fix it before saving another check`);
    let invalid = had.length ? validateContract(c, { tests: !0 }) : c.v !== 1 && c.v !== 2 ? ["v must be 1 or 2"] : [];
    if (invalid.length)
      throw Error(`${TESTS_FILE} is not valid, so no check was saved over it; fix it before saving another check:
${invalid.join(`
`)}`);
    let k = { id, title: id, ...savedPlay(steps), frames: 0, expect, ...page && { page }, ...drawn && { drawn }, ...visual && { expectVisual: visual.expect, replay: visual.replay } }, now = had.find((x) => x.id === id) ?? null;
    if (seen !== void 0 && !isDeepStrictEqual(now, seen))
      throw Error(`check "${id}" in ${TESTS_FILE} was ${now ? seen ? "changed" : "saved" : "removed"} by another call while this one played, so this save did not write over it; play it again to replace it`);
    if (c.keypoints = [...had.filter((x) => x.id !== id), k], visual)
      c.v = 2;
    let errs = validateContract(c, { tests: !0 });
    if (errs.length)
      throw Error(`${TESTS_FILE} would not be valid, so the check was not saved:
${errs.join(`
`)}`);
    return held.stage(path, JSON.stringify(c, null, 2) + `
`)(), c.keypoints.length;
  });
}
function contractInstructions(prompt, opts = {}) {
  let vp = contractViewport(opts), vpDesc = vp.device === "phone" ? `${vp.width}x${vp.height} CSS pixels (portrait phone, dpr ${vp.deviceScaleFactor})` : opts.viewport ? `${vp.width}x${vp.height} CSS pixels (dpr ${vp.deviceScaleFactor})` : `${vp.width}x${vp.height} CSS pixels`;
  return `Write a game contract for this prompt, as one JSON object. Do not write any game code.

PROMPT:
${prompt}

FORMAT (TypeScript):
interface Contract { v: 1; prompt: string; schema: Schema; keypoints: Keypoint[]; device?: "phone"; viewport?: [number, number, number] }
type Schema = { [key: string]: string | Schema | [Schema | string] }   // mirrors window.__game.observe(); leaves are "type: meaning", arrays hold one item shape
interface Keypoint {
  id: string;                    // unique, kebab-case
  title: string;                 // what the player would notice, e.g. "eating food grows the snake by one"
  state: object;                 // passed to window.__game.setState() on a freshly loaded page; top-level keys must be in schema
  actions: Action[];             // bounded inputs, each advances one frame unless it says frames
  frames?: number;               // frames stepped after the actions, 0..${MAX_FRAMES} (default 60)
  expect: { path: string; op: ${OPS.map((o) => `"${o}"`).join(" | ")}; value?: any }[];   // at least one; path is dotted (head.x, body.length, body.0.x)
}
type Action = { key: string; down?: boolean; frames?: number } | { mouse: "click" | "down" | "up" | "move"; x: number; y: number; button?: string }
  | { touch: "start" | "move" | "end"; x: number; y: number } | { wait: number } | { action: string; [arg: string]: any };   // an action reaches __game.act whole, with its arguments
// mouse and touch x, y are page coordinates on a ${vpDesc} page, the game's canvas filling it

RULES:
- Constructible: setState alone must reach each keypoint's starting point. Set every value the outcome depends on (positions, direction, food, alive), so no keypoint depends on another or on the starting layout.
- Bounded: a fixed, small number of frames. Count them: the game advances exactly one frame per action and per frame stepped.
- Verifiable: every expect.path names a key of observe() that is in schema, with an exact value or a bound. Nothing about looks or feel, and no key that only says something is drawn (visible, glowing, lensed): the game reports it whether or not it is drawn. A scene that is mostly to look at gets few keypoints: its controls and what they change.
- Bounds, not derivations: where the prompt states a number, expect it; elsewhere expect a direction or a generous range (speed > 0, score increased), never a value you had to compute.
- 8 to 20 keypoints, one behaviour each, covering every rule the prompt states (movement, scoring, winning, losing, special mechanics) and its edge cases.
- The schema is also the contract for the game code: the game must expose window.__game = { describe, observe, act, setState } returning exactly these keys.
- Keep the user's prompt verbatim in "prompt". Leave out "issued"; the harness sets it.
- This brief is all you need: do not read the harness's source or any other file, and do not run code to work out values. Write the draft in a few minutes.

EXAMPLE (two of its keypoints):
${JSON.stringify(EXAMPLE, null, 2)}`;
}
var drawnOn = (info) => {
  let r = String(info?.renderer ?? "");
  return /on WebGPU$/.test(r) ? "webgpu" : /WebGL 2 backend/.test(r) ? "webgl2" : void 0;
}, OPS, FILE = "game-contract.json", MAX_FRAMES = 600, MAX_ACTION_FRAMES, SAFE_KEYPOINT_ID, VIEWPORT, VIEWPORTS, ACTION_KINDS, TEST_KINDS, TESTS_FILE = "game-tests.json", HAND_EDITED, issuedFile = () => join3(harnessHome(), "issued.json"), isObj = (x) => !!x && typeof x === "object" && !Array.isArray(x), isCount = (x) => Number.isInteger(x) && x >= 0, isPositiveNumber = (x) => typeof x === "number" && Number.isFinite(x) && x > 0, isSafeKeypointId = (id, tests) => {
  if (id.includes(".."))
    return !1;
  if (!tests)
    return SAFE_KEYPOINT_ID.test(id);
  return id.length <= 128 && id.trim().length > 0 && !id.startsWith(".") && !/[\\/\x00-\x1f\x7f]/.test(id);
}, REPEATED = "holds expectVisual, or a key inside one, twice in one object, where JSON keeps only the last: keep one of each", REPLAY_KEYS, isReplay = (r) => isObj(r) && Object.keys(r).every((key) => REPLAY_KEYS.includes(key)) && Array.isArray(r.viewport) && r.viewport.length === 3 && r.viewport.every(isPositiveNumber) && (r.device === void 0 || r.device === "phone") && Array.isArray(r.buffer) && r.buffer.length === 2 && r.buffer.every((n) => isCount(n) && n > 0) && (r.camera === "perspective" || r.camera === "orthographic") && isCount(r.frame) && typeof r.software === "boolean", canonical = (x) => Array.isArray(x) ? `[${x.map(canonical).join(",")}]` : isObj(x) ? `{${Object.keys(x).sort().map((k) => `${JSON.stringify(k)}:${canonical(x[k])}`).join(",")}}` : JSON.stringify(x), hashOf = (c) => createHash2("sha256").update(canonical(c)).digest("hex"), isTime = (x) => typeof x === "string" && !Number.isNaN(Date.parse(x)), isPair = (x) => typeof x.hash === "string" && /^[0-9a-f]{64}$/.test(x.hash) && isTime(x.issued), isIssued = (r) => isObj(r) && typeof r.project === "string" && !!r.project && (r.pending === void 0 ? isPair(r) : isObj(r.pending) && isPair(r.pending) && Object.keys(r.pending).every((k) => k === "hash" || k === "issued") && (isPair(r) || r.hash === null && r.issued === null)), MissingChecks, pathValue = (o, path) => path.split(".").reduce((v, k) => v?.[k], o), show = (v) => {
  let s = v === void 0 ? "nothing" : JSON.stringify(v) ?? String(v);
  return s.length > 200 ? `${s.slice(0, 200)}…` : s;
}, SYM, pathOf = (page) => /^https?:/.test(page) ? new URL(page).pathname : page.replace(/\?.*$/, ""), queryOf = (page) => {
  let i = page.indexOf("?");
  return i < 0 ? "" : page.slice(i);
}, isSetup = (s) => isObj(s) && ("state" in s) && !("action" in s), leadCount = (steps) => ((i) => i < 0 ? steps.length : i)(steps.findIndex((s) => !isSetup(s))), leadState = (steps) => Object.assign({}, ...steps.slice(0, leadCount(steps)).map((s) => s.state)), recordedGames = (s) => Object.entries({ ...s.url || s.command || s.server ? { main: { url: s.url, command: s.command, server: s.server } } : {}, ...s.games }).map(([name, g]) => ({ name, ...g })).sort((a, b) => (b.at ?? "").localeCompare(a.at ?? "")), EXAMPLE;
var init_contract = __esm(() => {
  init_state();
  init_fingerprint();
  OPS = ["==", "!=", "<", "<=", ">", ">=", "in", "exists"], MAX_ACTION_FRAMES = MAX_FRAMES, SAFE_KEYPOINT_ID = /^[a-z0-9][a-z0-9._-]{0,63}$/i, VIEWPORT = { width: 1280, height: 800 }, VIEWPORTS = { phone: [390, 844, 3], tablet: [820, 1180, 2], laptop: [1440, 900, 2], desktop: [1920, 1080, 1] };
  ACTION_KINDS = ["key", "mouse", "touch", "wait", "action"], TEST_KINDS = [...ACTION_KINDS, "state", "until", "wheel", "scroll", "resize", "pad"], HAND_EDITED = `${FILE} was changed by hand; run \`contract\` again with the user's prompt`;
  REPLAY_KEYS = ["viewport", "device", "buffer", "camera", "frame", "software"];
  MissingChecks = class MissingChecks extends Error {
  };
  SYM = { "!=": "not", "<": "<", "<=": "≤", ">": ">", ">=": "≥" };
  EXAMPLE = {
    v: 1,
    prompt: "Snake on a 20x20 grid that moves one cell per frame, with two portals.",
    schema: {
      frame: "number: frames since load",
      score: "number: food eaten",
      alive: "boolean",
      head: { x: "number: column 0..19", y: "number: row 0..19, up is +y" },
      body: [{ x: "number", y: "number" }],
      food: { x: "number", y: "number" },
      portals: [{ x: "number", y: "number" }],
      dir: "string: up | down | left | right"
    },
    keypoints: [
      {
        id: "eat-grows",
        title: "eating food grows the snake by one",
        frames: 1,
        actions: [],
        state: { alive: !0, score: 0, dir: "right", head: { x: 3, y: 3 }, body: [{ x: 2, y: 3 }, { x: 1, y: 3 }], food: { x: 4, y: 3 } },
        expect: [{ path: "score", op: "==", value: 1 }, { path: "body.length", op: "==", value: 3 }]
      },
      {
        id: "turn-up",
        title: "ArrowUp turns the snake up",
        frames: 2,
        actions: [{ key: "ArrowUp" }],
        state: { alive: !0, dir: "right", head: { x: 3, y: 3 }, body: [{ x: 2, y: 3 }, { x: 1, y: 3 }], food: { x: 10, y: 10 } },
        expect: [{ path: "dir", op: "==", value: "up" }, { path: "head.y", op: "==", value: 6 }]
      }
    ]
  };
});

init_fingerprint();
init_state();
init_contract();
import { existsSync as existsSync4, readFileSync as readFileSync5, realpathSync as realpathSync3, rmSync as rmSync2, writeFileSync as writeFileSync2 } from "node:fs";
import { createHash as createHash3 } from "node:crypto";
import { tmpdir as tmpdir2 } from "node:os";
import { dirname as dirname4, extname as extname2, isAbsolute as isAbsolute3, join as join5, relative, resolve, sep as sep3 } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { json } from "node:stream/consumers";

init_state();
var DEFAULT_CONTROL_TIMEOUT_MS = 150000;
function controlTimeoutMs() {
  let raw = Number(process.env.PAPRIKA3D_CONTROL_TIMEOUT_MS);
  return Number.isFinite(raw) && raw > 0 ? raw : DEFAULT_CONTROL_TIMEOUT_MS;
}
function isTimeoutError(e) {
  let err = e;
  return err?.name === "TimeoutError" || err?.name === "AbortError" || err?.code === "ABORT_ERR";
}
async function askServer(dir, body, s = readState(dir).server) {
  if (!s)
    return { kind: "gone" };
  let timeoutMs = controlTimeoutMs(), timeoutMsg = `control socket timed out after ${timeoutMs >= 1000 ? `${Math.round(timeoutMs / 1000)} s` : `${timeoutMs} ms`}`, res;
  try {
    res = await fetch(`http://127.0.0.1:${s.port}/check`, { method: "POST", body: JSON.stringify({ token: s.token, ...body }), signal: AbortSignal.timeout(timeoutMs) });
  } catch (e) {
    if (isTimeoutError(e))
      return { kind: "timeout", message: timeoutMsg };
    return { kind: "gone" };
  }
  if (res.status === 403 || res.status === 409) {
    let text = await res.text().catch(() => "");
    return { kind: "refused", status: res.status, message: text.trim() || void 0 };
  }
  if (!res.ok) {
    let raw = "";
    try {
      raw = await res.text();
    } catch (e) {
      if (isTimeoutError(e))
        return { kind: "timeout", message: timeoutMsg };
    }
    let message;
    try {
      let parsed = JSON.parse(raw);
      if (typeof parsed?.error === "string" && parsed.error)
        message = parsed.error;
    } catch {}
    return { kind: "error", status: res.status, message: message ?? (raw.trim() || `HTTP ${res.status}`) };
  }
  let data;
  try {
    data = await res.json();
  } catch (e) {
    if (isTimeoutError(e))
      return { kind: "timeout", message: timeoutMsg };
    return { kind: "error", status: res.status, message: `malformed JSON from control socket: ${e.message}` };
  }
  if (!data || typeof data !== "object" || Array.isArray(data))
    return { kind: "error", status: res.status, message: "malformed reply from control socket" };
  let reply = data;
  if (reply.cancelled === !0)
    return { kind: "cancelled" };
  return { kind: "ok", reply };
}

import { appendFileSync, closeSync as closeSync2, existsSync as existsSync3, openSync as openSync2, readdirSync as readdirSync3, readFileSync as readFileSync4, readSync as readSync2, statSync as statSync3 } from "node:fs";
import { basename as basename2, dirname as dirname3, isAbsolute as isAbsolute2, join as join4, sep as sep2 } from "node:path";
import { tmpdir } from "node:os";
var mtime = (f) => {
  try {
    return statSync3(f).mtimeMs;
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
  if (typeof transcript !== "string" || !existsSync3(transcript))
    return [];
  let steps = /* @__PURE__ */ new Map;
  for (let line of readFileSync4(transcript, "utf8").split(`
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
var codexRunFile = (session) => join4(tmpdir(), `paprika3d-codex-runs-${session.replace(/[^\w.-]/g, "_")}.txt`), isRun = (path) => isAbsolute2(path) && basename2(dirname3(path)) === "runs" && basename2(dirname3(dirname3(path))) === "paprika3d";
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
    return [...new Set(readFileSync4(codexRunFile(session), "utf8").split(`
`).filter(isRun))];
  } catch {
    return [];
  }
}
function sessionRuns(transcript, sessionId, batch = []) {
  if (typeof transcript !== "string" || !existsSync3(transcript))
    return null;
  let sub = join4(dirname3(transcript), sessionId, "subagents");
  return runsIn([transcript, ...existsSync3(sub) ? readdirSync3(sub).filter((f) => f.endsWith(".jsonl")).map((f) => join4(sub, f)) : []], batch);
}
var leadRuns = (transcript) => typeof transcript === "string" && existsSync3(transcript) ? runsIn([transcript]) : [];
function runsIn(files, batch = []) {
  let ids = /* @__PURE__ */ new Set, runs = /* @__PURE__ */ new Set, named = (json) => {
    let text = json.replace(/\\\\/g, "/");
    for (let m of text.matchAll(/(?:Run folder|Picture): ((?:\/|[A-Za-z]:\/)(?:[^"\\\r\n]*?\/)?paprika3d\/runs\/[^"\\/\r\n]+)/g))
      runs.add(sep2 === "\\" ? m[1].replace(/\//g, "\\") : m[1]);
  };
  for (let c of batch)
    if (c.tool_name.startsWith("mcp__plugin_paprika3d_paprika__"))
      named(JSON.stringify(c.tool_response ?? ""));
  for (let f of files) {
    let text = readFileSync4(f, "utf8"), agySteps = /* @__PURE__ */ new Set;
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
        return readdirSync3(d, { withFileTypes: !0 });
      } catch {
        return [];
      }
    })()) {
      if (found.length >= max || ++seen > 5000)
        return;
      if (e.name.startsWith(".") || SKIP.has(e.name))
        continue;
      let p = join4(d, e.name);
      if (e.isDirectory())
        walk(p, depth + 1);
      else if (SOURCE.test(e.name) && !COPIES.has(e.name) && mtime(p) > since && keep(p))
        found.push(p);
    }
  }(root, 0), found;
}
function sessionBegan(transcript) {
  try {
    let f = String(transcript), head = Buffer.alloc(65536), fd = openSync2(f, "r"), n = readSync2(fd, head, 0, head.length, 0);
    closeSync2(fd);
    let at = [...head.toString("utf8", 0, n).matchAll(/"(?:timestamp|created_at)":"([^"]+)"/g)].map((m) => Date.parse(m[1])).concat(statSync3(f).birthtimeMs).filter((t) => t > 0);
    return at.length ? Math.min(...at) : 0;
  } catch {
    return 0;
  }
}

var FILE_TOOLS = /* @__PURE__ */ new Set(["Edit", "Write", "NotebookEdit", "write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content", "sed_file", "notebook_edit"]), SHELL_TOOLS = /* @__PURE__ */ new Set(["Bash", "run_command"]), input = await json(process.stdin).catch(() => null);
if (!input)
  process.exit(0);
var agy = input.hookEventName === "PostInvocation" || !!input.toolCall || "conversationId" in input && !("session_id" in input);
function quiet() {
  if (agy)
    console.log("{}");
  process.exit(0);
}
var sessionId = String(input.session_id ?? input.conversationId ?? ""), codex = process.argv.includes("--codex");
if (codex && input.tool_name === "mcp__paprika__open")
  recordCodexOpen(sessionId, input.tool_response), process.exit(0);
var transcript = input.transcript_path ?? input.transcriptPath, inputCwd = String(input.cwd ?? input.workspacePaths?.[0] ?? "."), calls = input.tool_calls ?? (input.tool_name ? [input] : null) ?? (input.toolCall ? [normalizeAgyCall(input.toolCall)] : null) ?? (input.hookEventName === "PostInvocation" ? invocationCalls(transcript, Number(input.initialNumSteps ?? 0)) : []), fileOf = (i) => String(i?.file_path ?? i?.notebook_path ?? i?.Path ?? i?.TargetFile ?? i?.path ?? ""), edits = calls.flatMap((c) => codex && c.tool_name === "apply_patch" ? [...String(c.tool_input?.command ?? "").matchAll(/^\*\*\* (?:Add File: |Update File: |Delete File: |Move to: )([^\r\n]+)$/gm)].map((match) => ({ ref: c.tool_use_id ?? "", file: match[1] })) : FILE_TOOLS.has(c.tool_name) ? [{ ref: c.tool_use_id ?? "", file: fileOf(c.tool_input) }] : []).filter((edit) => edit.file), shell = calls.filter((c) => SHELL_TOOLS.has(c.tool_name)), session = input.agent_id ? `${sessionId}/${input.agent_id}` : sessionId, REMIND = (page) => `paprika3d: ${page} loads three.js and has not been opened in this session. \`open\` runs it in headless Chrome on a paused clock, \`look\` shows what a viewer sees, and \`interact\` plays it and returns the state.`, THREE = /from\s*["'](?:three|three\/[^"']+|@react-three\/[^"']+)["']|import\s*\(\s*["']three["']|require\(\s*["']three["']\)|["']three["']\s*:|three\.module(?:\.min)?\.js|\/build\/three\./, readOr = (f) => {
  try {
    return readFileSync5(f, "utf8");
  } catch {
    return "";
  }
};
if (!edits.length && !shell.length)
  quiet();
var CONTRACT = process.argv.includes("--contract"), FILE2 = CONTRACT ? "game-contract.json" : "game-tests.json";
function project(from) {
  for (let d = resolve(from);; d = dirname4(d)) {
    if (existsSync4(join5(d, FILE2)) || existsSync4(join5(d, "paprika3d", "state.json")) && (!CONTRACT || readState(d).lastCheck?.checks?.file === FILE2))
      return d;
    if (dirname4(d) === d)
      return null;
  }
}
var dir = edits.map((e) => project(dirname4(resolve(inputCwd, e.file)))).find(Boolean) ?? project(inputCwd);
function deliver(text) {
  if (agy)
    console.log(JSON.stringify(input.hookEventName === "PostInvocation" || input.hookEventName === "PreInvocation" ? { injectSteps: [{ systemMessage: { systemMessage: text } }] } : {})), process.exit(0);
  let inline = !1;
  if (!codex && process.env.CLAUDE_PID)
    if (process.platform === "win32")
      inline = !0;
    else {
      let p = spawnSync("ps", ["-o", "args=", "-p", process.env.CLAUDE_PID], { encoding: "utf8" });
      inline = !!p.error || p.status !== 0 || !(p.stdout ?? "").trim() || /(^|\s)(-p|--print)(\s|$)/.test(p.stdout) && !/--input-format[ =]stream-json/.test(p.stdout);
    }
  if (codex || inline)
    console.log(JSON.stringify({ hookSpecificOutput: { hookEventName: input.hook_event_name ?? "PostToolBatch", additionalContext: text } })), process.exit(0);
  console.error(text), process.exit(2);
}
var READS = /^\s*(?:sudo\s+)?(?:git|cat|nl|head|tail|less|more|grep|egrep|rg|wc|ls|diff|stat|file|bat|open|code|du|md5sum|shasum|(?:sed|g?awk)(?!.*\s(?:-[a-zA-Z]*i|--in-place)\b))\b/, esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
function segments(text) {
  let out = [], tags = [], cur = "", q = "", push = () => {
    if (cur.trim())
      out.push(cur);
    cur = "";
  };
  for (let i = 0;i < text.length; i++) {
    let ch = text[i];
    if (q) {
      if (cur += ch, ch === "\\" && q === '"')
        cur += text[++i] ?? "";
      else if (ch === q)
        q = "";
      continue;
    }
    if (ch === "\\") {
      cur += ch + (text[++i] ?? "");
      continue;
    }
    if (ch === "'" || ch === '"') {
      q = ch, cur += ch;
      continue;
    }
    let doc = ch === "<" ? /^<<(-?)\s*(['"]?)([\w.-]+)\2/.exec(text.slice(i)) : null;
    if (doc) {
      tags.push({ tag: doc[3], tabs: !!doc[1] }), cur += doc[0], i += doc[0].length - 1;
      continue;
    }
    if (ch === `
`) {
      push();
      for (let { tag, tabs } of tags.splice(0))
        for (;; ) {
          let end = text.indexOf(`
`, i + 1), line = text.slice(i + 1, end < 0 ? text.length : end);
          if (i = end < 0 ? text.length : end, (tabs ? line.replace(/^\t+/, "") : line).trimEnd() === tag || end < 0)
            break;
        }
      continue;
    }
    if (ch === ";" || ch === "|" || ch === "&" && text[i + 1] === "&") {
      if (push(), text[i + 1] === ch)
        i++;
      continue;
    }
    cur += ch;
  }
  return push(), out;
}
var SCRIPT = /(?:^|\s)(?:node|bun|deno|tsx|ts-node|python3?)\s+(?:run\s+)?(?:-\S+\s+)*(['"]?)([^\s'"]+\.(?:m?[jt]s|cjs|py))\1/;
function namesOf(file, from, commands) {
  let dirs = [from, ...commands.flatMap((c) => {
    let m = /^\s*cd\s+(['"]?)([^'"\s]+)\1\s*$/.exec(c);
    return m ? [resolve(from, m[2])] : [];
  })], raw = [file, ...dirs.map((d) => relative(d, file)).filter((r) => r && !r.startsWith("..") && !isAbsolute3(r))];
  return [...new Set(raw.flatMap((n) => n.includes("\\") ? [n, n.replace(/\\/g, "/")] : [n]))];
}
function writes(commands, file, cwd) {
  let list = segments(commands), names = namesOf(file, cwd, list), named = (name) => new RegExp(`(?:^|[\\s'"=(<>])(?:\\./)?${esc(name)}(?:$|[\\s'")<>;|&,])`);
  return list.some((c) => {
    let hit = names.find((n) => named(n).test(c));
    if (hit)
      return !READS.test(c) || new RegExp(`>\\s*['"]?(?:\\./)?${esc(hit)}`).test(c);
    let script = READS.test(c) ? void 0 : SCRIPT.exec(c)?.[2], source = script && readOr(resolve(cwd, script)), rel = relative(cwd, file);
    return !!source && namesOf(file, dirname4(resolve(cwd, script)), []).concat(rel.includes("\\") ? [rel, rel.replace(/\\/g, "/")] : [rel]).some((n) => new RegExp(`(?:^|[^\\w.-])(?:\\./)?${esc(n)}(?:$|[^\\w.-])`).test(source));
  });
}
var real = (p) => {
  try {
    return realpathSync3(p);
  } catch {
    return p;
  }
}, projectOf = (run) => real(resolve(run, "..", "..", "..")), runs, ownRuns = () => runs !== void 0 ? runs : runs = (codex ? codexRuns(sessionId) : sessionRuns(transcript, sessionId, calls)) ?? null, opened = () => ownRuns()?.map(projectOf) ?? null;
function remind() {
  let mark = join5(tmpdir2(), `paprika3d-reminded-${sessionId.replace(/[^\w.-]/g, "_")}`);
  if (existsSync4(mark))
    quiet();
  let cwd = resolve(inputCwd), page = (f) => /\.(html|jsx?|tsx?)$/.test(f) && THREE.test(readOr(f)), pages = edits.map((e) => resolve(cwd, e.file)).filter(page), commands = shell.map((c) => String(c.tool_input?.command ?? c.tool_input?.CommandLine ?? "")).join(`
`), since = !pages.length && shell.length && !cwd.split(sep3).includes("node_modules") ? sessionBegan(transcript) : 0;
  if (since)
    pages.push(...sourcesSince(cwd, since, (f) => writes(commands, f, cwd) && page(f), 1));
  if (!pages.length)
    quiet();
  try {
    writeFileSync2(mark, "", { flag: "wx" });
  } catch {
    quiet();
  }
  let roots = [cwd, ...pages.map((p) => dirname4(p))], mine = opened();
  if (!!mine && roots.some((r) => {
    let p = real(r);
    return mine.some((o) => p === o || p.startsWith(o + sep3));
  }))
    quiet();
  let rel = relative(cwd, pages[0]).replace(/\\/g, "/");
  deliver(REMIND(rel && !rel.startsWith("..") && !isAbsolute3(rel) ? rel : pages[0]));
}
if (!dir)
  remind();
var state = readState(dir), saved = existsSync4(join5(dir, FILE2));
if (!saved && state.lastCheck?.checks?.file === FILE2) {
  let now = await forgetCheck(dir, FILE2, state).catch(() => null);
  if (state.lastCheck = now?.lastCheck ?? null, CONTRACT)
    remind();
}
var games = recordedGames(state), own = (g) => {
  let mine = ownRuns();
  return !mine || (g.run ? mine.some((r) => real(r) === real(g.run)) : opened().includes(real(dir)));
}, ours = games.filter(own);
if (!saved && !ours.some((g) => g.server))
  remind();
var ready = ours.filter((g) => g.url || g.command);
if (!ready.length)
  quiet();
var chosen = ready.find((g) => g.server) ?? ready[0], { mine, target } = checkTarget({ url: null, command: null, server: null, games: Object.fromEntries(ready.map((g) => [g.name, g])) }, chosen.url ?? void 0, chosen.command ?? void 0, !0), print = fingerprint(dir), last = state.lastCheck, page = (mine[0] ?? chosen).page, ran = (c) => c.file === FILE2 && checksDigest(dir, FILE2) === c.digest && (!c.page || !page || c.page === page);
if (last?.fingerprint === print && (last.checks ? ran(last.checks) : !saved))
  quiet();
var edit = edits.at(-1) ?? { ref: shell.at(-1).tool_use_id ?? "", file: "" }, ref = { ref: edit.ref, file: edit.file ? resolve(inputCwd, edit.file) : "", time: (/* @__PURE__ */ new Date()).toISOString(), session };
async function runFallbackCli(args) {
  let win = process.platform === "win32", child = spawn(process.execPath, args, { detached: !win, stdio: ["ignore", "pipe", "pipe"], windowsHide: !0 }), stdout = "", stderr = "", timedOut = !1, killed = !1, MAX = 67108864;
  child.stdout.setEncoding("utf8").on("data", (s) => {
    if (stdout.length < MAX)
      stdout += s;
  }), child.stderr.setEncoding("utf8").on("data", (s) => {
    if (stderr.length < MAX)
      stderr += s;
  });
  let killGroup = (sig) => {
    if (killed || !child.pid || child.exitCode !== null || child.signalCode !== null)
      return;
    if (killed = !0, win)
      try {
        spawn("taskkill", ["/pid", String(child.pid), "/t", "/f"], { stdio: "ignore", windowsHide: !0, detached: !0 }).unref();
      } catch {
        try {
          child.kill();
        } catch {}
      }
    else
      try {
        process.kill(-child.pid, sig);
      } catch {
        try {
          child.kill(sig);
        } catch {}
      }
  }, onSignal = (sig) => {
    killGroup("SIGTERM");
    let code = sig === "SIGINT" ? 130 : 143;
    if (win) {
      process.exit(code);
      return;
    }
    let force = setTimeout(() => {
      if (child.pid && child.exitCode === null && child.signalCode === null)
        try {
          process.kill(-child.pid, "SIGKILL");
        } catch {}
      process.exit(code);
    }, 1000);
    child.once("close", () => {
      clearTimeout(force), process.exit(code);
    });
  }, onTerm = () => onSignal("SIGTERM"), onInt = () => onSignal("SIGINT");
  process.on("SIGTERM", onTerm), process.on("SIGINT", onInt);
  let timer = setTimeout(() => {
    timedOut = !0, killGroup("SIGKILL");
  }, 170000);
  try {
    let status = await new Promise((ok, fail) => {
      child.once("error", fail), child.once("close", (code) => ok(code));
    });
    return { stdout, stderr, status, timedOut };
  } finally {
    clearTimeout(timer), process.off("SIGTERM", onTerm), process.off("SIGINT", onInt);
  }
}
var out = "", err = "", status = 0, canFallback = !0;
for (let g of mine) {
  if (!g.server)
    continue;
  let r = await askServer(dir, { game: g.name, edit: ref, ...!CONTRACT && { tests: saved, faults: !0 } }, g.server);
  if (r.kind === "ok") {
    out = JSON.stringify(r.reply);
    break;
  }
  if (r.kind === "cancelled")
    quiet();
  if (r.kind === "gone" || r.kind === "refused")
    continue;
  canFallback = !1, err = `paprika3d check: ${r.message ?? (r.kind === "timeout" ? "control socket timed out" : `control socket error${r.status ? ` (${r.status})` : ""}`)}`, status = 1;
  break;
}
if (!out && !err) {
  if (!canFallback)
    quiet();
  if (!saved)
    remind();
  let g = target;
  if (g.url && !g.command && /^https?:\/\//.test(g.url) && !await fetch(g.url, { signal: AbortSignal.timeout(3000) }).then(() => !0, () => !1))
    quiet();
  let cli = join5(import.meta.dirname, "../src", `cli${extname2(import.meta.filename)}`), p = await runFallbackCli([
    cli,
    "check",
    "--cwd",
    dir,
    "--json",
    ...CONTRACT ? [] : ["--tests"],
    ...g.url ? ["--url", g.url] : [],
    ...g.command ? ["--command", g.command] : [],
    "--edit-ref",
    ref.ref,
    ...ref.file ? ["--edit-file", ref.file] : [],
    "--edit-time",
    ref.time,
    "--session",
    session
  ]);
  if ({ stdout: out, stderr: err, status } = p, p.timedOut)
    out = "", err = `paprika3d check: did not finish in 170 s: ${CONTRACT ? "a keypoint's" : "a saved check's"} page may hang; run \`${CONTRACT ? "check" : "test"}\` to see which`;
}
var after = edit.file ? "edit" : "shell command", unchecked = join5(tmpdir2(), `paprika3d-unchecked-${sessionId.replace(/[^\w.-]/g, "_")}-${createHash3("sha1").update(dir).digest("hex").slice(0, 12)}`), changed, report, faults;
if (out.trim())
  ({ changed, text: report, faults } = JSON.parse(out)), rmSync2(unchecked, { force: !0 });
else if (err.includes("paprika3d check: game not ready"))
  quiet();
else {
  if (!saved)
    quiet();
  let reason = (err.trim().split(`
`).filter((l) => l.startsWith("paprika3d")).join(`
`) || err.trim() || `the check exited ${status}`).replace(/^paprika3d check: /gm, "");
  if (readOr(unchecked) === reason)
    quiet();
  writeFileSync2(unchecked, reason), deliver(`paprika3d: ${CONTRACT ? "the game contract" : "the saved checks"} could not run after your ${after}: ${reason}`);
}
changed &&= saved;
var f = faults?.closed.length || faults?.opened.length ? faults : void 0;
if (!changed && !f)
  quiet();
var was = new Set(state.lastCheck?.failing ?? []), said = CONTRACT ? [] : report.split(`
`).flatMap((l) => {
  let m = /^([✓✗]) ([\w-]+)(?:: (.*))?$/.exec(l);
  return !m ? [] : m[1] === "✗" ? [`${m[2]} ${was.has(m[2]) ? "still fails" : "now fails"} (${m[3]})`] : [`${m[2]} ${was.has(m[2]) ? "now passes" : "still passes"}`];
}), lines = report.split(`
`).filter((l) => !l.startsWith("Frames:") || l.includes("over budget")), checks = !changed ? [] : said.length ? [`paprika3d: game-tests.json after your ${after}: ${said.join("; ")}. \`test\` reruns them.`] : [`paprika3d: ${CONTRACT ? "game contract" : "saved checks (game-tests.json)"} after your ${after} (the failing ${CONTRACT ? "keypoints" : "checks"} changed):`, ...lines], recheck = !f ? [] : [
  `paprika3d: fault lines after your ${after}, on the freshly reloaded page, without a picture (a fault that needs play to show is not seen here):`,
  ...f.closed.map((l) => `  closed: ${l}`),
  ...f.opened.map((l) => `  new: ${l}`),
  ...f.open.filter((l) => !f.opened.includes(l)).map((l) => `  still open: ${l}`)
];
deliver([...checks, ...recheck].join(`
`));
