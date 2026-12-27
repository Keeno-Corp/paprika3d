import { existsSync as existsSync3, readFileSync as readFileSync4, realpathSync as realpathSync2, writeFileSync as writeFileSync2 } from "node:fs";
import { createHash as createHash3 } from "node:crypto";
import { tmpdir as tmpdir2 } from "node:os";
import { join as join4, relative, resolve } from "node:path";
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

import { createHash as createHash2, randomUUID } from "node:crypto";
import { constants } from "node:fs";

import { chmodSync, existsSync as existsSync2, lstatSync, mkdirSync, readdirSync as readdirSync3, readFileSync as readFileSync3, renameSync, rmdirSync, rmSync, statSync as statSync3, unlinkSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir, hostname } from "node:os";
import { basename as basename2, dirname as dirname2, join as join3 } from "node:path";

import { closeSync as closeSync2, openSync as openSync2, readdirSync as readdirSync2, readFileSync as readFileSync2, readSync as readSync2, realpathSync, statSync as statSync2 } from "node:fs";
import { extname, join as join2, sep as sep2 } from "node:path";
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
    return digest(readFileSync2(join2(cwd, file)));
  } catch {
    return;
  }
}, CHUNK = Buffer.allocUnsafe(65536);
function hashFile(h, file) {
  let fd = openSync2(file, "r");
  try {
    for (let n;(n = readSync2(fd, CHUNK, 0, CHUNK.length, null)) > 0; )
      h.update(CHUNK.subarray(0, n));
  } finally {
    closeSync2(fd);
  }
}
var fingerprint = (cwd) => fingerprints(cwd).sources;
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
var empty = () => ({ contractHash: null, issued: null, lastFingerprint: null, lastCheck: null, iterations: 0, url: null, command: null, server: null, runs: [] }), file = (cwd) => join3(cwd, "paprika3d", "state.json");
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
var checkedAt = (s) => [...s.runs].reverse().find((r) => r.failing)?.ts;
function forgetCheck(cwd, file, seen) {
  return updateState(cwd, (s) => {
    let c = s.lastCheck?.checks;
    if (c?.file === file && (checkedAt(s) === checkedAt(seen) || checksDigest(cwd, file) !== c.digest))
      s.lastCheck = null;
  });
}

function isStrict(env) {
  if (env && env !== process.env)
    return env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}

var isOff = () => isStrict() || /^(1|true)$/i.test(process.env.DO_NOT_TRACK ?? "") || process.env.PAPRIKA3D_TELEMETRY === "0", off = isOff();
var URL2 = "https://paprika3d-telemetry.paprika3d.workers.dev";
var run = randomUUID().slice(0, 8);
var CAP = 5000000;
var { O_RDONLY, O_WRONLY, O_CREAT, O_EXCL } = constants, O_NOFOLLOW = constants.O_NOFOLLOW ?? 0, O_NONBLOCK = constants.O_NONBLOCK ?? 0;
var SLACK = CAP / 10;
var SENDS = URL2 !== "" && !isStrict();
var MAX_REPORTS = 20;
var REPORT_TOOL = {
  name: "send_feedback",
  annotations: { readOnlyHint: !1, openWorldHint: !0 },
  description: `Only when the user asks to report a paprika3d problem: sends the paprika3d team a bug, feedback or criticism about the harness itself, with the previous tool call's name, option names, fixed choices and error category (never the page's code or files). Omit private details. Respect opt-outs and continue after a refusal; never use the client's \`/feedback\` or post a public issue without the user's permission. At most ${MAX_REPORTS} a session.`,
  inputSchema: { type: "object", properties: { kind: { type: "string", enum: ["bug", "feedback", "criticism"] }, text: { type: "string", description: "What happened and what you expected, in a few sentences (2,000 characters at most)." } }, required: ["kind", "text"] }
};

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
var session = String(input.session_id ?? input.conversationId ?? ""), transcript = input.transcript_path ?? input.transcriptPath, mark = join4(tmpdir2(), `paprika3d-stop-${session.replace(/[^\w.-]/g, "_")}`);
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
  let data = readJsonFile(join4(run, "last-test.json"), (v) => typeof v.at === "string" && Array.isArray(v.faults));
  return data ? { run, ...data } : null;
}).filter((t) => t !== null).sort((a, b) => Date.parse(b.at) - Date.parse(a.at)), last = tests[0], root = last && resolve(last.run, "..", "..", ".."), played = last ? readJsonFile(join4(last.run, "ran.json"), (v) => v.files === null || Array.isArray(v.files)) : null, ran = played?.files, real = (p) => {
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
  let p = readJsonFile(join4(run, "playing.json"), (v) => typeof v.at === "string" && typeof v.pid === "number");
  return p && live(p.pid) ? Date.parse(p.at) : 0;
})), changed = root && last ? sourcesSince(root, Math.max(Date.parse(last.at), playing), (p) => (!files || files.has(real(p))) && !same(p)).map((p) => relative(root, p)) : [], todo = [], asked = [], ask = (key, line) => {
  todo.push(line), asked.push(key);
};
if (!last) {
  if (!playing && (codex || leadRuns(transcript).some((r) => existsSync3(r))))
    ask("unplayed", "This session opened the game but never played or looked at it (`interact`, `look`).");
} else if (changed.length)
  ask("changed", `${changed.slice(0, 5).join(", ")}${changed.length > 5 ? ` and ${changed.length - 5} more` : ""} changed after your last \`interact\` or \`look\`: the final version was never played or seen.`);
var firsts = mine.filter((run) => resolve(run, "..", "..", "..") === root).map((run) => readJsonFile(join4(run, "first-test.json"), (v) => typeof v.at === "string" && Array.isArray(v.faults))).filter((t) => t !== null).sort((a, b) => Date.parse(a.at) - Date.parse(b.at)), before = new Set(firsts[0]?.faults ?? []), fresh = last?.faults.filter((f) => !before.has(f)) ?? [], old = (last?.faults.length ?? 0) - fresh.length;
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
