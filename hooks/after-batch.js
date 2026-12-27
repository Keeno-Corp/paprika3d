import { existsSync as existsSync3, readFileSync as readFileSync4, realpathSync as realpathSync2, rmSync as rmSync2, writeFileSync as writeFileSync2 } from "node:fs";
import { createHash as createHash2 } from "node:crypto";
import { tmpdir as tmpdir2 } from "node:os";
import { dirname as dirname3, extname as extname2, isAbsolute as isAbsolute2, join as join4, relative, resolve, sep as sep3 } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { json } from "node:stream/consumers";

import { closeSync, openSync, readdirSync, readFileSync, readSync, realpathSync, statSync } from "node:fs";
import { extname, join, sep } from "node:path";
import { createHash } from "node:crypto";
var SKIP_DIRS = /* @__PURE__ */ new Set(["node_modules", "dist", "build", "paprika3d", "paprika-loop", "paprika-swarm"]), SKIP_TOP = /* @__PURE__ */ new Set(["paprika3d", "paprika-loop", "paprika-swarm", "geo.js", "fx.js", "fx.d.ts", "navmesh.js", "three-runtime.js", "game-contract.json", "game-tests.json", "game-runtime.json", "public/game-runtime.json"]), isStoreCopy = (name, entries) => name === "game-state.js" || name === "paprika-mp.js" || name === "paprika-mp.d.ts" || name === "physics-worker.js" && entries.some((e) => e.name === "game-state.js"), BINARY = /* @__PURE__ */ new Set([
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
]), digest = (bytes) => createHash("sha256").update(bytes).digest("hex"), checksDigest = (cwd, file) => {
  try {
    return digest(readFileSync(join(cwd, file)));
  } catch {
    return;
  }
}, CHUNK = Buffer.allocUnsafe(65536);
function hashFile(h, file) {
  let fd = openSync(file, "r");
  try {
    for (let n;(n = readSync(fd, CHUNK, 0, CHUNK.length, null)) > 0; )
      h.update(CHUNK.subarray(0, n));
  } finally {
    closeSync(fd);
  }
}
var fingerprint = (cwd) => fingerprints(cwd).sources;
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
var gone = (fn, skip = !0) => {
  try {
    return fn();
  } catch (e) {
    if (!skip || e.code !== "ENOENT")
      throw e;
  }
};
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

import { chmodSync, existsSync, lstatSync, mkdirSync, readdirSync as readdirSync2, readFileSync as readFileSync2, renameSync, rmdirSync, rmSync, statSync as statSync2, unlinkSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir, hostname } from "node:os";
import { basename, dirname, join as join2 } from "node:path";
var LOCK_WAIT_MS = 1e4, pending = /* @__PURE__ */ new Set;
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
var checkedAt = (s) => [...s.runs].reverse().find((r) => r.failing)?.ts;
function forgetCheck(cwd, file, seen) {
  return updateState(cwd, (s) => {
    let c = s.lastCheck?.checks;
    if (c?.file === file && (checkedAt(s) === checkedAt(seen) || checksDigest(cwd, file) !== c.digest))
      s.lastCheck = null;
  });
}

var FILE = "game-contract.json";
var ACTION_KINDS = ["key", "mouse", "touch", "wait", "action"], TEST_KINDS = [...ACTION_KINDS, "state", "until", "wheel", "scroll", "resize", "pad"];
var HAND_EDITED = `${FILE} was changed by hand; run \`contract\` again with the user's prompt`;
var recordedGames = (s) => Object.entries({ ...s.url || s.command || s.server ? { main: { url: s.url, command: s.command, server: s.server } } : {}, ...s.games }).map(([name, g]) => ({ name, ...g })).sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""));
function checkTarget(s, url, command, exact = !1) {
  let named = recordedGames(s).filter((g) => exact ? (g.url ?? void 0) === url && (g.command ?? void 0) === command : (!url || url === g.url) && (command ? command === g.command : !url || !g.command)), from = named.find((g) => g.url || g.command), target = exact ? { url, command } : { url: url ?? from?.url ?? void 0, command: command ?? from?.command ?? void 0 };
  return { mine: named.filter((g) => (g.url ?? void 0) === target.url && (g.command ?? void 0) === target.command && (!g.page || !from?.page || g.page === from.page)), target };
}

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

import { appendFileSync, closeSync as closeSync2, existsSync as existsSync2, openSync as openSync2, readdirSync as readdirSync3, readFileSync as readFileSync3, readSync as readSync2, statSync as statSync3 } from "node:fs";
import { basename as basename2, dirname as dirname2, isAbsolute, join as join3, sep as sep2 } from "node:path";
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
  if (typeof transcript !== "string" || !existsSync2(transcript))
    return [];
  let steps = /* @__PURE__ */ new Map;
  for (let line of readFileSync3(transcript, "utf8").split(`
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
var codexRunFile = (session) => join3(tmpdir(), `paprika3d-codex-runs-${session.replace(/[^\w.-]/g, "_")}.txt`), isRun = (path) => isAbsolute(path) && basename2(dirname2(path)) === "runs" && basename2(dirname2(dirname2(path))) === "paprika3d";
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
    return [...new Set(readFileSync3(codexRunFile(session), "utf8").split(`
`).filter(isRun))];
  } catch {
    return [];
  }
}
function sessionRuns(transcript, sessionId, batch = []) {
  if (typeof transcript !== "string" || !existsSync2(transcript))
    return null;
  let sub = join3(dirname2(transcript), sessionId, "subagents");
  return runsIn([transcript, ...existsSync2(sub) ? readdirSync3(sub).filter((f) => f.endsWith(".jsonl")).map((f) => join3(sub, f)) : []], batch);
}
var leadRuns = (transcript) => typeof transcript === "string" && existsSync2(transcript) ? runsIn([transcript]) : [];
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
    let text = readFileSync3(f, "utf8"), agySteps = /* @__PURE__ */ new Set;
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
      let p = join3(d, e.name);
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
    return readFileSync4(f, "utf8");
  } catch {
    return "";
  }
};
if (!edits.length && !shell.length)
  quiet();
var CONTRACT = process.argv.includes("--contract"), FILE2 = CONTRACT ? "game-contract.json" : "game-tests.json";
function project(from) {
  for (let d = resolve(from);; d = dirname3(d)) {
    if (existsSync3(join4(d, FILE2)) || existsSync3(join4(d, "paprika3d", "state.json")) && (!CONTRACT || readState(d).lastCheck?.checks?.file === FILE2))
      return d;
    if (dirname3(d) === d)
      return null;
  }
}
var dir = edits.map((e) => project(dirname3(resolve(inputCwd, e.file)))).find(Boolean) ?? project(inputCwd);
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
  })], raw = [file, ...dirs.map((d) => relative(d, file)).filter((r) => r && !r.startsWith("..") && !isAbsolute2(r))];
  return [...new Set(raw.flatMap((n) => n.includes("\\") ? [n, n.replace(/\\/g, "/")] : [n]))];
}
function writes(commands, file, cwd) {
  let list = segments(commands), names = namesOf(file, cwd, list), named = (name) => new RegExp(`(?:^|[\\s'"=(<>])(?:\\./)?${esc(name)}(?:$|[\\s'")<>;|&,])`);
  return list.some((c) => {
    let hit = names.find((n) => named(n).test(c));
    if (hit)
      return !READS.test(c) || new RegExp(`>\\s*['"]?(?:\\./)?${esc(hit)}`).test(c);
    let script = READS.test(c) ? void 0 : SCRIPT.exec(c)?.[2], source = script && readOr(resolve(cwd, script)), rel = relative(cwd, file);
    return !!source && namesOf(file, dirname3(resolve(cwd, script)), []).concat(rel.includes("\\") ? [rel, rel.replace(/\\/g, "/")] : [rel]).some((n) => new RegExp(`(?:^|[^\\w.-])(?:\\./)?${esc(n)}(?:$|[^\\w.-])`).test(source));
  });
}
var real = (p) => {
  try {
    return realpathSync2(p);
  } catch {
    return p;
  }
}, projectOf = (run) => real(resolve(run, "..", "..", "..")), runs, ownRuns = () => runs !== void 0 ? runs : runs = (codex ? codexRuns(sessionId) : sessionRuns(transcript, sessionId, calls)) ?? null, opened = () => ownRuns()?.map(projectOf) ?? null;
function remind() {
  let mark = join4(tmpdir2(), `paprika3d-reminded-${sessionId.replace(/[^\w.-]/g, "_")}`);
  if (existsSync3(mark))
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
  let roots = [cwd, ...pages.map((p) => dirname3(p))], mine = opened();
  if (!!mine && roots.some((r) => {
    let p = real(r);
    return mine.some((o) => p === o || p.startsWith(o + sep3));
  }))
    quiet();
  let rel = relative(cwd, pages[0]).replace(/\\/g, "/");
  deliver(REMIND(rel && !rel.startsWith("..") && !isAbsolute2(rel) ? rel : pages[0]));
}
if (!dir)
  remind();
var state = readState(dir), saved = existsSync3(join4(dir, FILE2));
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
  let cli = join4(import.meta.dirname, "../src", `cli${extname2(import.meta.filename)}`), p = await runFallbackCli([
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
var after = edit.file ? "edit" : "shell command", unchecked = join4(tmpdir2(), `paprika3d-unchecked-${sessionId.replace(/[^\w.-]/g, "_")}-${createHash2("sha1").update(dir).digest("hex").slice(0, 12)}`), changed, report, faults;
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
