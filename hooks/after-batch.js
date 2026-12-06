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
  let to = isNodeMode || !mod || !mod.__esModule ? __defProp(target, "default", { value: mod, enumerable: !0 }) : target;
  for (let key of __getOwnPropNames(mod))
    if (!__hasOwnProp.call(to, key))
      __defProp(to, key, {
        get: __accessProp.bind(mod, key),
        enumerable: !0
      });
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
var __esm = (fn, res) => () => (fn && (res = fn(fn = 0)), res);
var __require = /* @__PURE__ */ createRequire(import.meta.url);

import { readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { extname, join, sep } from "node:path";
import { createHash } from "node:crypto";
function fingerprints(cwd, { assets = !1 } = {}) {
  let h = createHash("sha256"), ha = createHash("sha256");
  return sourceFiles(cwd, (path, binary) => {
    if (!binary) {
      h.update(`${path}\x00`), h.update(readFileSync(join(cwd, path))), h.update("\x00");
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
var SKIP_DIRS, SKIP_TOP, isStoreCopy = (name, entries) => name === "game-state.js" || name === "physics-worker.js" && entries.some((e) => e.name === "game-state.js"), BINARY, fingerprint = (cwd) => fingerprints(cwd).sources, gone = (fn, skip = !0) => {
  try {
    return fn();
  } catch (e) {
    if (!skip || e.code !== "ENOENT")
      throw e;
  }
};
var init_fingerprint = __esm(() => {
  SKIP_DIRS = /* @__PURE__ */ new Set(["node_modules", "dist", "build", "paprika3d", "paprika-loop"]), SKIP_TOP = /* @__PURE__ */ new Set(["paprika3d", "paprika-loop", "geo.js", "fx.js", "fx.d.ts", "navmesh.js", "three-runtime.js", "game-contract.json", "game-tests.json", "game-runtime.json", "public/game-runtime.json"]), BINARY = /* @__PURE__ */ new Set([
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
  ]);
});

import { closeSync, existsSync, mkdirSync, openSync, readFileSync as readFileSync2, renameSync, rmSync, statSync as statSync2, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join as join2 } from "node:path";
function harnessHome() {
  return process.env.PAPRIKA3D_HOME || join2(homedir(), ".paprika3d");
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
  if (!existsSync(ignore))
    mkdirSync(dir, { recursive: !0 }), writeFileSync(ignore, `*
`);
  return dir;
}
function updateState(cwd, change) {
  let path = file(cwd);
  harnessDir(cwd);
  let lock = `${path}.lock`, deadline = Date.now() + LOCK_WAIT_MS;
  for (;; )
    try {
      closeSync(openSync(lock, "wx"));
      break;
    } catch (e) {
      if (e.code !== "EEXIST")
        throw e;
      try {
        if (Date.now() - statSync2(lock).mtimeMs > LOCK_STALE_MS)
          rmSync(lock, { force: !0 });
      } catch {}
      if (Date.now() > deadline)
        throw Error(`state.json is locked: ${lock}`);
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 5);
    }
  try {
    let s = readState(cwd);
    return change(s), writeFileSync(`${path}.tmp`, JSON.stringify(s, null, 2)), renameSync(`${path}.tmp`, path), s;
  } finally {
    rmSync(lock, { force: !0 });
  }
}
function noteRun(cwd, fingerprint2, run) {
  return updateState(cwd, (s) => {
    if (s.lastFingerprint !== fingerprint2)
      s.iterations++;
    if (s.lastFingerprint = fingerprint2, run.failing)
      setLastCheck(s, fingerprint2, run.failing);
    s.runs = [...s.runs, run].slice(-MAX_RUNS);
  });
}
function setLastCheck(s, fingerprint2, failing) {
  let before = s.lastCheck?.failing ?? [];
  s.lastCheck = { fingerprint: fingerprint2, failing, changed: before.length !== failing.length || !failing.every((id) => before.includes(id)) };
}
function issueContract(cwd, contractHash, issued) {
  return updateState(cwd, (s) => {
    Object.assign(s, { contractHash, issued, lastFingerprint: null, lastCheck: null, iterations: 0 });
  });
}
function recordRun(r) {
  let end = /* @__PURE__ */ new Date, { cwd: _, ...detail } = r;
  writeFileSync(join2(statSync2(r.picture, { throwIfNoEntry: !1 })?.isDirectory() ? r.picture : dirname(r.picture), "run.json"), JSON.stringify({ ...detail, start: new Date(end.getTime() - r.durationMs).toISOString(), end: end.toISOString() }, null, 2));
}
var MAX_RUNS = 200, LOCK_WAIT_MS = 1e4, LOCK_STALE_MS = 30000, empty = () => ({ contractHash: null, issued: null, lastFingerprint: null, lastCheck: null, iterations: 0, url: null, command: null, server: null, runs: [] }), file = (cwd) => join2(cwd, "paprika3d", "state.json");
var init_state = () => {};

init_fingerprint();
init_state();
import { existsSync as existsSync3, readFileSync as readFileSync4, realpathSync as realpathSync2, rmSync as rmSync2, writeFileSync as writeFileSync2 } from "node:fs";
import { createHash as createHash2 } from "node:crypto";
import { tmpdir as tmpdir2 } from "node:os";
import { dirname as dirname3, extname as extname2, isAbsolute as isAbsolute2, join as join4, relative, resolve, sep as sep2 } from "node:path";
import { spawnSync } from "node:child_process";
import { json } from "node:stream/consumers";

init_state();
async function askServer(dir, body, s = readState(dir).server) {
  if (!s)
    return null;
  let res;
  try {
    res = await fetch(`http://127.0.0.1:${s.port}/check`, { method: "POST", body: JSON.stringify({ token: s.token, ...body }) });
  } catch {
    return null;
  }
  if (res.status === 500)
    throw Error((await res.json()).error);
  return res.ok ? await res.json() : null;
}

import { appendFileSync, closeSync as closeSync2, existsSync as existsSync2, openSync as openSync2, readdirSync as readdirSync2, readFileSync as readFileSync3, readSync, statSync as statSync3 } from "node:fs";
import { basename, dirname as dirname2, isAbsolute, join as join3 } from "node:path";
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
var codexRunFile = (session) => join3(tmpdir(), `paprika3d-codex-runs-${session.replace(/[^\w.-]/g, "_")}.txt`), isRun = (path) => isAbsolute(path) && basename(dirname2(path)) === "runs" && basename(dirname2(dirname2(path))) === "paprika3d";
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
  return runsIn([transcript, ...existsSync2(sub) ? readdirSync2(sub).filter((f) => f.endsWith(".jsonl")).map((f) => join3(sub, f)) : []], batch);
}
var leadRuns = (transcript) => typeof transcript === "string" && existsSync2(transcript) ? runsIn([transcript]) : [];
function runsIn(files, batch = []) {
  let ids = /* @__PURE__ */ new Set, runs = /* @__PURE__ */ new Set, named = (json) => {
    for (let m of json.matchAll(/(?:Run folder|Picture): (\/[^"\\]*?\/paprika3d\/runs\/[^"\\/]+)/g))
      runs.add(m[1]);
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
var SOURCE = /\.(html?|m?js|jsx|tsx?|css|glsl|vert|frag|wgsl)$/, SKIP = /* @__PURE__ */ new Set(["node_modules", "dist", "build", "paprika3d", "paprika-loop", "Library"]), COPIES = /* @__PURE__ */ new Set(["three-runtime.js", "geo.js", "fx.js", "game-state.js", "physics-worker.js"]);
function sourcesSince(root, since, keep = () => !0, max = 21) {
  let found = [], seen = 0;
  return function walk(d, depth) {
    if (depth > 6)
      return;
    for (let e of (() => {
      try {
        return readdirSync2(d, { withFileTypes: !0 });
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
    let f = String(transcript), head = Buffer.alloc(65536), fd = openSync2(f, "r"), n = readSync(fd, head, 0, head.length, 0);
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
var CONTRACT = process.argv.includes("--contract"), FILE = CONTRACT ? "game-contract.json" : "game-tests.json";
function project(from) {
  for (let d = resolve(from);; d = dirname3(d)) {
    if (existsSync3(join4(d, FILE)) || !CONTRACT && existsSync3(join4(d, "paprika3d", "state.json")))
      return d;
    if (dirname3(d) === d)
      return null;
  }
}
var dir = edits.map((e) => project(dirname3(resolve(inputCwd, e.file)))).find(Boolean) ?? project(inputCwd);
function deliver(text) {
  if (agy)
    console.log(JSON.stringify(input.hookEventName === "PostInvocation" || input.hookEventName === "PreInvocation" ? { injectSteps: [{ systemMessage: { systemMessage: text } }] } : {})), process.exit(0);
  let parent = !codex && process.env.CLAUDE_PID ? spawnSync("ps", ["-o", "args=", "-p", process.env.CLAUDE_PID], { encoding: "utf8" }).stdout : "", inline = /(^|\s)(-p|--print)(\s|$)/.test(parent) && !/--input-format[ =]stream-json/.test(parent);
  if (codex || inline)
    console.log(JSON.stringify({ hookSpecificOutput: { hookEventName: input.hook_event_name ?? "PostToolBatch", additionalContext: text } })), process.exit(0);
  console.error(text), process.exit(2);
}
var READS = /^\s*(?:sudo\s+)?(?:git|cat|head|tail|less|more|grep|egrep|rg|wc|ls|diff|stat|file|bat|open|code|du|md5sum|shasum|(?:sed|g?awk)(?!.*\s(?:-[a-zA-Z]*i|--in-place)\b))\b/, esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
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
function namesOf(file2, from, commands) {
  let dirs = [from, ...commands.flatMap((c) => {
    let m = /^\s*cd\s+(['"]?)([^'"\s]+)\1\s*$/.exec(c);
    return m ? [resolve(from, m[2])] : [];
  })];
  return [file2, ...dirs.map((d) => relative(d, file2)).filter((r) => r && !r.startsWith("..") && !isAbsolute2(r))];
}
function writes(commands, file2, cwd) {
  let list = segments(commands), names = namesOf(file2, cwd, list), named = (name) => new RegExp(`(?:^|[\\s'"=(<>])(?:\\./)?${esc(name)}(?:$|[\\s'")<>;|&,])`);
  return list.some((c) => {
    let hit = names.find((n) => named(n).test(c));
    if (hit)
      return !READS.test(c) || new RegExp(`>\\s*['"]?(?:\\./)?${esc(hit)}`).test(c);
    let script = READS.test(c) ? void 0 : SCRIPT.exec(c)?.[2], source = script && readOr(resolve(cwd, script));
    return !!source && namesOf(file2, dirname3(resolve(cwd, script)), []).concat(relative(cwd, file2)).some((n) => new RegExp(`(?:^|[^\\w.-])(?:\\./)?${esc(n)}(?:$|[^\\w.-])`).test(source));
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
`), since = !pages.length && shell.length && !cwd.split(sep2).includes("node_modules") ? sessionBegan(transcript) : 0;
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
    return mine.some((o) => p === o || p.startsWith(o + sep2));
  }))
    quiet();
  let rel = relative(cwd, pages[0]);
  deliver(REMIND(rel && !rel.startsWith("..") && !isAbsolute2(rel) ? rel : pages[0]));
}
if (!dir)
  remind();
var state = readState(dir), saved = existsSync3(join4(dir, FILE)), legacy = state.url || state.command || state.server ? { main: { url: state.url, command: state.command, server: state.server } } : {}, games = Object.entries({ ...legacy, ...state.games }).map(([name, g]) => ({ name, ...g })).sort((a, b) => (b.at ?? "").localeCompare(a.at ?? "")), own = (g) => {
  let mine = ownRuns();
  return !mine || (g.run ? mine.some((r) => real(r) === real(g.run)) : opened().includes(real(dir)));
}, ours = games.filter(own);
if (!saved && !ours.some((g) => g.server))
  remind();
var ready = ours.filter((g) => g.url || g.command);
if (!ready.length)
  quiet();
var print = fingerprint(dir);
if (state.lastCheck?.fingerprint === print)
  quiet();
var edit = edits.at(-1) ?? { ref: shell.at(-1).tool_use_id ?? "", file: "" }, ref = { ref: edit.ref, file: edit.file ? resolve(inputCwd, edit.file) : "", time: (/* @__PURE__ */ new Date()).toISOString(), session }, out = "", err = "", status = 0;
try {
  for (let g of ready) {
    let r = g.server && await askServer(dir, { game: g.name, edit: ref, ...!CONTRACT && { tests: saved, faults: !0 } }, g.server);
    if (r) {
      out = JSON.stringify(r);
      break;
    }
  }
} catch (e) {
  err = `paprika3d check: ${e.message}`, status = 1;
}
if (!out && !err) {
  if (!saved)
    remind();
  let g = ready[0];
  if (g.url && !g.command && /^https?:\/\//.test(g.url) && !await fetch(g.url, { signal: AbortSignal.timeout(3000) }).then(() => !0, () => !1))
    quiet();
  let cli = join4(import.meta.dirname, "../src", `cli${extname2(import.meta.filename)}`), p = spawnSync(process.execPath, [
    cli,
    "check",
    "--cwd",
    dir,
    "--json",
    ...g.url ? ["--url", g.url] : [],
    ...g.command ? ["--command", g.command] : [],
    "--edit-ref",
    ref.ref,
    ...ref.file ? ["--edit-file", ref.file] : [],
    "--edit-time",
    ref.time,
    "--session",
    session
  ], { encoding: "utf8", maxBuffer: 67108864, timeout: 170000, killSignal: "SIGKILL" });
  if ({ stdout: out = "", stderr: err = "", status } = p, p.signal === "SIGKILL")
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
