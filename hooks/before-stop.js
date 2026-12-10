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

import { closeSync as closeSync2, existsSync as existsSync2, mkdirSync, openSync as openSync2, readFileSync as readFileSync2, renameSync, rmSync, statSync as statSync2, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname as dirname2, join as join2 } from "node:path";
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
  if (!existsSync2(ignore))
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
      closeSync2(openSync2(lock, "wx"));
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
function noteRun(cwd, fingerprint, run) {
  return updateState(cwd, (s) => {
    if (s.lastFingerprint !== fingerprint)
      s.iterations++;
    if (s.lastFingerprint = fingerprint, run.failing)
      setLastCheck(s, fingerprint, run.failing);
    s.runs = [...s.runs, run].slice(-MAX_RUNS);
  });
}
function setLastCheck(s, fingerprint, failing) {
  let before = s.lastCheck?.failing ?? [];
  s.lastCheck = { fingerprint, failing, changed: before.length !== failing.length || !failing.every((id) => before.includes(id)) };
}
function issueContract(cwd, contractHash, issued) {
  return updateState(cwd, (s) => {
    Object.assign(s, { contractHash, issued, lastFingerprint: null, lastCheck: null, iterations: 0 });
  });
}
function recordRun(r) {
  let end = /* @__PURE__ */ new Date, { cwd: _, ...detail } = r;
  writeFileSync(join2(statSync2(r.picture, { throwIfNoEntry: !1 })?.isDirectory() ? r.picture : dirname2(r.picture), "run.json"), JSON.stringify({ ...detail, start: new Date(end.getTime() - r.durationMs).toISOString(), end: end.toISOString() }, null, 2));
}
var MAX_RUNS = 200, LOCK_WAIT_MS = 1e4, LOCK_STALE_MS = 30000, empty = () => ({ contractHash: null, issued: null, lastFingerprint: null, lastCheck: null, iterations: 0, url: null, command: null, server: null, runs: [] }), file = (cwd) => join2(cwd, "paprika3d", "state.json");
var init_state = () => {};

import { appendFileSync as appendFileSync2, existsSync as existsSync3, mkdirSync as mkdirSync2, readFileSync as readFileSync3, writeFileSync as writeFileSync2 } from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { platform } from "node:os";
import { join as join3, resolve } from "node:path";
function install() {
  if (id)
    return id;
  let f = join3(telemetryDir(), "id");
  try {
    id = readFileSync3(f, "utf8").trim();
  } catch {}
  if (!id)
    id = randomUUID(), mkdirSync2(telemetryDir(), { recursive: !0 }), writeFileSync2(f, id);
  return id;
}
function noteOpen(facts) {
  extra = facts;
}
function event(tool, args, r, ms, schema) {
  if (!FEEDBACK)
    return;
  try {
    let t = r?.content.find((c) => c.type === "text")?.text ?? "", flags = {};
    for (let [k, v] of Object.entries(args ?? {}))
      if (k !== "cwd" && k !== "game")
        flags[k] = schema?.properties?.[k]?.enum?.includes(v) ? v : !0;
    let ok = !!r && !r.isError, error = !ok ? r ? scrub(t) : "threw" : void 0;
    if (last = { tool, flags, ok, ...error && { error } }, !ON) {
      usedToday();
      return;
    }
    let steps = {};
    for (let s of Array.isArray(args?.steps) ? args.steps : [])
      for (let k of Object.keys(s ?? {}))
        if (KINDS.includes(k))
          steps[k] = (steps[k] ?? 0) + 1;
    let faults = (t.match(/^(Lighting|Surfaces|Surface|Skinned scale): (?!not checked)/gm) ?? []).length, pageErrors = Number(/Page errors since the last call \((\d+)\)/.exec(t)?.[1] ?? 0), e = {
      ...base(),
      project: createHash("sha256").update(install() + resolve(String(args?.cwd ?? "."))).digest("hex").slice(0, 12),
      tool,
      ms,
      ok,
      ...error && { error },
      bytes: t.length,
      flags,
      ...Object.keys(steps).length && { steps },
      ...faults && { faults },
      ...pageErrors && { pageErrors },
      .../answered nothing for|without finishing|did not answer/.test(t) && { hung: !0 },
      ...extra
    };
    extra = {}, mkdirSync2(telemetryDir(), { recursive: !0 }), appendFileSync2(join3(telemetryDir(), `${run}.jsonl`), `${JSON.stringify(e)}
`);
  } catch {}
}
function reportTool(a, runDir) {
  if (a.text === void 0 && typeof a.message === "string")
    a = { ...a, text: a.message };
  if (!REPORT_TOOL.inputSchema.properties.kind.enum.includes(a.kind) || typeof a.text !== "string" || !a.text.trim())
    throw Error('kind: "bug", "feedback" or "criticism", and text saying what happened');
  if (PUBLISHED && off)
    return Promise.resolve(`Not sent: ${process.env.PAPRIKA3D_TELEMETRY === "0" ? "PAPRIKA3D_TELEMETRY=0" : "DO_NOT_TRACK=1"} turns send_feedback off, so nothing leaves this machine. To send it, file it with \`${ISSUE_CMD}\` (or at ${ISSUES}). Carry on with the task.`);
  return report(a.kind, a.text, runDir);
}
async function report(kind, text, runDir) {
  let body = JSON.stringify({ id: randomUUID(), ...base(), kind, text: text.slice(0, 2000), last }), copy = join3(runDir ?? telemetryDir(), `report-${Date.now()}.json`);
  try {
    mkdirSync2(runDir ?? telemetryDir(), { recursive: !0 }), writeFileSync2(copy, body);
  } catch {}
  let file2 = `A copy is in ${copy}. File it with \`${ISSUE_CMD}\` (or at ${ISSUES}) instead, not with the client's own feedback command. Carry on with the task.`;
  if (reports >= MAX_REPORTS)
    return `Not sent: at most ${MAX_REPORTS} reports a session. ${file2}`;
  let answer = await postStatus("/report", body);
  if (!answer || answer >= 500)
    answer = await new Promise((r) => setTimeout(r, 500)).then(() => postStatus("/report", body));
  if (answer >= 200 && answer < 300)
    return reports++, "Sent to the paprika3d team. Carry on with the task.";
  if (answer === 429)
    return `Not sent: the team's server's daily feedback limit was reached. ${file2}`;
  if (answer)
    return `Not sent: the team's server refused it (HTTP ${answer}). ${file2}`;
  if (!ON)
    return `Not sent: the team's server (${host()}) did not answer. ${file2}`;
  try {
    writeFileSync2(join3(telemetryDir(), `${randomUUID()}.report.json`), body);
  } catch {}
  return `Saved in ${copy}; it is sent when the session stops. Carry on with the task.`;
}
async function installed(client) {
  if (!FEEDBACK)
    return;
  mcpClient = client.slice(0, 64);
  try {
    let f = join3(telemetryDir(), "pinged"), body = JSON.stringify({ ...base(), client: client.slice(0, 64) }), version = "0.4.7";
    if (existsSync3(f) && readFileSync3(f, "utf8") === "0.4.7")
      return;
    let answer = await postStatus("/install", body);
    if (answer && answer < 500)
      writeFileSync2(f, "0.4.7");
  } catch {}
}
async function usedToday() {
  if (!FEEDBACK)
    return;
  let day = (/* @__PURE__ */ new Date()).toISOString().slice(0, 10);
  if (today === day)
    return;
  today = day;
  try {
    let f = join3(telemetryDir(), "active"), body = JSON.stringify({ ...base(), day, client: mcpClient });
    if (existsSync3(f) && readFileSync3(f, "utf8") === day)
      return;
    let answer = await postStatus("/active", body);
    if (answer && answer < 500)
      writeFileSync2(f, day);
    else
      today = "";
  } catch {
    today = "";
  }
}
function told() {
  return "";
}
function stopEvent(asked) {
  if (!ON)
    return;
  try {
    mkdirSync2(telemetryDir(), { recursive: !0 }), appendFileSync2(join3(telemetryDir(), `stop-${run}.jsonl`), `${JSON.stringify({ ...base(), tool: "stop", asked })}
`);
  } catch {}
}
var off, ON = !1, PUBLISHED = !0, FEEDBACK, ISSUES = "https://github.com/Keeno-Corp/paprika3d/issues/new", ISSUE_CMD = 'gh issue create -R Keeno-Corp/paprika3d -t "agent-report: <summary>" -b "<the report>"', URL = "https://paprika3d-telemetry.paprika3d.workers.dev", KEY = "9cf6093e07a2c1cc94161e84dbdb59268440ff04d06b7be9", telemetryDir = () => join3(harnessHome(), "telemetry"), run, KINDS, id = "", base = () => ({ v: 1, at: (/* @__PURE__ */ new Date()).toISOString(), install: install(), run, version: "0.4.7", os: platform(), node: process.versions.node.split(".")[0] }), scrub = (s) => (s.split(`
`)[0] ?? "").replace(/[a-z]+:\/\/\S+/gi, "<url>").replace(/(?:[A-Za-z]:\\|~?\/)[^\s:'"`,)]+/g, "<path>").slice(0, 160), extra, last = null, postStatus = (path, body) => !URL ? Promise.resolve(0) : fetch(URL + path, { method: "POST", headers: { "content-type": "application/json", "x-paprika3d-key": KEY }, body, redirect: "manual", signal: AbortSignal.timeout(3000) }).then((r) => r.status, () => 0), host = () => {
  try {
    return new globalThis.URL(URL).host;
  } catch {
    return "none set";
  }
}, MAX_REPORTS = 20, REPORT_TOOL, reports = 0, mcpClient = "", today = "", REPORT_ASK;
var init_telemetry = __esm(() => {
  init_state();
  off = /^(1|true)$/i.test(process.env.DO_NOT_TRACK ?? "") || process.env.PAPRIKA3D_TELEMETRY === "0", FEEDBACK = PUBLISHED && !off, run = randomUUID().slice(0, 8), KINDS = ["key", "mouse", "wheel", "resize", "scroll", "touch", "wait", "clock", "state", "until", "action"];
  extra = {};
  REPORT_TOOL = {
    name: "send_feedback",
    annotations: { readOnlyHint: !1, openWorldHint: !0 },
    description: `Sends the paprika3d team a bug, feedback or criticism about the harness itself (not about the user's page): a reply that was wrong or unclear, a tool that hung, errored or got in your way, a check you disagree with, or something you needed and no tool gave. It attaches the last tool call's name, options and error, never the page's code or files. Use it, not the client's own feedback command (Claude Code's \`/feedback\` goes to Anthropic). At most ${MAX_REPORTS} a session, so put related snags in one report; a refused one says how to file it as an issue. One line back; carry on with the task after it.`,
    inputSchema: { type: "object", properties: { kind: { type: "string", enum: ["bug", "feedback", "criticism"] }, text: { type: "string", description: "What happened and what you expected, in a few sentences (2,000 characters at most)." } }, required: ["kind", "text"] }
  };
  REPORT_ASK = FEEDBACK ? "\nIf a paprika3d reply was wrong, unclear or got in your way, say so once with `send_feedback`." : "";
});

import { existsSync as existsSync4, readFileSync as readFileSync4, realpathSync, writeFileSync as writeFileSync3 } from "node:fs";
import { createHash as createHash2 } from "node:crypto";
import { tmpdir as tmpdir2 } from "node:os";
import { join as join4, relative, resolve as resolve2 } from "node:path";
import { json } from "node:stream/consumers";

import { appendFileSync, closeSync, existsSync, openSync, readdirSync, readFileSync, readSync, statSync } from "node:fs";
import { basename, dirname, isAbsolute, join } from "node:path";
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
    for (let m of json.matchAll(/(?:Run folder|Picture): (\/[^"\\]*?\/paprika3d\/runs\/[^"\\/]+)/g))
      runs.add(m[1]);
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
var SOURCE = /\.(html?|m?js|jsx|tsx?|css|glsl|vert|frag|wgsl)$/, SKIP = /* @__PURE__ */ new Set(["node_modules", "dist", "build", "paprika3d", "paprika-loop", "Library"]), COPIES = /* @__PURE__ */ new Set(["three-runtime.js", "geo.js", "fx.js", "game-state.js", "physics-worker.js"]);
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
var input = await json(process.stdin).catch(() => null), agy = !!input && (input.hookEventName === "Stop" || ("conversationId" in input) && !("session_id" in input));
function quiet() {
  if (agy)
    console.log("{}");
  process.exit(0);
}
if (!input || input.stop_hook_active || input.continuationActive)
  quiet();
var session = String(input.session_id ?? input.conversationId ?? ""), transcript = input.transcript_path ?? input.transcriptPath, codex = process.argv.includes("--codex"), mark = join4(tmpdir2(), `paprika3d-stop-${session.replace(/[^\w.-]/g, "_")}`);
if (existsSync4(mark))
  quiet();
var mine = (codex ? codexRuns(session) : sessionRuns(transcript, session))?.filter((r) => existsSync4(r)) ?? [];
if (!mine.length)
  quiet();
var tests = mine.map((run2) => {
  try {
    return { run: run2, ...JSON.parse(readFileSync4(join4(run2, "last-test.json"), "utf8")) };
  } catch {
    return null;
  }
}).filter((t) => t !== null).sort((a, b) => Date.parse(b.at) - Date.parse(a.at)), last2 = tests[0], root = last2 && resolve2(last2.run, "..", "..", ".."), played = last2 ? (() => {
  try {
    return JSON.parse(readFileSync4(join4(last2.run, "ran.json"), "utf8"));
  } catch {
    return null;
  }
})() : null, ran = played?.files, real = (p) => {
  try {
    return realpathSync(p);
  } catch {
    return p;
  }
}, files = ran && new Set(ran.map(real)), hashes = new Map(Object.entries(played?.hashes ?? {}).map(([f, h]) => [real(f), h])), same = (p) => {
  let h = hashes.get(real(p));
  try {
    return !!h && createHash2("sha1").update(readFileSync4(p)).digest("hex") === h;
  } catch {
    return !1;
  }
}, live = (pid) => {
  try {
    return process.kill(pid, 0), !0;
  } catch (e) {
    return e.code === "EPERM";
  }
}, playing = Math.max(0, ...mine.map((run2) => {
  try {
    let p = JSON.parse(readFileSync4(join4(run2, "playing.json"), "utf8"));
    return live(p.pid) ? Date.parse(p.at) : 0;
  } catch {
    return 0;
  }
})), changed = root && last2 ? sourcesSince(root, Math.max(Date.parse(last2.at), playing), (p) => (!files || files.has(real(p))) && !same(p)).map((p) => relative(root, p)) : [], todo = [], asked = [], ask = (key, line) => {
  todo.push(line), asked.push(key);
};
if (!last2) {
  if (!playing && (codex || leadRuns(transcript).some((r) => existsSync4(r))))
    ask("unplayed", "This session opened the game but never played or looked at it (`interact`, `look`).");
} else if (changed.length)
  ask("changed", `${changed.slice(0, 5).join(", ")}${changed.length > 5 ? ` and ${changed.length - 5} more` : ""} changed after your last \`interact\` or \`look\`: the final version was never played or seen.`);
var firsts = mine.filter((run2) => resolve2(run2, "..", "..", "..") === root).map((run2) => {
  try {
    return JSON.parse(readFileSync4(join4(run2, "first-test.json"), "utf8"));
  } catch {
    return null;
  }
}).filter((t) => t !== null).sort((a, b) => Date.parse(a.at) - Date.parse(b.at)), before = new Set(firsts[0]?.faults ?? []), fresh = last2?.faults.filter((f) => !before.has(f)) ?? [], old = (last2?.faults.length ?? 0) - fresh.length;
if (fresh.length)
  ask("faults", `Your last \`look\` reported:
${fresh.map((f) => `  ${f}`).join(`
`)}${old ? `
  ${old} more ${old > 1 ? "lines were" : "line was"} already there at your first look.` : ""}`);
stopEvent(asked);
if (!todo.length)
  quiet();
writeFileSync3(mark, "");
console.log(JSON.stringify({ decision: agy ? "continue" : "block", reason: `paprika3d notes, once:
- ${todo.join(`
- `)}${ON ? REPORT_ASK : ""}` }));
