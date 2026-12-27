#!/usr/bin/env node
// @bun
var __defProp = Object.defineProperty;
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

import { createHash as createHash3 } from "node:crypto";
import { existsSync as existsSync2, mkdirSync as mkdirSync2, readdirSync, readFileSync as readFileSync2, realpathSync as realpathSync2, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { homedir, hostname, userInfo } from "node:os";
import { join as join2, resolve, sep } from "node:path";
import { harnessHome as harnessHome2 } from "./state.js";
function pidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0)
    return !1;
  try {
    return process.kill(pid, 0), !0;
  } catch (e) {
    return e.code === "EPERM";
  }
}
function normPath(p) {
  let abs = resolve(p);
  try {
    return realpathSync2(abs);
  } catch {
    return abs;
  }
}
function pathsMatch(a, b) {
  let na = normPath(a), nb = normPath(b);
  return na === nb || na.startsWith(nb + sep) || nb.startsWith(na + sep);
}
function computeFade(state, ageMs) {
  if (ageMs < 0)
    return { fade: 0, sparkle: !1 };
  if (state === "running")
    return ageMs < RUNNING_MAX_MS ? { fade: 0, sparkle: !1 } : { fade: -1, sparkle: !1 };
  if (ageMs >= DONE_MAX_MS)
    return { fade: -1, sparkle: !1 };
  let ageSec = Math.floor(ageMs / 1000);
  return { fade: ageSec < 3 ? 0 : Math.min(100, (ageSec - 2) * 22), sparkle: ageMs < 1000 };
}
function readLegacyClaudePulse(sessionId, claudePulseDir, now) {
  if (!sessionId)
    return null;
  let safe = sessionId.replace(/[^\w.-]/g, "_"), file = join2(claudePulseDir, safe);
  if (!existsSync2(file))
    return null;
  try {
    let st = statSync(file), state = readFileSync2(file, "utf8").trim() === "PreToolUse" ? "running" : "done", ageMs = Math.max(0, now - st.mtimeMs), { fade, sparkle } = computeFade(state, ageMs);
    if (fade < 0)
      return null;
    return {
      record: { pid: 0, state, tool: "paprika3d", startedAt: st.mtimeMs, updatedAt: st.mtimeMs },
      ageMs,
      fade,
      sparkle
    };
  } catch {
    return null;
  }
}
function readActivePulse(opts = {}) {
  let now = opts.now ?? Date.now(), dir = pulseDir(opts.home), alive = opts.checkAlive ?? pidAlive, candidates = [];
  if (existsSync2(dir)) {
    let entries = [];
    try {
      entries = readdirSync(dir);
    } catch {}
    for (let f of entries) {
      if (!f.startsWith("server-") || !f.endsWith(".json"))
        continue;
      try {
        let parsed = JSON.parse(readFileSync2(join2(dir, f), "utf8"));
        if (!parsed || typeof parsed.pid !== "number" || typeof parsed.updatedAt !== "number" || typeof parsed.state !== "string")
          continue;
        if (parsed.state !== "running" && parsed.state !== "done" && parsed.state !== "error")
          continue;
        if (parsed.state === "running" && !alive(parsed.pid))
          continue;
        if (opts.cwd && parsed.cwd && !pathsMatch(opts.cwd, parsed.cwd))
          continue;
        let ageMs = Math.max(0, now - parsed.updatedAt), { fade, sparkle } = computeFade(parsed.state, ageMs);
        if (fade < 0)
          continue;
        candidates.push({
          record: {
            pid: parsed.pid,
            state: parsed.state,
            tool: typeof parsed.tool === "string" ? parsed.tool : "paprika3d",
            detail: typeof parsed.detail === "string" ? parsed.detail : void 0,
            cwd: typeof parsed.cwd === "string" ? parsed.cwd : void 0,
            client: typeof parsed.client === "string" ? parsed.client : void 0,
            startedAt: typeof parsed.startedAt === "number" ? parsed.startedAt : parsed.updatedAt,
            updatedAt: parsed.updatedAt
          },
          ageMs,
          fade,
          sparkle
        });
      } catch {}
    }
  }
  if (opts.sessionId) {
    let legacy = readLegacyClaudePulse(opts.sessionId, opts.claudePulseDir ?? join2(homedir(), ".claude", "paprika3d-pulse"), now);
    if (legacy)
      candidates.push(legacy);
  }
  if (!candidates.length)
    return null;
  return candidates.sort((a, b) => {
    let ar = a.record.state === "running" ? 1 : 0, br = b.record.state === "running" ? 1 : 0;
    if (ar !== br)
      return br - ar;
    return b.record.updatedAt - a.record.updatedAt;
  }), candidates[0];
}
function nextFrame(key, home = harnessHome2()) {
  try {
    let dir = pulseDir(home);
    mkdirSync2(dir, { recursive: !0, mode: 448 });
    let hash = createHash3("sha1").update(key || "default").digest("hex").slice(0, 12), file = join2(dir, `frame-${hash}.n`), next = ((existsSync2(file) ? Number(readFileSync2(file, "utf8").trim()) || 0 : 0) + 1) % 1e4;
    return writeFileSync(file, `${next}
`, { mode: 384 }), next;
  } catch {
    return Math.floor(Date.now() / 1000) % 12;
  }
}
function fadeRgb(rgb, fade) {
  let f = Math.max(0, Math.min(100, fade));
  return [
    Math.round(rgb[0] + (GREY - rgb[0]) * f / 100),
    Math.round(rgb[1] + (GREY - rgb[1]) * f / 100),
    Math.round(rgb[2] + (GREY - rgb[2]) * f / 100)
  ];
}
function renderPulseAnsi(active, frame, plain = !1) {
  let glyph = active.sparkle ? "✦" : FRAMES[frame % FRAMES.length];
  if (plain)
    return `${glyph} p3d`;
  let ballRgb = fadeRgb(active.sparkle ? SPARKLE_RGB : RAINBOW[frame % RAINBOW.length], active.fade), letters = ["p", "3", "d"].map((c, i) => `${ansiRgb(fadeRgb(RAINBOW[(frame + 1 + i) % RAINBOW.length], active.fade))}${c}`).join("");
  return `${ansiRgb(ballRgb)}${glyph} ${letters}${RESET}`;
}
function renderPulseCodexNodes(active, frame) {
  let glyph = active.sparkle ? "✦" : FRAMES[frame % FRAMES.length], nodes = [
    { type: "text", props: { color: hexRgb(fadeRgb(active.sparkle ? SPARKLE_RGB : RAINBOW[frame % RAINBOW.length], active.fade)) }, children: [glyph] },
    " "
  ];
  for (let i = 0;i < 3; i++) {
    let ch = "p3d"[i], color = hexRgb(fadeRgb(RAINBOW[(frame + 1 + i) % RAINBOW.length], active.fade));
    nodes.push({ type: "text", props: { color }, children: [ch] });
  }
  return nodes;
}
function gitBranch(cwd) {
  if (!cwd)
    return "";
  try {
    let r = spawnSync("git", ["-C", cwd, "--no-optional-locks", "rev-parse", "--abbrev-ref", "HEAD"], { encoding: "utf8", timeout: 400 });
    if (r.status !== 0)
      return "";
    let out = r.stdout.trim();
    if (out !== "HEAD")
      return out;
    let s = spawnSync("git", ["-C", cwd, "--no-optional-locks", "rev-parse", "--short", "HEAD"], { encoding: "utf8", timeout: 400 });
    return s.status === 0 ? s.stdout.trim() : "";
  } catch {
    return "";
  }
}
function contextBar(usedPct) {
  let pct = Math.max(0, Math.min(100, Math.round(usedPct))), filled = Math.max(0, Math.min(10, Math.floor(pct * 10 / 100)));
  return `[${"█".repeat(filled)}${"░".repeat(10 - filled)}] ${pct}% ctx`;
}
function renderFullStatusline(input, opts = {}) {
  let cwd = input.workspace?.current_dir || input.cwd || "", sid = input.session_id || input.conversationId || "", active = readActivePulse({ cwd: cwd || void 0, sessionId: sid || void 0, home: opts.home, now: opts.now }), frame = opts.frame ?? (active ? nextFrame(sid || cwd || String(active.record.pid), opts.home) : 0), pulse = active ? renderPulseAnsi(active, frame, opts.plain) : "", user = process.env.USER || (() => {
    try {
      return userInfo().username;
    } catch {
      return "";
    }
  })(), host = hostname().split(".")[0] || "", branch = gitBranch(cwd), used = input.context_window?.used_percentage, model = input.model?.display_name || input.model?.id || "";
  if (opts.plain)
    return [
      pulse,
      [user && host ? `${user}@${host}` : "", cwd, branch ? `(${branch})` : ""].filter(Boolean).join(" "),
      typeof used === "number" && Number.isFinite(used) ? contextBar(used) : "",
      model
    ].filter(Boolean).join(" | ") || "paprika3d";
  let green = "\x1B[32m", yellow = "\x1B[33m", cyan = "\x1B[36m", prefix = pulse ? `${pulse} | ` : "", idPart = user && host ? `${green}${user}@${host} ` : "", dirPart = cwd ? `${yellow}${cwd}` : "", gitPart = branch ? `${cyan} (${branch})` : "", rest = [
    `${idPart}${dirPart}${gitPart}${RESET}`.trim(),
    typeof used === "number" && Number.isFinite(used) ? contextBar(used) : "",
    model
  ].filter(Boolean).join(" | ");
  return `${prefix}${rest || "paprika3d"}`;
}
function renderCodexFooterTree(state, opts = {}) {
  let thread = state.thread ?? {}, cwd = thread.workspace?.cwd ?? "", sid = thread.id ?? "", active = readActivePulse({ cwd: cwd || void 0, sessionId: sid || void 0, home: opts.home, now: opts.now }), frame = opts.frame ?? (active ? nextFrame(sid || cwd || String(active.record.pid), opts.home) : 0), children = [];
  if (active)
    children.push(...renderPulseCodexNodes(active, frame), " | ");
  let user = process.env.USER || (() => {
    try {
      return userInfo().username;
    } catch {
      return "";
    }
  })(), host = hostname().split(".")[0] || "";
  if (user && host)
    children.push({ type: "text", props: { color: "green" }, children: [`${user}@${host} `] });
  if (cwd) {
    children.push({ type: "text", props: { color: "yellow" }, children: [cwd] });
    let branch = gitBranch(cwd);
    if (branch)
      children.push({ type: "text", props: { color: "cyan" }, children: [` (${branch})`] });
  }
  let used = thread.usage?.context?.used_percentage;
  if (typeof used === "number" && Number.isFinite(used))
    children.push(` | ${contextBar(used)}`);
  let model = [thread.model?.display_name, thread.model?.reasoning_level].filter(Boolean).join(" ");
  if (model)
    children.push(children.length ? ` | ${model}` : model);
  if (!children.length)
    children.push("Codex");
  return { type: "text", props: { preserveWhitespace: !0 }, children };
}
function handleCodexStatuslineRpc(method, params = {}, opts = {}) {
  switch (method) {
    case "initialize":
      return {
        protocolVersion: params.protocolVersion ?? "2025-06-18",
        capabilities: { tools: {}, resources: {} },
        serverInfo: { name: "paprika3d-statusline", version: "0.9.1" }
      };
    case "ping":
      return {};
    case "tools/list":
      return { tools: [CODEX_TOOL] };
    case "tools/call":
      return { content: [{ type: "text", text: `The statusline resource is ${CODEX_URI}.` }] };
    case "resources/list":
      return { resources: [{ name: "footer", uri: CODEX_URI, mimeType: "application/json" }] };
    case "resources/templates/list":
      return { resourceTemplates: [] };
    case "resources/read": {
      if (params.uri !== CODEX_URI)
        throw { code: -32602, message: `Unknown resource URI: ${params.uri}` };
      let state = params._meta?.["com.openai/codex-statusline-state"] ?? {}, tree = renderCodexFooterTree(state, opts);
      return { contents: [{ uri: CODEX_URI, mimeType: "application/json", text: JSON.stringify(tree) }] };
    }
    default:
      throw { code: -32601, message: `Method not found: ${method}` };
  }
}
async function serveCodexStatusline() {
  let dec = /* @__PURE__ */ new TextDecoder, buf = "", send = (msg) => {
    process.stdout.write(JSON.stringify(msg) + `
`);
  };
  for await (let chunk of process.stdin) {
    buf += dec.decode(chunk, { stream: !0 });
    let nl;
    while ((nl = buf.indexOf(`
`)) >= 0) {
      let line = buf.slice(0, nl).trim();
      if (buf = buf.slice(nl + 1), !line)
        continue;
      let req;
      try {
        req = JSON.parse(line);
      } catch {
        send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } });
        continue;
      }
      if (!req || typeof req !== "object" || typeof req.method !== "string") {
        send({ jsonrpc: "2.0", id: req?.id ?? null, error: { code: -32600, message: "Invalid request" } });
        continue;
      }
      if (req.id === void 0 || req.id === null)
        continue;
      try {
        send({ jsonrpc: "2.0", id: req.id, result: handleCodexStatuslineRpc(req.method, req.params ?? {}) });
      } catch (e) {
        let code = typeof e?.code === "number" ? e.code : -32603;
        send({ jsonrpc: "2.0", id: req.id, error: { code, message: String(e?.message ?? e) } });
      }
    }
  }
}
async function readStdinText() {
  if (process.stdin.isTTY)
    return "";
  let chunks = [];
  for await (let chunk of process.stdin)
    chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
  return Buffer.concat(chunks).toString("utf8");
}
async function statuslineCommand(args) {
  if (args.includes("--codex-mcp")) {
    await serveCodexStatusline();
    return;
  }
  let flag = (name) => args.includes(name), value = (name) => {
    let i = args.indexOf(name);
    return i >= 0 ? args[i + 1] : void 0;
  }, raw = await readStdinText(), input = {};
  if (raw.trim())
    try {
      input = JSON.parse(raw);
    } catch {}
  let cwd = value("--cwd") ?? input.workspace?.current_dir ?? input.cwd, sessionId = value("--session") ?? input.session_id ?? input.conversationId, plain = flag("--plain");
  if (flag("--json")) {
    let active = readActivePulse({ cwd: cwd || void 0, sessionId: sessionId || void 0 }), frame = active ? nextFrame(sessionId || cwd || String(active.record.pid)) : 0, out = active ? {
      active: !0,
      state: active.record.state,
      tool: active.record.tool,
      detail: active.record.detail ?? null,
      cwd: active.record.cwd ?? null,
      client: active.record.client ?? null,
      ageMs: active.ageMs,
      fade: active.fade,
      sparkle: active.sparkle,
      text: renderPulseAnsi(active, frame, plain)
    } : { active: !1, state: "idle", tool: null, detail: null, cwd: null, client: null, ageMs: null, fade: -1, sparkle: !1, text: "" };
    process.stdout.write(JSON.stringify(out) + `
`);
    return;
  }
  if (flag("--segment")) {
    let active = readActivePulse({ cwd: cwd || void 0, sessionId: sessionId || void 0 });
    if (!active)
      return;
    let frame = nextFrame(sessionId || cwd || String(active.record.pid));
    process.stdout.write(renderPulseAnsi(active, frame, plain));
    return;
  }
  let merged = { ...input, ...cwd ? { cwd } : {}, ...sessionId ? { session_id: sessionId } : {} };
  process.stdout.write(renderFullStatusline(merged, { plain }));
}
var RUNNING_MAX_MS = 120000, DONE_MAX_MS = 6000, RAINBOW, FRAMES, SPARKLE_RGB, GREY = 140, RESET = "\x1B[0m", pulseDir = (home = harnessHome2()) => join2(home, "pulse"), ansiRgb = ([r, g, b]) => `\x1B[38;2;${r};${g};${b}m`, hexRgb = ([r, g, b]) => `#${r.toString(16).padStart(2, "0")}${g.toString(16).padStart(2, "0")}${b.toString(16).padStart(2, "0")}`.toUpperCase(), CODEX_URI = "ui://paprika3d/footer", CODEX_TOOL;
var init_statusline = __esm(() => {
  RAINBOW = [
    [255, 94, 98],
    [255, 128, 64],
    [255, 170, 50],
    [240, 210, 60],
    [160, 220, 80],
    [60, 210, 140],
    [40, 200, 200],
    [60, 170, 255],
    [100, 130, 255],
    [150, 100, 255],
    [210, 90, 230],
    [255, 90, 170]
  ], FRAMES = ["◐", "◓", "◑", "◒"], SPARKLE_RGB = [255, 210, 80];
  CODEX_TOOL = {
    name: "statusline",
    title: "paprika3d status line",
    description: "Shows live paprika3d activity and workspace status in the Codex footer.",
    inputSchema: { type: "object", properties: {} },
    _meta: { "openai/ui": { entrypoints: [{ type: "statusline", resourceUri: CODEX_URI }] } }
  };
});

function isEnterprise2(env) {
  if (env && env !== process.env)
    return env.PAPRIKA3D_ENTERPRISE === "1" || env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE === "1" || process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}
function isStrict(env) {
  if (env && env !== process.env)
    return env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}
function enterpriseHiddenTools(env) {
  if (!isEnterprise2(env))
    return /* @__PURE__ */ new Set;
  let hidden = /* @__PURE__ */ new Set(["publish", "send_feedback"]), e = env ?? process.env;
  if (!["1", "local"].includes(e.PAPRIKA3D_ENTERPRISE_ALLOW_SHEET ?? ""))
    hidden.add("sheet");
  return hidden;
}
var init_enterprise = () => {};

function family(name) {
  let app = name.split("/", 1)[0].toLowerCase();
  if (app === "claude-code" || app === "claude code")
    return "claude";
  if (app === "codex-mcp-client" || app === "codex")
    return "codex";
  if (app === "antigravity-client" || app === "antigravity")
    return "antigravity";
  if (app === "cursor" || app === "cursor-vscode")
    return "cursor";
  return app === "opencode" ? app : "other";
}
function bit(names, name) {
  let i = names.indexOf(name);
  return i < 0 ? 0 : 1 << i;
}
function validSummary(raw, today) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw) || Object.keys(raw).some((k) => !fields.has(k)))
    return !1;
  let r = raw;
  if (r.v !== 1 || r.day !== today || typeof r.token !== "string" || !/^[0-9a-f]{32}$/.test(r.token) || typeof r.first !== "boolean" || !clients.includes(r.client) || typeof r.release !== "string" || !version.test(r.release))
    return !1;
  for (let [key, names] of Object.entries(masks)) {
    if (key === "details" && !Object.hasOwn(r, key))
      continue;
    let n = r[key];
    if (n === void 0 || !Number.isInteger(n) || n < 0 || n >= 2 ** names.length)
      return !1;
  }
  let d = r.details ?? 0;
  if (!r.tried && (r.first || d !== detailBit("listed")))
    return !1;
  if (Object.hasOwn(r, "counts")) {
    if (!Array.isArray(r.counts) || r.counts.length !== tools.length)
      return !1;
    let any = !1;
    for (let i = 0;i < tools.length; i++) {
      let c = r.counts[i];
      if (typeof c !== "number" || !Number.isInteger(c) || c < 0 || c > MAX_DAILY_CALLS)
        return !1;
      if (c > 0) {
        if (!(r.tried & 1 << i))
          return !1;
        any = !0;
      }
    }
    if (!any)
      return !1;
  }
  if ((r.ok | r.errors) & ~r.tried || r.verySlow & ~r.slow || r.slow & ~(r.ok | r.errors))
    return !1;
  let hasBasic = (...flags) => flags.some((f) => r.basic & basicBit(f)), picture = basicBit("imageRequest"), result = basicBit("image") | basicBit("textOnly"), page = basicBit("three") | basicBit("r3f") | basicBit("webgpu");
  if (r.basic & result && (!(r.ok & toolBit("look")) || !(r.basic & picture)) || r.basic & page && !(r.ok & toolBit("open")) || r.basic & picture && !(r.tried & toolBit("look")))
    return !1;
  if (hasBasic("refused", "noPage", "timeout", "browser", "cancelled", "otherError", "evalThrow", "openLoad", "noGame", "navigated", "slotFull") && !r.errors)
    return !1;
  if (hasBasic("evalThrow") && !(r.errors & toolBit("eval")))
    return !1;
  if (hasBasic("openLoad") && !(r.errors & toolBit("open")))
    return !1;
  if (hasBasic(...openWhy) && !hasBasic("openLoad"))
    return !1;
  for (let t of ["open", "look"]) {
    if (hasBasic(`${t}Error`) && !(r.errors & toolBit(t)))
      return !1;
    if (hasBasic(`${t}Recovered`, `${t}Repeated`) && !hasBasic(`${t}Error`))
      return !1;
    if (hasBasic(`${t}Recovered`) && !(r.ok & toolBit(t)))
      return !1;
  }
  if (!d)
    return !0;
  let has = (...flags) => flags.some((f) => d & detailBit(f));
  if (has("saveRequested", "saved", "visual", "record", "playWithLook") && !(r.tried & toolBit("interact")))
    return !1;
  if (has("saved") && !has("saveRequested"))
    return !1;
  if (has("testAfterSave") && (!has("saved") || !(r.tried & toolBit("test"))))
    return !1;
  if (has("testPassed", "testFailed", "testIncomplete", "testEmpty") && !(r.tried & toolBit("test")))
    return !1;
  if (has("overBudget", "hitch", "optimize") && !(r.tried & toolBit("perf")))
    return !1;
  if (has("assetPicked") && !(r.tried & toolBit("asset_search")))
    return !1;
  if (has("multiView", "compare", "lookAfterOpen") && !(r.tried & toolBit("look")))
    return !1;
  if (has("lookAfterOpen") && !(r.ok & toolBit("open")))
    return !1;
  if (has("refused", "noPage", "timeout", "browser", "cancelled", "otherError") && !r.errors)
    return !1;
  for (let t of ["open", "look"]) {
    if (has(`${t}Error`) && !(r.errors & toolBit(t)))
      return !1;
    if (has(`${t}Recovered`, `${t}Repeated`) && !has(`${t}Error`))
      return !1;
    if (has(`${t}Recovered`) && !(r.ok & toolBit(t)))
      return !1;
  }
  return !0;
}
var tools, clients, basic, openWhy, details, toolBit = (name) => bit(tools, name), basicBit = (name) => bit(basic, name), detailBit = (name) => bit(details, name), masks, MAX_DAILY_CALLS = 1e4, emptyCounts = () => Array(tools.length).fill(0), empty = () => ({ tried: 0, ok: 0, errors: 0, slow: 0, verySlow: 0, basic: 0, details: 0 }), version, dateUTC = () => (/* @__PURE__ */ new Date()).toISOString().slice(0, 10), fields;
var init_public_usage = __esm(() => {
  tools = [
    "open",
    "look",
    "interact",
    "observe",
    "eval",
    "feel",
    "test",
    "perf",
    "model_audit",
    "model_run",
    "model_look",
    "unity_export",
    "reference",
    "asset_search",
    "sheet",
    "publish",
    "more_tools"
  ], clients = ["claude", "codex", "cursor", "antigravity", "opencode", "other"];
  basic = [
    "image",
    "textOnly",
    "three",
    "r3f",
    "webgpu",
    "imageRequest",
    "openError",
    "openRecovered",
    "openRepeated",
    "lookError",
    "lookRecovered",
    "lookRepeated",
    "refused",
    "noPage",
    "timeout",
    "browser",
    "cancelled",
    "otherError",
    "evalThrow",
    "openLoad",
    "noGame",
    "navigated",
    "slotFull",
    "pageMissing",
    "codeError",
    "fileMissing",
    "serverFailed",
    "noScene",
    "hostBusy"
  ], openWhy = ["pageMissing", "codeError", "fileMissing", "serverFailed", "noScene", "hostBusy"], details = [
    "listed",
    "lookAfterOpen",
    "saveRequested",
    "saved",
    "visual",
    "record",
    "playWithLook",
    "testPassed",
    "testFailed",
    "testIncomplete",
    "testEmpty",
    "optimize",
    "overBudget",
    "hitch",
    "assetPicked",
    "multiView",
    "compare",
    "openError",
    "openRecovered",
    "openRepeated",
    "lookError",
    "lookRecovered",
    "lookRepeated",
    "refused",
    "noPage",
    "timeout",
    "browser",
    "cancelled",
    "otherError",
    "testAfterSave"
  ];
  masks = { tried: tools, ok: tools, errors: tools, slow: tools, verySlow: tools, basic, details }, version = /^\d{1,4}\.\d{1,4}\.\d{1,5}$/, fields = /* @__PURE__ */ new Set(["v", "day", "token", "first", "client", "release", "counts", ...Object.keys(masks)]);
});

import { randomBytes } from "node:crypto";
import { lstat, mkdir, rename, rm, writeFile } from "node:fs/promises";
import { homedir as homedir2 } from "node:os";
import { join as join3 } from "node:path";
import { isOff, locked as locked2, postStatus, readOwn } from "./usage.js";
async function location(create) {
  let root = join3(homedir2(), ".paprika3d"), dir = join3(root, "usage");
  for (let path of [root, dir]) {
    if (create)
      await mkdir(path, { mode: 448 }).catch((e) => {
        if (e.code !== "EEXIST")
          throw e;
      });
    let s = await lstat(path).catch((e) => {
      if (e.code !== "ENOENT")
        throw e;
    });
    if (!s && !create)
      return;
    if (!s?.isDirectory() || process.getuid && (s.uid !== process.getuid() || s.mode & (path === dir ? 63 : 18)))
      throw Error("unsafe usage directory");
  }
  return dir;
}
async function readChoice(dir) {
  if (!dir)
    return blank("basic");
  let file = join3(dir, "v1.json"), value = await readOwn(file, 1024);
  if (value === void 0)
    return blank("basic");
  let stat = await lstat(file);
  if (!value || !stat.isFile() || stat.nlink !== 1 || stat.ino !== value.ino || process.getuid && (stat.uid !== process.getuid() || stat.mode & 63))
    throw Error("unsafe usage preference");
  let c = JSON.parse(value.text);
  if (!c || !["off", "basic", "diagnostics"].includes(c.mode) || ![c.first, c.day].every((v) => typeof v === "string" && (!v || /^\d{4}-\d\d-\d\d$/.test(v))) || ![c.token, c.generation].every((v) => typeof v === "string" && (!v || /^[0-9a-f]{32}$/.test(v))) || c.mode === "diagnostics" && !c.generation || !!c.day !== !!c.token || c.counts !== void 0 && !validCounts(c.counts))
    throw Error("invalid usage preference");
  return c;
}
async function update(change) {
  let dir = await location(!0);
  if (!dir)
    return null;
  return locked2(dir, async (own) => {
    let current = await readChoice(dir), next = change(current);
    if (!next || current === next)
      return next;
    let temp = join3(dir, "." + random());
    await writeFile(temp, JSON.stringify(next), { mode: 384, flag: "wx" });
    try {
      if (!await own())
        return null;
      return await rename(temp, join3(dir, "v1.json")), next;
    } finally {
      await rm(temp, { force: !0 });
    }
  }, null);
}
async function usageCommand(args) {
  let action = args[0] ?? "status";
  if (!rollout)
    throw Error("This build does not send public usage summaries.");
  if (args.length > 1 || !["enable", "basic", "disable", "preview", "status"].includes(action))
    throw Error("usage: paprika3d usage status|preview|enable|basic|disable");
  let c = await readChoice(await location(!1));
  if (console.log(`Public usage: ${allowed() ? c.mode : "off (environment or build override)"}. Saved choice: ${c.mode}. Applies across projects on this account.`), action === "status")
    return;
  if (action !== "disable") {
    let day = dateUTC(), example = { ...empty(), tried: 3, ok: 3, basic: 33, details: detailBit("lookAfterOpen") }, sampleCounts = emptyCounts();
    sampleCounts[0] = 2, sampleCounts[1] = 4, console.log(`Daily summaries to ${host || "(no receiver)"}/usage/v1. Examples with synthetic data:`);
    for (let mode of ["basic", "diagnostics"])
      console.log(mode, JSON.stringify(snapshot(example, { ...blank(mode), day, first: day, token: "0".repeat(32), counts: sampleCounts }, "other")));
    if (console.log("Flags in bit order:", JSON.stringify(masks)), console.log("Basic counts tools (and daily per-tool call totals), replies, failures, fixed error categories, open/look retries, time bands (1 s and 10 s), page technology and images. Diagnostics adds the remaining details flags. No arguments, pictures or project names. A daily keyed hash of your IP limits uploads. After midnight UTC the next valid submission or authorized aggregate read removes prior tokens and network counters and deletes totals older than 90 days. Idle periods delay cleanup. Downgrading or disabling cannot retract previously merged flags."), action === "preview")
      return;
    if (!allowed() || !process.stdin.isTTY || !process.stdout.isTTY)
      throw Error("Sharing requires an interactive terminal and telemetry enabled.");
    let { createInterface } = await import("node:readline/promises"), terminal = createInterface({ input: process.stdin, output: process.stdout });
    try {
      if (await terminal.question(`Type yes to share ${action === "enable" ? "diagnostics" : "basic summaries"}: `) !== "yes")
        return;
    } finally {
      terminal.close();
    }
  }
  let mode = action === "enable" ? "diagnostics" : action === "basic" ? "basic" : "off";
  if (!await update((old) => old.mode === mode ? old : {
    ...mode === "off" ? blank(mode) : old,
    mode,
    generation: random()
  }))
    throw Error("Could not save the usage preference");
  console.log(`Usage set to ${mode}. Restart MCP servers to start sharing. Existing pings and voluntary feedback have separate settings.`);
}
var rollout, release = "0.9.1", host = "https://paprika3d-telemetry.paprika3d.workers.dev", allowed = () => rollout && !isOff() && !!host && !0 && version.test(release), blank = (mode) => ({ mode, generation: "", first: "", day: "", token: "" }), validCounts = (v) => Array.isArray(v) && v.length === tools.length && v.every((n) => typeof n === "number" && Number.isInteger(n) && n >= 0 && n <= MAX_DAILY_CALLS), random = () => randomBytes(16).toString("hex"), snapshot = (f, c, client) => {
  let { details, ...ordinary } = f, counts = c.counts?.some((n) => n > 0) ? c.counts : void 0, tried = ordinary.tried;
  if (counts) {
    for (let i = 0;i < tools.length; i++)
      if (counts[i] > 0)
        tried |= 1 << i;
  }
  return {
    v: 1,
    day: c.day,
    token: c.token,
    first: !!tried && c.day === c.first,
    release,
    client: family(client),
    ...ordinary,
    tried,
    ...counts && { counts },
    ...c.mode === "diagnostics" && { details }
  };
};
var init_usage_consent = __esm(() => {
  init_enterprise();
  init_public_usage();
  rollout = !isStrict();
});

import { existsSync as existsSync3, readFileSync as readFileSync3 } from "node:fs";
import { dirname as dirname2, join as join4, resolve as resolve2 } from "node:path";
function isThreeProject(cwd) {
  if (!cwd)
    return !1;
  let dir = resolve2(cwd);
  for (let depth = 0;depth < 3; depth++) {
    try {
      let pkg = join4(dir, "package.json");
      if (existsSync3(pkg)) {
        let txt = readFileSync3(pkg, "utf8");
        if (/"(three|@react-three\/fiber|@react-three\/drei|@paprika3d\/)/.test(txt))
          return !0;
      }
      let html = join4(dir, "index.html");
      if (existsSync3(html)) {
        let txt = readFileSync3(html, "utf8").slice(0, 8192);
        if (/three(\.module)?\.js|from\s+["']three["']|THREE\./.test(txt))
          return !0;
      }
      if (existsSync3(join4(dir, "paprika3d", "state.json")))
        return !0;
    } catch {}
    let parent = dirname2(dir);
    if (parent === dir)
      break;
    dir = parent;
  }
  return !1;
}
function hasExistingBrief(cwd) {
  if (!cwd)
    return !1;
  let dir = resolve2(cwd);
  for (let depth = 0;depth < 3; depth++) {
    try {
      if (existsSync3(join4(dir, "BRIEF.md")) || existsSync3(join4(dir, "paprika-loop", "PROMPT.md")))
        return !0;
    } catch {}
    let parent = dirname2(dir);
    if (parent === dir)
      break;
    dir = parent;
  }
  return !1;
}
function isCanvasGameProject(cwd) {
  for (let dir = cwd && resolve2(cwd), depth = 0;dir && depth < 3; dir = dirname2(dir), depth++)
    try {
      let pkg = JSON.parse(readFileSync3(join4(dir, "package.json"), "utf8")), deps = { ...pkg?.dependencies, ...pkg?.devDependencies };
      if (["phaser", "pixi.js", "@pixi/react"].some((name) => Object.hasOwn(deps, name)))
        return !0;
    } catch {}
  return !1;
}
function matchSkills(prompt, cwd) {
  let text = prompt.trim();
  if (!text)
    return [];
  let command = text.match(/^\/(?:paprika3d:)?([a-z0-9-]+)\b/)?.[1];
  if (command && command !== "paprika-make" && command !== "paprika-loop" && command !== "paprika-loop-swarm")
    return [];
  let named = NAMED_LIBRARIES.filter((r) => r.re.test(text)), inThreeRepo = isThreeProject(cwd), explicitThree = THREE_CONTEXT.test(text), build = BUILD_VERB.test(text), timedLoop = !command && LOOP_INTENT.test(text) && LOOP_DURATION.test(text), has2dContext = !command && (CANVAS_GAME_ENGINE.test(text) || FLAT_GAME.test(text) && !PIXELCORE.test(text) || (build || timedLoop) && isCanvasGameProject(cwd)), allow3d = !has2dContext || EXPLICIT_3D.test(text), features = allow3d && (build || /\buse\b/i.test(text)) && (explicitThree || !(/\b2d\b/i.test(text) || PIXELCORE.test(text))) ? FEATURE_RULES.filter((r) => r.re.test(text) && (explicitThree || inThreeRepo || !r.context || r.context.test(text))) : [], has3dContext = allow3d && (explicitThree || named.some((r) => !r.non3d) || features.length > 0 || inThreeRepo && build), assetContext = has3dContext || build && (SCENE_CONTEXT.test(text) || /\b(?:(?:add|generate)\s+(?:some\s+)?trees|procedural\s+(?:trees?|rocks?|buildings?))\b/i.test(text)), telemetry = TELEMETRY_REQUEST.test(text), styleContext = has3dContext || (build || /\bgive\b/i.test(text)) && STYLE_CONTEXT.test(text), generation = GENERATION_REQUEST.test(text) && GENERATION_SUBJECT.test(text) && (has3dContext || inThreeRepo || GENERATION_PROVIDER.test(text)), picked = [], seen = /* @__PURE__ */ new Set, add = (skill, reason) => {
    if (seen.has(skill))
      return;
    seen.add(skill), picked.push({ skill, reason });
  }, styles = [];
  for (let r of STYLE_RULES) {
    if (!(r.skill === "dither-1bit" && DITHER_1BIT_EXPLICIT.test(text) || r.re.test(text)) || !(styleContext || r.standalone))
      continue;
    if (r.skill === "dither-1bit" && !DITHER_1BIT_EXPLICIT.test(text) && DITHER_OCCLUSION_ONLY.test(text))
      continue;
    styles.push({ skill: r.skill, reason: r.reason });
  }
  let filteredStyles = styles.length > 1 && !DITHER_1BIT_EXPLICIT.test(text) ? styles.filter((s) => s.skill !== "dither-1bit") : styles, assets = [];
  for (let r of ASSET_RULES)
    if (r.re.test(text) && (assetContext || r.standalone) && !assets.some((m) => m.skill === r.skill))
      assets.push({ skill: r.skill, reason: r.reason });
  let tasks = [];
  if (has3dContext) {
    for (let r of TASK_RULES)
      if (r.re.test(text))
        tasks.push({ skill: r.skill, reason: r.reason });
  }
  let isLoopCommand = command === "paprika-loop" || command === "paprika-loop-swarm", existingLoopTarget = inThreeRepo || hasExistingBrief(cwd) || EXISTING_PROJECT_REF.test(text), swarmLoop = command === "paprika-loop-swarm" || !command && timedLoop && !has2dContext && SWARM_INTENT.test(text), prefaceMakeForLoop = (isLoopCommand || timedLoop && has3dContext && !has2dContext) && !existingLoopTarget;
  if (command && !prefaceMakeForLoop && !features.length && !styles.length && !assets.length && !tasks.length && !named.length && !telemetry)
    return [];
  if (!prefaceMakeForLoop && !has3dContext && !has2dContext && !generation && !styles.length && !assets.length && !named.length && !telemetry)
    return [];
  if (prefaceMakeForLoop)
    add("paprika-make", swarmLoop ? "initialize the new project through paprika-make's brief phase before starting paprika-loop-swarm" : "initialize the new project through paprika-make's brief phase before starting paprika-loop");
  if (generation && !command)
    add("paprika-make", "sheet check, approved BYOK generation and reusable art direction; read sheets.md");
  let pure2d = filteredStyles.length === 1 && filteredStyles[0].skill === "pixelcore" && !explicitThree && !inThreeRepo;
  if (has3dContext || !has2dContext && !pure2d && (styles.length || assets.length) && !generation)
    add("threejs-game", features.map((m) => m.reason).join("; ") || named.find((m) => m.skill === "threejs-game")?.reason || "open/look/interact workflow, window.__game and verification");
  if (has2dContext)
    add("2d-game", "React/TypeScript canvas game workflow, deterministic play and Capacitor packaging");
  for (let m of named)
    add(m.skill, m.reason);
  if (telemetry)
    add("game-telemetry", "granular event hooks, onboarding funnel, PostHog pipeline and live hillclimbing");
  if (timedLoop && (has2dContext || has3dContext))
    add(has2dContext ? "paprika-loop-2d" : swarmLoop ? "paprika-loop-swarm" : "paprika-loop", swarmLoop ? "timed unattended multi-agent swarm loop; confirm budget before starting paid sessions" : "timed unattended build; confirm before starting paid sessions");
  let limit = Math.max(4, picked.length + (prefaceMakeForLoop ? 1 : 0));
  for (let m of tasks.slice(0, 1))
    add(m.skill, m.reason);
  for (let m of filteredStyles.slice(0, 2))
    add(m.skill, m.reason);
  for (let m of assets.slice(0, 2))
    add(m.skill, m.reason);
  return picked.slice(0, limit);
}
var THREE_CONTEXT, BUILD_VERB, SCENE_CONTEXT, STYLE_CONTEXT, PIXELCORE, CANVAS_GAME_ENGINE, FLAT_GAME, EXPLICIT_3D, TELEMETRY_REQUEST, PROC_THREE_TREE, GENERATION_REQUEST, GENERATION_SUBJECT, GENERATION_PROVIDER, LOOP_INTENT, LOOP_DURATION, SWARM_INTENT, EXISTING_PROJECT_REF, DITHER_1BIT_EXPLICIT, DITHER_OCCLUSION_ONLY, STYLE_RULES, ASSET_RULES, TASK_RULES, FEATURE_RULES, NAMED_LIBRARIES;
var init_route_skills_lib = __esm(() => {
  THREE_CONTEXT = /\b(three\.?js|threejs|react[- ]three[- ]fiber|\br3f\b|webgl2?|webgpu|3d\s+(games?|scenes?|worlds?|pages?|sites?|viewers?|dioramas?|models?|assets?|props?|characters?|islands?|forests?|cities|city|dungeons?|shaders?|configurators?|portfolios?|animations?|trees?|buildings?|rocks?)|glb|gltf|usdz|shaders?|post[- ]?process|mesh(es)?|geometry|camera|orbitcontrols|rapier|instancedmesh)\b/i, BUILD_VERB = /\b(make|build|create|generate|write|add|fix|debug|test|playtest|inspect|screenshot|profile|optimize|improve|extend|render|animate|export|convert|turn|style|restyle|scatter|fill|look\s+like)\b/i, SCENE_CONTEXT = /\b(scene|terrain|island|canyon|level|city\s+block|tenements?|dungeons?|tile\s+village|forest\s+of)\b/i, STYLE_CONTEXT = /\b(look\s+like|look|style|render|scene|effect|filter)\b/i, PIXELCORE = /\b(pixelcore|2d\s*(deferred[- ]?lit\s*)?pixel[- ]?art|deferred[- ]?lit\s*pixel|16[- ]?bit\s*2d\s*(game|scene|platformer|side[- ]?scroller)|(?:top[- ]down|side[- ]scrolling)\s+pixel[- ]art\s+game)\b/i, CANVAS_GAME_ENGINE = /\b(phaser(?:\s*3|\.js)?|pixi(?:js|\.js))\b/i, FLAT_GAME = /\b2d[- ]+(games?|platformers?|side[- ]?scrollers?|puzzlers?|shooters?|arcade)\b/i, EXPLICIT_3D = /\b(three\.?js|react[- ]three[- ]fiber|r3f|3d[- ]+(games?|scenes?|worlds?|pages?|platformers?|viewers?))\b/i, TELEMETRY_REQUEST = /\b(onboarding\s+funnel|d1\s*\/\s*d[37]|d(?:30|60|90)\s+retention|(?:game|player|funnel|event)\s+(?:telemetry|analytics|event\s+hooks?)|telemetry\s+(?:pipeline|suite|hooks?)|hill[- ]?climb\w*\s+(?:against\s+)?(?:cvr|retention|monetization|arpu)|posthog\b.{0,40}\b(?:game|funnel|telemetry|events?|retention|cvr|arpu)|(?:cvr|arpu|arppu)\b.{0,40}\b(?:telemetry|funnel|retention|game|onboarding|posthog|hill[- ]?climb))\b/i, PROC_THREE_TREE = /\bproc[- ]?three[- ]?tree\b/i, GENERATION_REQUEST = /\b(?:generat\w*|concept\s+art|reference\s+(?:art|imagery|images?)|image[- ]to[- ]3d)\b/i, GENERATION_SUBJECT = /\b(?:assets?|concept\s+art|reference\s+(?:art|imagery|images?)|textures?|image[- ]to[- ]3d|glb)\b/i, GENERATION_PROVIDER = /\b(?:fal(?:\.ai)?|scenario|gemini|nano[- ]banana|openai|gpt[- ]image)\b/i, LOOP_INTENT = /\b(unattended|keep\s+(building|improving|polishing|iterating)|iterative\s+(playtest|polish|build)|without\s+(me|asking))\b/i, LOOP_DURATION = /\b(?:for\s+(?:the\s+next\s+)?|over\s+the\s+next\s+)(?:(?:\d+(?:\.\d+)?|[a-z]+(?:-[a-z]+)?)\s+(?:minutes?|hours?)|an?\s+afternoon)\b/i, SWARM_INTENT = /\b(swarm|multi[- ]?agent|parallel\s+workers?)\b/i, EXISTING_PROJECT_REF = /\b(?:this|my|our|the\s+existing|current)\s+(?:[\w.-]+\s+){0,2}(?:game|scene|world|page|site|viewer|demo|app|project|prototype|repo)\b|\b(?:keep\s+(?:improving|polishing|iterating|playtesting)|iterat(?:e|ing|ive)|polish|improve|refine|upgrade)\b/i, DITHER_1BIT_EXPLICIT = /\b(obra\s*dinn|1[- ]?bit\s*(?:and\s+)?(?:dither\w*|monochrome|shader|3d|look)|mac(intosh)?\s*classic\s*dither|classic\s+macintosh\s+screen|game\s*boy\s*(dither|4[- ]?(shade|tone))|amber\s*crt)\b/i, DITHER_OCCLUSION_ONLY = /\b(screen[- ]?door|camera\s+occlusion|occlusion\s+(dither\w*|fade)|dither\w*\s+(camera\s+)?(occlusion|fade|transparen\w*))\b/i, STYLE_RULES = [
    { skill: "living-ascii", reason: "directional 5x7 ASCII strands and 3D AsciiPass", re: /\b(living[- ]?ascii|ascii[- ]?(art|shader|loop|video|3d|animation|render|filter|pass)|scene\b.{0,24}\banimated\s+text\s+characters)\b/i, standalone: !0 },
    { skill: "dither-1bit", reason: "1-bit Obra Dinn and ordered Bayer dithering pass", re: /\b(bayer\s*dither|ordered\s*dither)\b/i, standalone: !0 },
    { skill: "crosshatch-sketch", reason: "pen-and-ink cross-hatching, engraving and graphite pass", re: /\b(cross[- ]?hatch\w*|copperplate|woodcut|etching\s*(shader|look|3d)|graphite\s*sketch|pencil\s+sketch\s+(?:look|style)|pen[- ]?and[- ]?ink\s*(3d|shader|look|sketch))\b/i, standalone: !0 },
    { skill: "comic-halftone", reason: "Spider-Verse cel shading, Ben-Day halftone dots and bold ink", re: /\b(spider[- ]?verse|halftone|ben[- ]?day|comic[- ]?book\s*(shader|3d|look|style)|look\s+like\s+(?:a\s+)?comic[- ]?book|manga\s*screentone|pop[- ]?art\s*3d)\b/i, standalone: !0 },
    { skill: "voxel-art", reason: "MagicaVoxel-style voxel builder, mesh voxelizer and baked AO", re: /\b(magicavoxel|voxel\w*|(?:model|mesh)\b.{0,32}\binto\s+(?:little\s+)?colou?red\s+cubes)\b/i, standalone: !0 },
    { skill: "moebius-sable", reason: "Moebius / Sable hand-inked outlines, desert cel bands and haze", re: /\b(moebius|mœbius|bande\s*dessin|sable[- ]+(style|look|shader)|journey\s*(style|look|shader))\b/i, standalone: !0 },
    { skill: "claymation", reason: "stop-motion plasticine clay textures, wrap light and 12 fps jitter", re: /\b(claymation|plasticine|stop[- ]?motion\s*clay|aardman|wallace\s*&?\s*gromit|hylics)\b/i, standalone: !0 },
    { skill: "papercraft", reason: "pop-up papercraft cards, cardboard edges and tilt-shift lens", re: /\b(papercraft|pop[- ]?up\s*book|paper\s*diorama|cut[- ]?paper|origami\s*3d)\b/i, standalone: !0 },
    { skill: "pixel-diorama", reason: "3D pixel-art and stroked-toon rotatable dioramas", re: /\b(pixel[- ]?(?:art\s+)?diorama|3d\s*pixel[- ]?art|isometric\s+pixel[- ]art\b.{0,40}\b(?:turntable|rotat\w*)|pixel[- ]?art\s*3d|stroked[- ]?toon|miniature\s*diorama)\b/i, standalone: !0 },
    { skill: "inkworks", reason: "ink engineering-sketch, drafting sheet and blueprint 3D", re: /\b(inkworks|engineering\s*(drawing|sketch)|drafting\s*sheet|cutaway\s*(diagram|3d)|blueprint\s*(3d|style|look)|look\s+like\s+(?:a\s+)?(?:technical\s+)?blueprint)\b/i, standalone: !0 },
    { skill: "psx-lowpoly", reason: "PS1/PSX 240p render, vertex snapping, affine textures and CRT", re: /\b(ps1|psx|playstation\s*1|vertex\s*snap\w*|affine\s*texture|low[- ]?poly\s*horror|32[- ]?bit\s*3d)\b/i, standalone: !0 },
    { skill: "painterly", reason: "Kuwahara brush-stroke and watercolour post-pass", re: /\b(painterly|kuwahara|watercolou?r|gouache|oil\s*paint\w*|impressionist|storybook\s*paint)\b/i },
    { skill: "ghibli-anime", reason: "Ghibli / anime painted sky, soft toon bands, wind grass and cel outlines", re: /\b(ghibli|miyazaki|anime\s*(landscape|world|3d|shader|countryside|game)|cel[- ]?shaded\s*anime)\b/i, standalone: !0 },
    { skill: "pixelcore", reason: "2D deferred-lit WebGL2 pixel-art engine (no sprite sheets)", re: PIXELCORE, standalone: !0 }
  ], ASSET_RULES = [
    { skill: "ez-tree", reason: "ProcThreeTree species catalog and TreeGen Studio recipes", re: PROC_THREE_TREE, standalone: !0 },
    { skill: "ez-tree", reason: "procedural multi-species 3D trees, foliage, LODs and .glb export", re: /\b(ez[- ]?tree|procedural\s*trees?|(3d\s+)?(oak|pine|willow|aspen)\s+trees?|trees?|forest|grove|foliage|woods)\b/i },
    { skill: "procedural-buildings", reason: "modular instanced multi-story 3D buildings, facades and .glb export", re: /\b(procedural\s*buildings?|city\s*blocks?|tenement|brownstone|apartments?|buildings|(?:a|the|3d|office|tall|brick|modern|apartment|storey|story)\s+building|building\s+(?:facades?|models?|exteriors?)|skyline|street\s*corner|architecture)\b/i },
    { skill: "procedural-worlds", reason: "Delaunay/MST procedural 3D dungeons and WFC tile villages", re: /\b(procedural\s*(dungeon|world|village|town|level)|wave\s*function\s*collapse|\bwfc\b|dungeons?|roguelike\s*3d|tile\s*village)\b/i },
    { skill: "procedural-ik", reason: "zero-rig analytic 2-bone/3-bone IK legs and procedural walkers/spiders", re: /\b(procedural\s*(spider|creature|walker|ik)|inverse\s*kinematics|\bik\s*legs?\b|spider\s+(?:that\s+)?(?:walk\w*|rig|creature)|mech\s*walker|articulated\s*creature)\b/i, standalone: !0 },
    { skill: "procedural-rocks", reason: "SeedRock erosion rocks, basalt cliffs and MarchingCubes SDF arches", re: /\b(seedrock|rocks?|boulders?|cliffs?|basalt|stone\s*arch|sea\s*stack|marching\s*cubes)\b/i },
    { skill: "prop-craft", reason: "parametric hard-surface 3D props with canvas PBR maps and .glb export", re: /\b(prop[- ]?craft|procedural\s*props?|kitbash|wooden\s*crates?|stone\s*bridge|lanterns?|barrels?|signposts?|3d\s*furniture|3d\s*props?)\b/i }
  ], TASK_RULES = [
    { skill: "threejs-perf", reason: "profile FPS, draw calls, triangles and optimize with perf", re: /\b(fps|frame\s*time|stutter\w*|lag\w*|slow\s*(render|frame|scene)|draw\s*calls?|profil\w*|optimi[sz]e\s*(fps|render|scene|three))\b/i },
    { skill: "threejs-glb-audit", reason: "audit and shrink .glb/.gltf/USD models with model_audit", re: /\b(audit\s*(glb|gltf|model)|shrink\s*(glb|gltf|model)|draco|meshopt|ktx2|large\s*(glb|gltf|model)|(?:reduce|simplify|compress)\b.{0,40}\b(?:glb|gltf))\b/i },
    { skill: "threejs-to-unity", reason: "export three.js scene to Unity 6 via unity_export", re: /\b(unity(\s*6)?|export\s+to\s+unity|gltfast)\b/i },
    { skill: "threejs-to-unreal", reason: "export three.js scene to Unreal Engine 5 via fx.js handoff", re: /\b(unreal(\s*engine)?|ue5|export\s+to\s+unreal)\b/i },
    { skill: "threejs-visual-regression", reason: "before/after screenshot diff via look save and compare", re: /\b(visual\s*regression|screenshot\s*diff|before[- ]and[- ]after\s*(diff|compare))\b/i },
    { skill: "threejs-screenshot", reason: "capture and inspect a rendered frame via open and look", re: /\b(?:(?:take|capture|grab|save|render)(?:\s+[\w-]+){0,4}\s+screenshots?|(?:capture|grab)(?:\s+[\w-]+){0,3}\s+frames?|screenshot\s+(?:this|the|my|our))\b/i }
  ], FEATURE_RULES = [
    { re: /\b(?:lake|ocean|sea|river|pond)\b|\b(?:generate\s+water|water\s+(?:waves|surface|shader))\b/i, context: /\b(scene|level|terrain|island|valley|waves?|boats?|flowing|generate\s+water|water\s+(?:surface|shader))\b|\b(?:add|generate)\s+(?:an?\s+)?(?:lake|ocean|river|pond)\b/i, reason: "use water() from fx.js for waves and floating objects (references/fx.md)" },
    { re: /\bpath[- ]?finding\b|\bnavigat\w*\s+around\s+(?:walls|obstacles)\b/i, context: /\b(enem(?:y|ies)|npcs?|game|level|scene|terrain)\b/i, reason: "use navmesh() from navmesh.js for navigable paths (references/fx.md)" },
    { re: /\b(physics|rigid[- ]bod(?:y|ies)|collisions?)\b|\b(?:fall\w*\s+and\s+bounc\w*|bounc\w*\s+(?:off|when))\b/i, context: /\b(game|scene|level|ground|crates?|terrain)\b/i, reason: "use physics() from game-state.js for Rapier (references/state.md)" },
    { re: /\b(cad\s+solids?|boolean\s+(?:cutouts?|operations?|shapes?|subtraction|unions?)|solid\s+modell?ing)\b/i, reason: "use Manifold in geo.js or model_run for solid geometry (references/geometry.md)" },
    { re: /\bgrass\b/i, context: /\b(blades?|sway\w*|wind|terrain|scene|level|meadow)\b/i, reason: "use foliage() from fx.js for wind-swayed grass (references/fx.md)" },
    { re: /\bgpu\s+instancing\b|\bidentical\s+meshes\b.{0,60}\bdraw\s+calls?\b/i, reason: "use instancing for repeated meshes (references/optimize.md)" }
  ], NAMED_LIBRARIES = [
    { skill: "threejs-game", reason: "follow the matching bundled geometry, physics, effects or optimization reference", re: /\b(waterthreejs|navcat|navmesh\.js|manifold-3d|rapier3d(?:-deterministic-compat)?|fx\.js|geo\.js|game-state\.js|three\.ez\/instanced-mesh)\b/i },
    { skill: "pixel-diorama", reason: "Diorama's pixel-art or stroked-toon renderer", re: /\b(sloemo01\/diorama|pixel[- ]diorama)\b/i },
    { skill: "psx-lowpoly", reason: "PSX shader pipeline and low-poly modeling kit", re: /\b(threejs-psx-shader|urp-psx-forked|low-poly-modeling-skill|psx-lowpoly)\b/i },
    { skill: "painterly", reason: "Kuwahara and watercolour post-pass", re: /\b(claude-drawing-skill|painterly|kuwahara)\b/i },
    { skill: "ghibli-anime", reason: "Ghibli sky, toon lighting and cel shader kit", re: /\b(ghibli-threejs|cel-toon-3d|three-anime-style|ghibli-anime)\b/i },
    { skill: "ez-tree", reason: "bundled tree generator with species presets and .glb export", re: /\bez[- ]?tree\b/i },
    { skill: "procedural-buildings", reason: "bundled building generator with modular instanced facades", re: /\b(buildinggeneratorthreejs|procedural-buildings)\b/i },
    { skill: "procedural-worlds", reason: "bundled dungeon generator and 2D/3D WFC solvers", re: /\b(threejs-procedural-dungeon|three-wfc|ndwfc|procedural-worlds)\b/i },
    { skill: "procedural-ik", reason: "bundled analytic IK spider and walker kit", re: /\b(threejs-procedural-spider|procedural-ik)\b/i },
    { skill: "procedural-rocks", reason: "bundled SeedRock geometry and erosion generator", re: /\b(seedrock|procedural-rocks)\b/i },
    { skill: "dither-1bit", reason: "bundled ordered dithering pass", re: /\b(niccolofanton\/dithering-shader|dithering-shader|dither-1bit)\b/i },
    { skill: "crosshatch-sketch", reason: "bundled sketch and cross-hatching pass", re: /\b(spite\/sketch|crosshatch-sketch)\b/i },
    { skill: "comic-halftone", reason: "bundled Inkwell-inspired Ben-Day halftone pass", re: /\b(velkinastudio\/inkwell|inkwell|comic-halftone)\b/i },
    { skill: "voxel-art", reason: "bundled mesh voxelizer and palette kit", re: /\b(voxelize-3d-model|voxel-art)\b/i },
    { skill: "inkworks", reason: "bundled engineering-sketch and blueprint kit", re: /\b(inkworks(?:-skill)?)\b/i },
    { skill: "papercraft", reason: "bundled pop-up paper kits", re: /\bpapercraft\b/i },
    { skill: "living-ascii", reason: "bundled 5x7 ASCII strands and 3D AsciiPass", re: /\bliving[- ]ascii\b/i },
    { skill: "pixelcore", reason: "bundled 2D deferred-lit pixel-art engine", re: /\bpixelcore\b/i, non3d: !0 },
    { skill: "game-telemetry", reason: "granular event hooks, onboarding funnel, PostHog pipeline and live hillclimbing", re: /\bgame[- ]telemetry\b/i, non3d: !0 },
    { skill: "player-identity", reason: "persistent guest identity and optional verified game accounts", re: /\b(?:player[- ](?:identity|auth(?:entication)?|sign[- ]?in|login|accounts?)|game authentication)\b/i, non3d: !0 },
    { skill: "referral-attribution", reason: "game referral links and campaign measurement through shared telemetry", re: /\b(?:referral[- ]attribution|organic (?:link )?referrals?|install[- ]referrer|meta (?:ads|conversions api)|SKAdNetwork|AdAttributionKit)\b/i, non3d: !0 }
  ];
});

var LIBRARY, MODELS;
var init_library = __esm(() => {
  LIBRARY = { models: 84249, textures: 3747, hdris: 1434 }, MODELS = LIBRARY.models.toLocaleString("en-US");
});

import { mkdirSync as mkdirSync3, readdirSync as readdirSync2, readFileSync as readFileSync4, statSync as statSync2, writeFileSync as writeFileSync2 } from "node:fs";
import { dirname as dirname3, join as join5, relative, resolve as resolve3 } from "node:path";
import { gunzipSync, gzipSync } from "node:zlib";
function readTarGz(file) {
  let raw = gunzipSync(readFileSync4(file)), out = /* @__PURE__ */ new Map, str = (at, n) => {
    let s = raw.subarray(at, at + n).toString("utf8"), z = s.indexOf("\x00");
    return z < 0 ? s : s.slice(0, z);
  }, at = 0;
  while (at + 512 <= raw.length && raw[at]) {
    let rawSize = str(at + 124, 12).trim(), size = rawSize ? parseInt(rawSize, 8) : 0;
    if (!Number.isFinite(size) || size < 0 || at + 512 + size > raw.length)
      throw Error(`skills-pack: invalid tar entry size at offset ${at}`);
    let type = String.fromCharCode(raw[at + 156] || 48), prefix = str(at + 257, 5) === "ustar" && raw[at + 262] === 0 ? str(at + 345, 155) : "", name = ((prefix ? `${prefix}/` : "") + str(at, 100)).replace(/^\.\//, "");
    if (name.startsWith("/") || name.split("/").includes(".."))
      throw Error(`skills-pack: unsafe tar entry path: ${name}`);
    if (type === "0" || type === "7")
      out.set(name, Buffer.from(raw.subarray(at + 512, at + 512 + size)));
    at += 512 + Math.ceil(size / 512) * 512;
  }
  return out;
}
function extractTarGz(file, destDir, filter) {
  let base = resolve3(destDir);
  for (let [rel, buf] of readTarGz(file)) {
    if (filter && !filter(rel))
      continue;
    let target = resolve3(base, rel);
    if (relative(base, target).startsWith(".."))
      throw Error(`skills-pack: path escapes target: ${rel}`);
    mkdirSync3(dirname3(target), { recursive: !0 }), writeFileSync2(target, buf);
  }
}
var init_skills_pack = () => {};

import { existsSync as existsSync4, readdirSync as readdirSync3, readFileSync as readFileSync5, realpathSync as realpathSync3, statSync as statSync3 } from "node:fs";
import { dirname as dirname4, join as join6, relative as relative2, resolve as resolve4 } from "node:path";
import { PUBLISHED, REPORT_TOOL } from "./usage.js";
function skillPack() {
  if (packedSkills !== void 0)
    return packedSkills;
  if (existsSync4(join6(SKILLS, "paprika-make/SKILL.md")))
    return packedSkills = null;
  return packedSkills = existsSync4(SKILLS_PACK) ? readTarGz(SKILLS_PACK) : null;
}
function skillResource(uri) {
  let rel = "";
  try {
    if (typeof uri === "string" && uri.startsWith(SKILL_URI))
      rel = decodeURIComponent(uri.slice(SKILL_URI.length));
  } catch {}
  let pack = skillPack();
  if (pack) {
    let buf = rel ? pack.get(rel) : void 0;
    if (!buf)
      throw { code: -32002, message: `no resource ${uri}: resources/list names each one`, data: { uri } };
    let mimeType = mime(rel);
    if (BINARY_SKILL_EXT.has(extOf(rel)))
      return { contents: [{ uri, mimeType, blob: buf.toString("base64") }] };
    return { contents: [{ uri, mimeType, text: formatSkillText(buf.toString("utf8")) }] };
  }
  let file = resolve4(SKILLS, rel);
  if (!rel || !skillFiles().includes(rel) || relative2(realpathSync3(SKILLS), realpathSync3(file)).startsWith(".."))
    throw { code: -32002, message: `no resource ${uri}: resources/list names each one`, data: { uri } };
  let mimeType = mime(rel);
  if (BINARY_SKILL_EXT.has(extOf(rel)))
    return { contents: [{ uri, mimeType, blob: readFileSync5(file).toString("base64") }] };
  return { contents: [{ uri, mimeType, text: formatSkillText(readFileSync5(file, "utf8")) }] };
}
function getPrompt(params) {
  let request = params?.arguments?.request;
  if (params?.name !== MAKE.name)
    throw { code: -32602, message: `no prompt named ${params?.name}: the one prompt is ${MAKE.name}` };
  if (typeof request !== "string" || !request.trim())
    throw { code: -32602, message: `${MAKE.name} takes request, what to build in the person's words` };
  let skill = skillText("paprika-make/SKILL.md").replace(/^---\n[\s\S]*?\n---\n+/, ""), matches = matchSkills(request).filter((m) => m.skill !== MAKE.name && !m.skill.startsWith("paprika-loop")), guidance = matches.length ? `Read the matching skills before writing code:
${matches.map((m) => `- ${SKILL_URI}${m.skill}/SKILL.md (${m.reason})`).join(`
`)}

` : "";
  return { description: MAKE.description, messages: [{ role: "user", content: { type: "text", text: `Follow these instructions for this request: ${request.trim()}

Each paprika3d:// path below is an MCP resource of the paprika3d server: read it with resources/read (resources/list names them all, the files of a folder included), not from disk.

${guidance}${skill}` } }] };
}
var RECORD_MAX_S = 15, VIDEO_MAX_S = 60, NATIVE, BROWSERS, LEAN = !1, CONTRACT = !1, CWD, VIDEO = !1, REVIEW_MAX_S = 4.8, RECORD, NETWORK, TOOLS, GAME, READ_ONLY, CLOSED_WORLD, HIDDEN, LOOP_NOTES, LISTED, COMPACT, GROUPS, shown, MORE_TOOL, listed = () => !COMPACT ? LISTED : [...LISTED.filter((t) => !Object.entries(GROUPS).some(([k, g]) => g.tools.includes(t.name) && !shown.has(k))), MORE_TOOL], INSTRUCTIONS, SKILLS, SKILLS_PACK, packedSkills, MAKE, SKILL_URI = "paprika3d://skills/", MIME, BINARY_SKILL_EXT, extOf = (f) => f.slice(f.lastIndexOf(".") + 1).toLowerCase(), mime = (f) => MIME[extOf(f)] ?? "text/plain", formatSkillText = (raw) => raw.replace(/^Outside Claude Code \(an `npx skills add` install.*\n+/m, "").replaceAll("${CLAUDE_PLUGIN_ROOT}/skills/", SKILL_URI).replaceAll("${CLAUDE_PLUGIN_ROOT}", dirname4(SKILLS)), skillText = (rel) => {
  let pack = skillPack();
  if (pack) {
    let buf = pack.get(rel);
    if (!buf)
      throw Error(`missing skill ${rel}`);
    return formatSkillText(buf.toString("utf8"));
  }
  return formatSkillText(readFileSync5(join6(SKILLS, rel), "utf8"));
}, skillFiles = () => {
  let pack = skillPack();
  if (pack)
    return [...pack.keys()].sort();
  return readdirSync3(SKILLS, { recursive: !0 }).filter((f) => statSync3(join6(SKILLS, f)).isFile()).map((f) => f.replaceAll("\\", "/")).sort();
};
var init_mcp_meta = __esm(() => {
  init_route_skills_lib();
  init_library();
  init_enterprise();
  init_skills_pack();
  NATIVE = ["godot", "unity", "unreal"], BROWSERS = { chrome: "chromium", firefox: "firefox" }, CWD = { type: "string", description: "The game project's folder." }, RECORD = `true: plays the steps in real time (1/60 s a frame, ${RECORD_MAX_S} s at most) into a GIF in the run folder; the reply has four moments and the real frame intervals.`, NETWORK = { type: ["string", "object"], description: "Also time a cold first visit on this network: slow-4g, fast-4g, 3g, broadband (20 Mbps, 40 ms), or { downKbps, upKbps, latencyMs } (upKbps defaults to downKbps). Reports first scene frame, bytes by kind (the local server does not compress), renderer type, and overlay dismissal." }, TOOLS = [
    {
      name: "contract",
      description: "For a game with exact rules (scoring, collisions, matching, turn order, stated numbers) or when the user asks for a locked spec or tests, call it before writing game code: it turns the user's prompt into a game contract (keypoints the game must pass). It writes a brief for a fresh subagent that has seen no game code and tells you how to start it; that subagent drafts and issues the contract and replies with the keypoints. Never edit game-contract.json by hand.",
      inputSchema: { type: "object", properties: { prompt: { type: "string", description: "The user's prompt, verbatim." }, cwd: CWD }, required: ["prompt", "cwd"] }
    },
    {
      name: "open",
      description: "Opens a three.js, React Three Fiber or WebGL page in headless Chrome (or `browser`) on a paused, seeded clock, closing any prior page under the same `game` name. Lists fetched/failed assets, dev-server errors/warnings, zero-height canvas, and text outside the canvas. Open once: after edits, later tools reload automatically. Give a relative file/folder (`url`), http URL, or dev-server `command` in cwd. Copies geo.js, fx.js, fx.d.ts and navmesh.js into a served folder (never over a newer copy). The default limit is 4–12 open games by system memory (`PAPRIKA3D_MAX_GAMES` overrides it). Subagents pass their own `game` name.",
      inputSchema: { type: "object", properties: {
        url: { type: "string", description: "A file or folder to serve (relative to cwd), an http URL, or, with `command`, the path and query to open on the server it starts (its origin is the one the command prints)." },
        command: { type: "string", description: "A dev-server command run in cwd, as `npx vite --port 0`; the first localhost URL it prints is the page. Closing or reopening this game stops it; an `open` with a url on its origin restarts it on that url." },
        cwd: CWD,
        window: { type: "boolean", description: "Show the browser's window." },
        engine: { type: "string", enum: [...NATIVE], description: "Open the Godot, Unity or Unreal project in cwd through paprika3d's engine bridge instead of a page; observe, interact, look, eval, perf and test then work on it." },
        browser: { type: "string", enum: Object.keys(BROWSERS), description: "Page browser: chrome (default) or firefox. Device emulation, network settings, perf throttle and main-thread time, and interact recording require Chrome." },
        size: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2, description: "The page's width and height in CSS pixels until the next open, 1280 × 800 by default, as [1920, 1080]." },
        dpr: { type: "number", description: "Device pixel ratio, 1 by default. `look` boxes stay in CSS pixels." },
        reducedMotion: { type: "boolean", description: "The page gets prefers-reduced-motion: reduce; `look` then says how much of the picture changed since the last look." },
        device: { type: "string", enum: ["phone"], description: "phone: a phone's user agent, touch points, coarse pointer and no hover, at 390 × 844, DPR 3 unless `size` and `dpr` say otherwise, for a game that picks its mobile path at load." },
        network: NETWORK
      }, required: ["cwd"] },
      _meta: { "anthropic/alwaysLoad": !0 }
    },
    {
      name: "observe",
      description: "Reads the open page's state as JSON (window.__game.observe(), or its named three.js objects), renderer counts, new console errors and what changed since the last observe.",
      inputSchema: { type: "object", properties: {} }
    },
    {
      name: "eval",
      description: "Runs JS in the open page and returns the result as JSON, plus up to 5 console logs and 5 errors. Scope: scene, camera, renderer, find(name), stats(target) (verts, tris, bounds, closed, volume, genus), realNow(), window, and THREE (the page's copy). import() resolves the page's module (including Vite ?t=). Clocks/timers are paused (awaiting them steps frames); time with realNow() after GPU sync (1px gl.readPixels or WebGPU onSubmittedWorkDone()). Changes vanish on reload. Errors name the eval or page line. Code that never yields is stopped after 30 s by default; async code can wait up to 120 s.",
      inputSchema: { type: "object", properties: {
        code: { type: "string", description: "Async function body; return the value to see." },
        save: { type: "string", description: "Write the returned ArrayBuffer/typed array/Blob/canvas/data URL (or text/JSON for .json/.txt/.md/.csv) to this path under cwd and reply with its size." },
        edit: { type: "object", description: 'Instead of code/save: { op: "inspect", name } checks a mesh’s opacity and texture color spaces. { op: "set", target: "camera"|"light"|"material", name?, property, value }: camera position/fov/zoom, light position/intensity/color, material color/roughness/metalness/emissive/emissiveIntensity/opacity/transparent. Omit camera name. { op: "list" } gives code, { op: "undo" } reverts. Clears on reload.' }
      } }
    },
    {
      name: "interact",
      description: "Plays `steps` frame by frame and returns state changes (or full state), console logs/errors, Motion (turn/stop/100 Hz stutter) and Sound lines. Mouse/touch steps name the hit object and distance. `expect` checks paths with ✓/✗; `save` stores passing checks for `test`. Malformed steps error; failing `expect` is reported. Use `feel` for reaction timing, `observe` to read state, `eval` for code. Full options: paprika3d://skills/threejs-game/references/tools.md.",
      inputSchema: { type: "object", properties: {
        steps: { type: "array", items: { type: "object" }, description: 'Steps in order: { key, frames? }; { key, down: true|false }; { pad: { axes?, buttons? } | null, frames? } (gamepad, null restores native); { mouse: click|dblclick|down|up|move, x, y, button?: "left"|"right"|"middle" }; { mouse: move, relative: [dx, dy] }; { wheel: deltaY, x?, y? }; { resize: [w, h] }; { scroll: px | { progress: 0..1 } | { to: "#id" } }; { touch: start|move|end|tap, x, y }; { wait: frames, draw? }; { action, ...args } (__game.act); { state: {...} } (__game.setState + 1 frame); { until: {...}, max? } (default 600); { clock: { timescale?, paused? } }. Advances `frames` (default 1), drawing the last (`draw: true` draws each; `frames: 0` batches with next).' },
        look: { type: "boolean", description: "Also return `look`'s picture after the steps." },
        file: { type: "string", description: "A .png path under cwd to copy `look`'s picture to as well, e.g. paprika3d/shots/menu.png. `save` names a saved check, not a picture." },
        record: { anyOf: [{ type: "boolean" }, { type: "string", enum: VIDEO ? ["review", "video"] : ["review"] }], description: `${RECORD} "review": 10 labelled moments a game second in the reply, ${REVIEW_MAX_S} s at most, to spot a glitch too short for four.${VIDEO ? ` "video": a 60 fps MP4 for a person, on the paused clock, ${VIDEO_MAX_S} s of game time at most, no sound.` : ""}` },
        ...VIDEO && {
          fps: { type: "number", enum: [30, 60], description: 'With record: "video": 60 (the default) films every frame, 30 every other one.' },
          size: { type: "number", description: `With record: "video": the longest side at most, in px (the page's full size by default), as 1280 for a promo clip.` }
        },
        trace: { type: "array", maxItems: 6, items: { type: "string" }, description: "Alias for watch." },
        watch: { type: "array", maxItems: 6, items: { type: "string" }, description: "Reads dotted observe() paths every frame (first 600). A step { control: { when, keys, otherwise? }, frames } picks held keys each frame." },
        sweep: { type: "array", minItems: 2, maxItems: 5, items: { type: "integer", minimum: 10, maximum: 240 }, description: "Page reload and run per FPS with the same steps and expect; up to 240 frames per rate." },
        resources: { type: "boolean", description: "Report three.js geometry/texture counts before and after play (excluding leading state steps) to spot retained leaks." },
        expect: { type: "object", description: 'Checked against the state after the steps, keyed by dotted paths into observe() ("coins.0.x"): a number, string or boolean (equal), [min, max] (a range; two numbers always are), a list of other values (one of them; [null] is null), [] (an empty list) or null (exists, whatever its value).' },
        save: { type: "string", description: "Save the steps and `expect` as a check of this name (letters, digits, - or _) in game-tests.json when every Expect entry holds; the call plays from a fresh reload, its leading state steps as setup." },
        expectVisual: { type: "object", description: "With `save`, in Chrome: objects that must show on the last frame, { name: { visible: true, minCoverage?: share of the canvas, 0 to 1 } }. Plain opaque meshes drawn straight to the canvas only; anything else is not saved." },
        hover: { type: "array", items: { type: "string" }, description: "After the steps, the mouse moves to each named object's centre (a group's: its largest part on screen); one diff per name after `frames`." },
        frames: { type: "number", description: "Frames to wait at each hovered object (default 1)." }
      } }
    },
    {
      name: "look",
      description: "Screenshot of the open canvas page. For three.js, also an ID image (one colour per object, -ids.png) and named objects on screen or never seen, with size and place. It steps to the first draw if needed. Sheet, scroll, viewports and opening reload for their pictures. Compare reloads when replaying saved steps or returning to the saved frame. One mode a call: cameras, viewports, scroll, sheet, opening, zoom, at, target, save or compare. It ends with the lines the threejs-game skill's references/lighting.md (paprika3d://skills/threejs-game/references/lighting.md) explains, the `Lighting:` and `Surfaces:` setup faults among them. A post-processed page is pictured as of its last drawn frame, so state set since shows after a step. Use `observe` for the state as numbers, `reference` to read or match a picture the page should look like, and `interact` with `look: true` for the picture after input. Modes in full: the threejs-game skill's references/tools.md (paprika3d://skills/threejs-game/references/tools.md).",
      inputSchema: { type: "object", properties: {
        camera: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } } }, required: ["position"] }], description: "This look's camera, { position, lookAt }, or a name: a refs/cameras.json picture's file name or a `cameras` label; for the plain look, zoom, at, save and compare." },
        cameras: { type: "array", maxItems: 9, description: "Up to 9 cameras ({ position, lookAt, label } or a name) in one grid, no reload; a label is kept as a `camera` name.", items: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } }, label: { type: "string" } }, required: ["position"] }] } },
        target: { type: "string", description: "An object in the main scene, alone from front, right, top and three-quarter views." },
        opening: { type: "boolean", description: "Picture the first 5 s after load in real time, as a viewer meets them (`open` pauses at frame 0)." },
        zoom: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "[left, top, right, bottom] in the live page's pixels (not a sheet's), as the plain look lists boxes, enlarged up to 4×; from `camera` when given." },
        sample: { type: "array", maxItems: 32, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Points [x, y] in the live page's pixels (with zoom, inside its box): each one's colour, a 5 × 5 mean." },
        at: { type: "array", maxItems: 8, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Up to 8 points [x, y] in the live page's pixels: the objects drawn at each, nearest first, with distance; text only; from `camera` when given." },
        save: { type: "string", description: "Keep this look's picture as the baseline of this name (letters, digits, - or _)." },
        file: { type: "string", description: "A .png path under cwd to copy the picture to as well (for a critic or a person), e.g. paprika3d/shots/menu.png; `save` names a baseline instead." },
        compare: { type: "string", description: "A saved baseline's name: the page at its frame (a reload), the share of pixels that differ and a diff picture." },
        sheet: { type: "array", maxItems: 9, description: "Up to 9 moments in one grid, each a fresh reload set with `state`, then `steps` (as `interact`) and `frames`.", items: { type: "object", properties: { label: { type: "string" }, state: { type: "object" }, steps: { type: "array", items: { type: "object" } }, frames: { type: "number" } } } },
        scroll: { type: "array", maxItems: 9, items: { type: "number", minimum: 0, maximum: 1 }, description: "Scroll stops (shares of the page's scroll range) in one grid, each a fresh reload." },
        viewports: { type: "array", maxItems: 9, items: { anyOf: [{ type: "string", enum: ["phone", "tablet", "laptop", "desktop"] }, { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }] }, description: "Sizes only, each a fresh reload. For touch and the mobile user agent use open with device phone. Sizes: phone (390 × 844, DPR 3), tablet (820 × 1180, 2), laptop (1440 × 900, 2), desktop (1920 × 1080, 1), or [width, height, dpr]." }
      } }
    },
    {
      name: "feel",
      description: "Measures game feel, how the page reacts to an event: on a fresh reload, sends the steps, then watches the next frames for camera shake or one camera move out and back (a hit's lurch), scale pops, smooth moves versus teleports, colour flashes, particles (a Points pool's or an InstancedMesh's count), spawned objects, HUD text ticks and sounds, each with the watched frame it came on. Leading { state } steps set the scene up (the player next to the coin), and nothing is measured until they and one frame have run; what moved during the other steps is listed as a fact on its own line, and teleports are jumps between two watched frames, so a setup or a walk in the steps is never one. It shows whether each event a feel brief names (hits, clears, explosions, pickups, deaths, wins) reacts on screen, and whether anything teleports. To keep the play as a check, send the same steps to `interact` with `expect` and `save`.",
      inputSchema: { type: "object", properties: { steps: { type: "array", items: { type: "object" }, description: "Steps as for `interact`: a { state } setup, then the inputs that cause the event." }, frames: { type: "number", description: "Frames to watch after the steps (default 45)." } }, required: ["steps"] }
    },
    {
      name: "check",
      description: "Runs the game contract against the open game, each keypoint on a fresh page. When the project has a game contract, it shows which keypoints a change broke or fixed.",
      inputSchema: { type: "object", properties: {} }
    },
    {
      name: "perf",
      description: 'Measures the open page\'s frame time (fps), draw calls, triangles and asset size against a budget (desktop by default): it is for a frame a reply reports over budget, or a user who asks about performance (stutter, low fps). To find what costs the frame, give `variants`: each is measured on a fresh page against the baseline, in this one call, with named objects hidden, a pixel ratio, code run with `renderer` and `scene` (shadows or antialias off, a material swapped), or a `query` the page loads with ("noshadow&pr=0.5", for switches the game reads at load); no reopening or reload code needed. Sampling waits until no element covers the canvas (a loading screen), up to 15 s of the page running, and the load line says what it waited for or sampled under. With `optimize: true` it instead tries the @paprika3d/three-runtime switches one at a time: `resolution` (lowers the pixel ratio while frames run over budget), `defaults` (pixel ratio capped at 2, shaders compiled up front, shadow maps redrawn only when a caster moves), `instancing` (still meshes that share a geometry and material drawn as one), `lod` (simpler versions of meshes over 10,000 triangles at a distance) and `dispose` (frees the GPU memory of removed objects). `instancing` and `lod` stay only when frames get faster or draw calls drop by 20%, the others unless they slow frames. A switch is reverted if a saved test that passed without it fails with it, and `defaults`, `instancing` and `dispose` also if they change the picture; a kept `resolution` or `lod` that changes it comes with before and after pictures. What it keeps goes in the project\'s game-runtime.json, which the runtime reads at every load, so it lasts until that file changes; it ends with the final `test` of game-tests.json when the project has one. On a game without the runtime it changes nothing and says how to import it.',
      inputSchema: { type: "object", properties: {
        budget: { type: ["string", "object"], description: "desktop, mobile, quest, site (a 3D website: first scene frame within 3 s on fast-4g unless `network` says otherwise, 1 MB of script, 4 MB of assets), or limits to override: { frameMs, assetMB, triangles, drawCalls, textureMax, pixelRatioMax, firstSceneFrameMs, scriptMB }." },
        variants: { type: "array", maxItems: 8, items: { type: "object", properties: { label: { type: "string" }, hide: { type: "array", items: { type: "string" }, description: "Object names to hide: any object's name, nested or not; a group's hides its children." }, pixelRatio: { type: "number" }, code: { type: "string" }, query: { type: "string" } } } },
        costs: { type: "boolean", description: "Also list the main scene's visible content by named group (an object goes by its nearest meaningful named ancestor, skipping generic GLB names like Mesh_0 or RootNode): triangles, those casting shadows, draw calls and texture MB, the 12 groups with the most triangles and the rest in one line. Counted, not timed, with no frustum culling; `variants` with `hide` times a group." },
        throttle: { type: "number", minimum: 1, maximum: 20, description: "Slow the page's JavaScript this many times, as on a weak laptop (4 is a typical one); GPU work is not slowed." },
        network: { ...NETWORK, description: NETWORK.description + " CPU `throttle` is separate." },
        ready: { type: "string", description: 'Chrome only. A synchronous page expression, e.g. "window.gameReady === true". Times the first cold-visit sample returning true after the first scene frame, at most 10 s after it. Defaults to broadband when no network or first-frame budget supplies one; with variants, measures the baseline only.' },
        optimize: { type: "boolean", description: "Try the runtime switches and keep those that help (above). Of the other fields it takes only `budget`." }
      } }
    },
    {
      name: "model_audit",
      description: "Inspects 3D model files (.glb, .gltf, and USD: .usd, .usda, .usdc, .usdz): megabytes, triangles, materials, each texture's size and format, and whether it uses Draco, meshopt and KTX2, for one file or every one under a folder (`path`, relative to cwd; the whole project when left out), read from the file itself with no decoder, so Draco and meshopt files report too. Then a one-line verdict on what a website or a Shopify listing judges a model on, against `target`: `site` (the site budget: 4 MB of assets, 200,000 triangles, 2048 px textures by area) or `shopify` (a GLB of about 4 MB with textures at most 2048 px on a side). `shrink` rewrites one .glb or .gltf smaller, without its textures or with each capped at a size (WebP), decimated to about a triangle count (welded or not), or without nodes named in `drop`, and replies with before and after (a USD file is not shrunk: convert it to GLB first); a failing file gets a Fix line when something here would help, mostly a shrink call: save a look first (`look` `save`), shrink, point the page at the new file, then `look` `compare`.",
      inputSchema: { type: "object", properties: {
        cwd: CWD,
        path: { type: "string", description: "A .glb, .gltf or USD file, or a folder to report every one under, relative to cwd." },
        target: { type: "string", enum: ["site", "shopify"], description: "What to judge the files against (site by default)." },
        shrink: { type: "object", properties: { textures: { anyOf: [{ const: !1 }, { type: "number" }] }, triangles: { type: "number" }, drop: { type: "array", items: { type: "string" } }, out: { type: "string" } }, description: "Rewrite the file smaller: textures false drops them all (geometry only), a number caps each texture's longer side at that many pixels (WebP); triangles decimates the whole file to about that many (meshoptimizer, sloppy where the mesh's triangles share no vertex; lossy, so compare a look after); drop removes the nodes with those names and their children (a fence, a plinth); out is the new file (<name>-opt.glb by default). Replies with before and after." }
      }, required: ["cwd"] }
    },
    {
      name: "model_run",
      description: "Runs JavaScript against the modelling scene: a three.js scene this server keeps between calls, apart from any page, for building a model in code as in Blender, then saving it as a .glb the page loads. The code is an async function body with THREE, BufferGeometryUtils (mergeGeometries, mergeVertices), scene, geo (Manifold, started: geo.Manifold, geo.CrossSection, geo.toGeometry(manifold), geo.toManifold(geometry), geo.boolean(op, a, ...b)), scatter, find(name), stats(target) (vertices, triangles, bounds, closed, volume, genus per mesh), load(path) (a .glb, .obj or .fbx from the project, an asset_search pick included, added to the scene and returned), save(path, object = scene) (a GLB under cwd; replies with its size and the line that loads it) and clear() in scope, and returns what it returns, as JSON, with up to 5 lines it logged. What it adds to scene stays for the next call and is saved to paprika3d/model/scene.glb after each run that changed it, so a restart loads it back; variables (a Manifold) do not last between calls. Manifold works in metres with Z up and angles in degrees; three is Y up. Name every object you make: model_look lists them by name. Search `asset_search` first for a character, vehicle, building, plant or prop; build here what no search finds or the design makes by rule, saying why in `searched`.",
      inputSchema: { type: "object", properties: {
        cwd: CWD,
        code: { type: "string", description: 'An async function body, e.g. `const { Manifold, toGeometry } = geo; const m = Manifold.cube([1, 1, 1], true).subtract(Manifold.sphere(0.65, 48)); const mesh = new THREE.Mesh(toGeometry(m), new THREE.MeshStandardMaterial({ color: 0xb08050 })); mesh.name = "block"; scene.add(mesh); return stats(mesh)`.' },
        file: { type: "string", description: "In place of `code`: a .js file under cwd holding such a body, run as it is now (e.g. tools/build-tree.js)." },
        searched: { type: "string", description: 'Optional: why this is built in code ("by design: terrain"), logged for the critic.' }
      }, required: ["cwd"] }
    },
    {
      name: "model_look",
      description: "Shows the modelling scene that `model_run` builds: one picture of it (or of `object`) from the front, right and top (orthographic, so sizes read true against the grid) and a three-quarter view, under a neutral studio light with a ground grid whose step it states, and one line per object: name, type, place, turn and scale, material (colour, roughness, metalness) and, for a mesh, triangles, size, whether it is closed, its volume and genus. With `object`, that object in full; with `cameras`, those views instead of the four.",
      inputSchema: { type: "object", properties: {
        cwd: CWD,
        object: { type: "string", description: "The name of an object in the modelling scene: frame the picture to it and list it in full." },
        cameras: { type: "array", maxItems: 9, description: "Up to 9 views in place of the four, each { label, position, lookAt } in the scene's metres (lookAt defaults to the middle of what is framed).", items: { type: "object", properties: { position: { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }, lookAt: { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }, label: { type: "string" } }, required: ["position", "label"] } },
        size: { type: "number", minimum: 256, maximum: 1568, description: "The picture's side in pixels (1024 by default, at most 1568)." }
      }, required: ["cwd"] }
    },
    {
      name: "unity_export",
      description: "Writes the open page's three.js scene, at the frame it is on, as a Unity 6 project: the GLB (three's GLTFExporter: meshes, hierarchy, names, PBR materials and textures, lights, animations, skins, instancing, the camera), glTFast as its importer, an editor script that builds the Unity scene from it on the first open (hidden objects, background, fog, ambient light), GameState.cs from __game.observe(), and PORTING.md: what does not carry over (custom shaders, sprites, compressed and canvas textures, environment maps; named in the reply) and what to port by hand (game loop, input, physics, UI, sound). Gameplay code is not converted. The GLB is loaded back in the page and counted; Unity is not run.",
      inputSchema: { type: "object", properties: {
        out: { type: "string", description: "The Unity project's folder, relative to the open project's folder (paprika3d/unity/<Name> by default); exporting again replaces the GLB and scripts and keeps the rest." },
        name: { type: "string", description: "The Unity asset folder and scene name (describe().name, or the project folder's, by default)." }
      } }
    },
    {
      name: "invariants",
      description: "Runs built-in checks any game must pass, no contract needed: the window.__game convention, plain-JSON observe(), setState round-trip, inputs change the state, no console errors, and the same inputs give the same state twice. Call it once the game opens and after any change to the game's state handling.",
      inputSchema: { type: "object", properties: {} }
    },
    {
      name: "test",
      description: "Reruns every check saved with `interact` `save` (game-tests.json) on the open page, each from a fresh reload at frame 0, one line each: `✓ pickup` or `✗ jump: player.y 1.4, expected ≥ 2`, each sent as progress when it finishes; a cancel, or the call's limit near, stops it between checks with the ones that ran. Use it after an edit that could break earlier features.",
      inputSchema: { type: "object", properties: { only: { type: "array", items: { type: "string" }, description: 'The names of the saved checks to run alone, e.g. ["pickup"]; all of them by default.' } } }
    },
    {
      name: "reference",
      description: "Reads a reference picture the page should match (a photo, artwork, mockup or screenshot in the project, e.g. refs/01.jpg) at full resolution, in one call and with no page open: `crop` [left, top, right, bottom] in the picture's pixels, enlarged up to 4× to fit 1280 px, with `grid` lines every N px labelled in the picture's own pixel coordinates (positions read off it go straight into the next call or the scene), and `sample` points, each answered as #rrggbb. With the page open, `compare: true` puts the picture, the page's look (from `camera` when given) and a difference picture side by side and says what share of pixels differ, overall and in a grid of regions (`cells` per side, 4 by default), with each `sample` point's colour on both, or that the canvas aspect is not the picture's. Use it to read a picture the page should match and to check the page against it.",
      inputSchema: {
        type: "object",
        properties: {
          cwd: CWD,
          file: { type: "string", description: "The picture's path, relative to cwd, or the name of a baseline saved with look { save } (compare the page with its earlier look)." },
          crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "[left, top, right, bottom] in the picture's pixels ([x, y, width, height] is read as such when right < left or bottom < top), trimmed to the picture; the whole picture when left out. With compare: that region of the picture and the same region of the page, enlarged side by side with their differences." },
          grid: { type: "number", description: "Gridline spacing in the picture's pixels (100 on a whole picture, 10 to 50 on a crop); none when left out." },
          sample: { type: "array", maxItems: 32, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Points [x, y] in the picture's pixels whose colour to return (the mean of 5 × 5 pixels); with compare, the page's colour at the same point too." },
          cells: { type: "number", minimum: 2, maximum: 16, description: "Regions per side for compare's differing-share grid (4 by default)." },
          compare: { type: "boolean", description: "Put the open page's look beside the picture with their differences; needs `open` first, and a canvas with the picture's aspect for the pixel comparison." },
          camera: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } } }, required: ["position"] }], description: "For compare: the page's look from this position (looking at lookAt) or from a camera by name, as `look`'s camera; left out, the picture's entry in refs/cameras.json when there is one, else the page's own camera." }
        },
        required: ["cwd", "file"]
      }
    },
    {
      name: "asset_search",
      description: "Searches the hosted paprika3d asset library over the network (assets.keeno.dev) for a ready-made model (" + MODELS + ", CC BY or CC0, as GLB and some as USD), PBR texture or HDRI sky, and puts the one you pick in the project with its loading code. A search answers one numbered line per hit (id, name, size, licence, preview image, and for CC BY models the author and source page when available) and a contact sheet: the hits' thumbnails in one row, numbered as the lines are. `pick` an id from it (or its start, when no other hit shown in this project starts so) to download the file into assets/ (public/assets/ with vite) and get the code that loads it, a model at real size (or `height` units tall) and credited in CREDITS.md. `not` lists ids that missed, which the library learns from, and searches again without them; `more` searches the same query again for the next hits. `image` (a picture in the project, with `crop` to cut one thing out of it) ranks models by how alike they look, for the thing a reference picture shows that words miss. Search it before building any character, creature, vehicle, building, prop, surface texture or sky in code (paprika-make's picking round). Detailed models (scans, PBR packs) rank above blocky low-poly and voxel kits unless the query or `style` asks for low-poly, flat-shaded or voxel. The library logs model searches, picks and rejections with the agent's name.",
      inputSchema: { type: "object", properties: {
        cwd: CWD,
        query: { type: "string", description: 'What you need, e.g. "wooden barrel", "mossy cobblestone", "sunset sky".' },
        kind: { type: "string", enum: ["model", "texture", "hdri", "sprite"], description: "model by default. sprite searches 2D sprite sheets in a local asset pack manifest." },
        slot: { type: "string", description: 'Local asset pack logical slot ID or prefix/wildcard (e.g. "hero.primary", "board.*").' },
        style: { type: "string", enum: ["stylized", "realistic", "low-poly", "sci-fi", "scanned", "toon", "voxel"], description: "Models only. low-poly or voxel (or those words in the query) puts the blocky kits first; otherwise they rank last. Left out, the project's LOOK.md Assets line sets it, and maxTris, when it names them." },
        type: { type: "string", enum: ["character-humanoid", "creature-animal", "container", "decoration", "prop", "vehicle", "sci-fi-tech", "food", "weapon", "interior-furniture", "building", "architecture-part", "clothing-accessory", "foliage-plant", "tree", "rock-terrain", "environment-scene", "tool", "electronics", "sign-ui"], description: "Models only." },
        maxTris: { type: "integer" },
        animated: { type: "boolean", description: "Models only: true for models with animation clips." },
        rigged: { type: "boolean", description: "Models only: true for models with a skeleton, which a character that must sit, hold something or move its limbs needs. A hit's line says rigged or animated; one that says neither is a static mesh whose pose cannot change." },
        not: { type: "array", items: { type: "string" }, description: "Ids from the last search to reject." },
        more: { type: "boolean", description: "With the same query: the next hits, past every one it has shown, none of them rejected." },
        image: { type: "string", description: "Models only: a picture under cwd (refs/01.jpg) or a look baseline's name, to rank models by how alike they look to it (with query, by both); the reply shows the image searched with." },
        crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "With image: [left, top, right, bottom] in the picture's pixels, as `reference` reads them: the one thing to find, cut out of the scene." },
        sheet: { type: "boolean", description: "false leaves out the contact sheet, the picture of the shown hits' thumbnails in one row, numbered as the lines are (on by default)." },
        save: { type: "string", description: "Also save the contact sheet to this .jpg under cwd." },
        pick: { type: "string", description: "An id to download, or the start of one that no other hit shown in this project (in any session) starts with." },
        height: { type: "number", description: "With pick: scale a model to this many units tall." },
        textures: { type: "boolean", description: "With pick: false saves a model's geometry only, every texture dropped (for a model you colour or texture yourself)." },
        snippet: { type: "string", enum: ["r3f"], description: 'With a GLB model pick: "r3f" returns a React Three Fiber JSX loader component instead of plain three.js.' },
        format: { type: "string", enum: ["glb", "usd"], description: "Models only. In a search, only models with a file of this format; with pick, the file to download: a model with both is saved as its GLB unless this is usd, and one with only a USD file (.usdz) as that, loaded with three's USDLoader (r183 or later)." },
        model: { type: "string", description: 'Optional: your own model name, e.g. "claude-opus-5-5", sent with library searches and picks, so the library can learn which agents its picks suit; nothing else about the session.' }
      }, required: ["cwd"] }
    },
    {
      name: "sheet",
      description: "Picture sheets and generated assets for paprika-make. `check: true` names configured providers (never key values), project jobs and brief gaps. Without a provider, compose a free sheet in Chrome. With a provider and prompt, make a look board or start a concept/reference art, turnaround, texture or image-to-GLB job, billed to the person's key. Scenario, fal, Gemini (Nano Banana 3) and OpenAI (GPT Image 2) can generate pictures without references. Gemini and OpenAI need API keys, not subscription sign-ins. Use only approved references, never refs/study/. Details: paprika3d://skills/paprika-make/sheets.md.",
      inputSchema: { type: "object", properties: {
        cwd: CWD,
        check: { type: "boolean", description: "Name the keys found, the recommendations, the jobs and, for a project with a brief, what the brief and its sheets lack (read from the project's files); nothing is made or sent." },
        remember: { type: "string", enum: ["yes", "ask"], description: `"yes" keeps the person's yes to picture sheets across projects; "ask" forgets it.` },
        pictures: { type: "array", maxItems: 12, items: { type: "object", properties: { file: { type: "string" }, crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4 }, label: { type: "string" } }, required: ["file"] }, description: "Local pictures under cwd, each with an optional crop [left, top, right, bottom] and label (e.g. style or subject); 3D uses the first picture only." },
        palette: { type: "array", maxItems: 12, items: { anyOf: [{ type: "string" }, { type: "object", properties: { hex: { type: "string" }, label: { type: "string" } }, required: ["hex"] }] }, description: "#rrggbb swatches, each with an optional name." },
        notes: { type: "string", description: "One line under the free sheet." },
        title: { type: "string" },
        out: { type: "string", description: "The free sheet's .png or .jpg under cwd." },
        provider: { type: "string", description: 'A provider `check` found, or "auto".' },
        kind: { type: "string", enum: ["look", "board", "turnaround", "concept", "texture", "model"], description: "look is free; board and turnaround save under refs/sheets, concept under refs/generated, texture and model under assets/generated." },
        prompt: { type: "string", description: "With a provider: what to make." },
        name: { type: "string", description: "With a provider: the file's name." },
        rig: { type: "boolean", description: "With kind model and a provider that rigs (meshy): once the model lands, bind a skeleton to it and add walk and run clips (<name>-rigged.glb, <name>-walk.glb, <name>-run.glb), for a humanoid character." },
        height: { type: "number", description: "With rig: the character's height in metres, 1.7 by default." },
        seed: { type: "integer", minimum: 0, maximum: 4294967295, description: "Optional repeatable seed for fal; not all models honor it." },
        model: { type: "string", description: "With a provider: a model compatible with the default endpoint's input and output." }
      }, required: ["cwd"] }
    },
    {
      name: "publish",
      description: "Publishes at https://<slug>.paprika3d.app (public; preview, invite-only), only when asked; never for another host. Never read or print ~/.config/paprika3d/credentials.json.",
      inputSchema: { type: "object", properties: {
        cwd: CWD,
        slug: { type: "string", description: "Subdomain (default: project)." },
        model: { type: "string", description: "Your model." },
        rotate: { type: "boolean", description: "Rotate key only." },
        playtest: { type: "boolean", description: "Also a 7-day link with Feedback button." },
        feedback: { type: "boolean", description: "Read feedback only." },
        email: { type: "string", description: "Request invite." }
      }, required: ["cwd"] }
    }
  ], GAME = { type: "string", description: 'The name the game was opened under with the `open` tool, to act on ("main" by default; a subagent uses its own).' };
  for (let t of TOOLS)
    if (!["contract", "asset_search", "model_audit", "model_run", "model_look", "sheet", "publish"].includes(t.name))
      t.inputSchema.properties.game = GAME;
  READ_ONLY = ["observe", "model_look"], CLOSED_WORLD = ["contract", "model_audit"];
  for (let t of TOOLS)
    t.annotations = { readOnlyHint: READ_ONLY.includes(t.name), openWorldHint: !CLOSED_WORLD.includes(t.name) };
  HIDDEN = [...CONTRACT ? [] : ["contract", "check"], ...LEAN ? [] : ["invariants"], ...enterpriseHiddenTools()], LOOP_NOTES = CONTRACT ? { open: " When cwd holds a game contract, the initial open includes a contract check; reopening the same project skips it.", perf: " With optimize, it ends with the final `check` of the whole contract." } : {}, LISTED = TOOLS.filter((t) => !HIDDEN.includes(t.name)).map((t) => LOOP_NOTES[t.name] ? { ...t, description: t.description + LOOP_NOTES[t.name] } : t);
  if (PUBLISHED && !HIDDEN.includes(REPORT_TOOL.name))
    LISTED.push(REPORT_TOOL);
  COMPACT = process.env.PAPRIKA3D_TOOLS === "core", GROUPS = {
    tune: { tools: ["feel", "perf"], for: "how the controls feel in numbers, and frame time, draw calls and triangles against a budget" },
    models: { tools: ["model_audit", "model_run", "model_look"], for: "a GLB's size and triangles, and building a model in code and looking at it" },
    assets: { tools: ["reference", "asset_search", "sheet"], for: "reading reference pictures, the library of free models, textures and skies, picture sheets and generated models" },
    export: { tools: ["unity_export"], for: "the scene as a Unity project" }
  }, shown = /* @__PURE__ */ new Set, MORE_TOOL = {
    name: "more_tools",
    title: "More tools",
    description: `This list holds the paprika3d tools every page needs; the others come in groups, and \`group\` adds one to the list: ${Object.entries(GROUPS).map(([k, g]) => `${k} (${g.tools.join(", ")}: ${g.for})`).join("; ")}.`,
    inputSchema: { type: "object", properties: { group: { type: "string", enum: Object.keys(GROUPS), description: "The group to add to the tool list." } }, required: ["group"] },
    annotations: { readOnlyHint: !0, openWorldHint: !1 }
  }, INSTRUCTIONS = "Use these `paprika` tools instead of Playwright or Chrome DevTools to run, see, test, play or profile any three.js, React Three Fiber or WebGL page in Chrome or Firefox (game, viewer, configurator, simulation, shader demo). Workflow: `open` once (headless Chrome by default on a paused, seeded clock; later tools reload after edits), then `look` for the picture, `Never visible:` objects, and `Lighting:`/`Surfaces:` faults, then `interact` to play inputs frame by frame and `save` checks, then `test` after edits. For a full build, use the `paprika-make` MCP prompt or read `paprika3d://skills/threejs-game/SKILL.md` and other `paprika3d://skills/` resources before writing shaders or geometry. Other tools: `observe` for state, `eval` to run code in the page, `feel` for reaction timing, `perf` against a budget, `model_audit` to check or shrink GLBs, `model_run` and `model_look` to build a model in code (three and Manifold) and save a .glb, `unity_export` for a Unity project, `asset_search` for ready-made models (" + MODELS + ", CC BY or CC0), PBR textures or HDRI skies. Before building a character, creature, vehicle, building, prop, surface texture or sky in code, search `asset_search` for it, as paprika-make's picking round does (https://github.com/Keeno-Corp/paprika3d/blob/main/skills/paprika-make/sheets.md#the-picking-round): `pick` a close hit (writes loading code and CREDITS.md) and build in code only what no search finds. Calls on the same game run one at a time (later calls wait and report how long); calls on other games (`open`'s `game` name) run beside it.", SKILLS = resolve4(import.meta.dirname, "../skills"), SKILLS_PACK = resolve4(import.meta.dirname, "../skills.tar.gz");
  MAKE = {
    name: "paprika-make",
    title: "Make a three.js page",
    description: "Builds a new three.js, React Three Fiber or WebGL page with the paprika3d tools: a short brief first, then the build start to finish.",
    arguments: [{ name: "request", description: "What to build, in the person's words.", required: !0 }]
  }, MIME = {
    md: "text/markdown",
    html: "text/html",
    ts: "text/typescript",
    tsx: "text/typescript",
    jpg: "image/jpeg",
    jpeg: "image/jpeg",
    png: "image/png",
    webp: "image/webp"
  }, BINARY_SKILL_EXT = /* @__PURE__ */ new Set(["jpg", "jpeg", "png", "webp"]);
});

import { randomBytes as randomBytes2 } from "node:crypto";
import { lstat as lstat2, mkdir as mkdir2, rename as rename2, rm as rm2, writeFile as writeFile2 } from "node:fs/promises";
import { homedir as homedir3 } from "node:os";
import { join as join7 } from "node:path";
import { isOff as isOff2, locked as locked3, postStatus as postStatus2, readOwn as readOwn2 } from "./usage.js";
async function location2(create) {
  let root = join7(homedir3(), ".paprika3d"), dir = join7(root, "usage");
  for (let path of [root, dir]) {
    if (create)
      await mkdir2(path, { mode: 448 }).catch((e) => {
        if (e.code !== "EEXIST")
          throw e;
      });
    let s = await lstat2(path).catch((e) => {
      if (e.code !== "ENOENT")
        throw e;
    });
    if (!s && !create)
      return;
    if (!s?.isDirectory() || process.getuid && (s.uid !== process.getuid() || s.mode & (path === dir ? 63 : 18)))
      throw Error("unsafe usage directory");
  }
  return dir;
}
async function readChoice2(dir) {
  if (!dir)
    return blank2("basic");
  let file = join7(dir, "v1.json"), value = await readOwn2(file, 1024);
  if (value === void 0)
    return blank2("basic");
  let stat = await lstat2(file);
  if (!value || !stat.isFile() || stat.nlink !== 1 || stat.ino !== value.ino || process.getuid && (stat.uid !== process.getuid() || stat.mode & 63))
    throw Error("unsafe usage preference");
  let c = JSON.parse(value.text);
  if (!c || !["off", "basic", "diagnostics"].includes(c.mode) || ![c.first, c.day].every((v) => typeof v === "string" && (!v || /^\d{4}-\d\d-\d\d$/.test(v))) || ![c.token, c.generation].every((v) => typeof v === "string" && (!v || /^[0-9a-f]{32}$/.test(v))) || c.mode === "diagnostics" && !c.generation || !!c.day !== !!c.token || c.counts !== void 0 && !validCounts2(c.counts))
    throw Error("invalid usage preference");
  return c;
}
async function update2(change) {
  let dir = await location2(!0);
  if (!dir)
    return null;
  return locked3(dir, async (own) => {
    let current = await readChoice2(dir), next = change(current);
    if (!next || current === next)
      return next;
    let temp = join7(dir, "." + random2());
    await writeFile2(temp, JSON.stringify(next), { mode: 384, flag: "wx" });
    try {
      if (!await own())
        return null;
      return await rename2(temp, join7(dir, "v1.json")), next;
    } finally {
      await rm2(temp, { force: !0 });
    }
  }, null);
}
function startUsage(client) {
  if (!allowed2() || /^(smoke|probe|mcpwatch|asset-check|temple|paprika3d-install-matrix)/i.test(client))
    return;
  let stopped = !1, busy = !1, dirty = !1, sentTool = !1, posts = 0, day = dateUTC(), flags = empty(), pendingCounts = emptyCounts(), timer, diagnostics = !1, initial = location2(!1).then(readChoice2).then((c) => (stopped = c.mode === "off", diagnostics = c.mode === "diagnostics", c)).catch(() => (stopped = !0, null));
  function schedule() {
    if (busy || stopped || !dirty || posts >= 32)
      return;
    if (flags.tried && !sentTool)
      clearTimeout(timer), timer = void 0, flush();
    else
      timer ??= setTimeout(() => {
        timer = void 0, flush();
      }, 1000).unref();
  }
  async function flush() {
    let forDay = day;
    busy = !0, dirty = !1;
    try {
      let started = await initial;
      if (!started || stopped || !allowed2() || forDay !== day || day !== dateUTC())
        return;
      let delta = pendingCounts.slice(), hasDelta = delta.some((n) => n > 0), current = await update2((c) => {
        if (c.generation !== started.generation || c.mode !== started.mode || c.mode === "off")
          return null;
        let sameDay = c.day === day;
        if (sameDay && !hasDelta && (c.first || !flags.tried))
          return c;
        let base = sameDay && c.counts ? c.counts : emptyCounts(), counts = hasDelta ? base.map((n, i) => clampCalls(n + delta[i])) : sameDay ? c.counts : void 0;
        return {
          ...c,
          day,
          token: sameDay ? c.token : random2(),
          first: c.first || (flags.tried ? day : ""),
          ...counts ? { counts } : { counts: void 0 }
        };
      });
      if (!current) {
        stopped = !0;
        return;
      }
      if (hasDelta)
        for (let i = 0;i < tools.length; i++)
          pendingCounts[i] = Math.max(0, pendingCounts[i] - delta[i]);
      if (!allowed2() || forDay !== day || day !== dateUTC())
        return;
      if (flags.tried && !current.first) {
        dirty = !0;
        return;
      }
      let payload = snapshot2(flags, current, client);
      if (!validSummary(payload, day))
        return;
      sentTool ||= !!flags.tried, posts++, await postStatus2("/usage/v1", JSON.stringify(payload));
    } catch {
      stopped = !0;
    } finally {
      busy = !1, schedule();
    }
  }
  return {
    get active() {
      return !stopped && allowed2();
    },
    get diagnostics() {
      return diagnostics && !stopped;
    },
    add(at, patch) {
      if (stopped || !allowed2() || at !== dateUTC())
        return;
      if (at !== day)
        day = at, flags = empty(), pendingCounts = emptyCounts(), posts = 0, sentTool = !1, dirty = !1;
      for (let key of Object.keys(masks)) {
        if (key === "details" && !diagnostics)
          continue;
        let next = flags[key] | (patch[key] ?? 0);
        if (next !== flags[key])
          flags[key] = next, dirty = !0;
      }
      if (patch.tried) {
        for (let i = 0;i < tools.length; i++)
          if (patch.tried & 1 << i)
            pendingCounts[i] = clampCalls(pendingCounts[i] + 1), dirty = !0;
      }
      schedule();
    },
    async listed() {
      if (await initial, diagnostics)
        this.add(dateUTC(), { details: detailBit("listed") });
    }
  };
}
var rollout2, release2 = "0.9.1", host2 = "https://paprika3d-telemetry.paprika3d.workers.dev", allowed2 = () => rollout2 && !isOff2() && !!host2 && !0 && version.test(release2), blank2 = (mode) => ({ mode, generation: "", first: "", day: "", token: "" }), clampCalls = (n) => Math.min(MAX_DAILY_CALLS, Math.max(0, Math.trunc(n))), validCounts2 = (v) => Array.isArray(v) && v.length === tools.length && v.every((n) => typeof n === "number" && Number.isInteger(n) && n >= 0 && n <= MAX_DAILY_CALLS), random2 = () => randomBytes2(16).toString("hex"), snapshot2 = (f, c, client) => {
  let { details, ...ordinary } = f, counts = c.counts?.some((n) => n > 0) ? c.counts : void 0, tried = ordinary.tried;
  if (counts) {
    for (let i = 0;i < tools.length; i++)
      if (counts[i] > 0)
        tried |= 1 << i;
  }
  return {
    v: 1,
    day: c.day,
    token: c.token,
    first: !!tried && c.day === c.first,
    release: release2,
    client: family(client),
    ...ordinary,
    tried,
    ...counts && { counts },
    ...c.mode === "diagnostics" && { details }
  };
};
var init_usage_consent2 = __esm(() => {
  init_enterprise();
  init_public_usage();
  rollout2 = !isStrict();
});

import { installed } from "./usage.js";
async function* lines(stream) {
  let dec = /* @__PURE__ */ new TextDecoder, buf = "";
  for await (let chunk of stream) {
    buf += dec.decode(chunk, { stream: !0 });
    let nl;
    while ((nl = buf.indexOf(`
`)) >= 0)
      yield buf.slice(0, nl), buf = buf.slice(nl + 1);
  }
  if (buf)
    yield buf;
}
async function serve() {
  let inFlight = /* @__PURE__ */ new Map, send = (msg) => {
    process.stdout.write(JSON.stringify(msg) + `
`);
  }, emitListChanged = () => send({ jsonrpc: "2.0", method: "notifications/tools/list_changed" }), client = "unknown", usage, runtimePromise, loadRuntime = () => runtimePromise ??= import("./server.js").then((rt) => (rt.setSession({ client, usage, listChanged: emitListChanged, shown }), rt)), stopping, stop = () => stopping ??= (async () => {
    if (runtimePromise)
      await (await runtimePromise).stopRuntime();
    return process.exit(0);
  })();
  process.on("SIGTERM", stop), process.on("SIGINT", stop), setTimeout(() => {
    if (!stopping && !runtimePromise)
      loadRuntime().then((rt) => rt.reapChromes()).catch(() => {});
  }, 2000).unref();
  for await (let line of lines(process.stdin)) {
    if (stopping)
      break;
    if (!line.trim())
      continue;
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } });
      continue;
    }
    if (msg?.method === "notifications/cancelled") {
      let r = inFlight.get(msg.params?.requestId);
      if (r)
        r.cancelled = !0, r.abort?.();
    }
    if (msg?.id === void 0 || msg.id === null || typeof msg.method !== "string")
      continue;
    let method = msg.method, params = msg.params, token = params?._meta?.progressToken, ctx = {
      cancelled: !1,
      progress: token === void 0 ? void 0 : (progress, total, message) => send({ jsonrpc: "2.0", method: "notifications/progress", params: { progressToken: token, progress, total, message } })
    };
    inFlight.set(msg.id, ctx), (async () => {
      switch (method) {
        case "initialize":
          if (client = [params?.clientInfo?.name, params?.clientInfo?.version].filter(Boolean).join("/") || client, installed(client), usage ??= startUsage(client), runtimePromise)
            (await runtimePromise).setSession({ client, usage, listChanged: emitListChanged, shown });
          return { protocolVersion: params?.protocolVersion ?? "2025-06-18", capabilities: { tools: COMPACT ? { listChanged: !0 } : {}, prompts: {}, resources: {} }, serverInfo: { name: "paprika3d", title: "paprika3d", version: "0.9.1" }, instructions: INSTRUCTIONS };
        case "ping":
          return {};
        case "tools/list":
          return usage?.listed(), { tools: listed() };
        case "prompts/list":
          return { prompts: [MAKE] };
        case "prompts/get":
          return getPrompt(params);
        case "resources/list":
          return { resources: skillFiles().map((f) => ({ uri: SKILL_URI + f, name: f, mimeType: mime(f) })) };
        case "resources/templates/list":
          return { resourceTemplates: [] };
        case "resources/read":
          return skillResource(params?.uri);
        case "tools/call": {
          let rt = await loadRuntime();
          return rt.setSession({ client, usage, listChanged: emitListChanged, shown }), rt.runMcpToolCall(ctx, params, line, send, msg.id);
        }
        default:
          throw { code: -32601, message: `method not found: ${method}` };
      }
    })().finally(() => inFlight.delete(msg.id)).then((result) => {
      if (method !== "tools/call")
        send({ jsonrpc: "2.0", id: msg.id, result });
    }, (err) => {
      if (method === "tools/call")
        return;
      if (!err?.code)
        log(`${method}: ${err?.stack ?? err}`);
      send({ jsonrpc: "2.0", id: msg.id, error: err?.code ? err : { code: -32603, message: String(err?.message ?? err) } });
    });
  }
  await stop();
}
var log = (s) => console.error(`paprika3d: ${s}`);
var init_mcp_serve = __esm(() => {
  init_mcp_meta();
  init_usage_consent2();
});

var exports_tested_with = {};
__export(exports_tested_with, {
  testedWith: () => testedWith
});
function testedWith(env, json) {
  return env.PAPRIKA3D_TESTED_WITH === "1" && !json && !env.CLAUDECODE ? `

${"Tested with paprika3d · https://paprika3d.com"}` : "";
}

var exports_run = {};
var init_run = __esm(() => {
  throw Error("../bench/run.ts is not in the stable build");
});

import { spawn } from "node:child_process";
import { createWriteStream } from "node:fs";
import { basename } from "node:path";
function isRateLimitError(text) {
  if (!text)
    return !1;
  return RATE_LIMIT_RE.test(text);
}
function isNonRetryableUsageLimit(text) {
  if (!text)
    return !1;
  return NON_RETRYABLE_LIMIT_RE.test(text);
}
function computeRateLimitBackoffMs(attempt, baseMs = 2000, maxMs = 60000, rng = Math.random) {
  let safeBase = Number.isFinite(baseMs) && baseMs > 0 ? baseMs : 0, safeMax = Number.isFinite(maxMs) && maxMs > 0 ? maxMs : 0;
  if (safeBase === 0 || safeMax === 0)
    return 0;
  let safeAttempt = Number.isFinite(attempt) && attempt > 0 ? Math.min(30, Math.floor(attempt)) : 0, exp = Math.min(safeMax, safeBase * 2 ** safeAttempt), rawRand = rng(), r = Number.isFinite(rawRand) ? Math.min(1, Math.max(0, rawRand)) : 0.5, half = exp * 0.5;
  return Math.round(Math.min(safeMax, half + r * (exp - half)));
}
function splitCommandLine(command) {
  let tokens = [], cur = "", quote = null, hasToken = !1;
  for (let i = 0;i < command.length; i++) {
    let ch = command[i];
    if (quote) {
      if (ch === quote)
        quote = null;
      else if (quote === '"' && ch === "\\" && i + 1 < command.length)
        cur += command[++i];
      else
        cur += ch;
      hasToken = !0;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch, hasToken = !0;
      continue;
    }
    if (/\s/.test(ch)) {
      if (hasToken)
        tokens.push(cur), cur = "", hasToken = !1;
      continue;
    }
    if (ch === "\\" && i + 1 < command.length) {
      cur += command[++i], hasToken = !0;
      continue;
    }
    cur += ch, hasToken = !0;
  }
  if (hasToken)
    tokens.push(cur);
  return tokens;
}
function finiteCostOrUnknown(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : "unknown";
}
function sumClaudeUsage(usage) {
  let inputTokens = 0, outputTokens = 0, cacheReadTokens = 0, cacheCreationTokens = 0;
  if (usage && typeof usage === "object")
    for (let u of Object.values(usage)) {
      if (!u || typeof u !== "object")
        continue;
      inputTokens += Number(u.inputTokens ?? 0) || 0, outputTokens += Number(u.outputTokens ?? 0) || 0, cacheReadTokens += Number(u.cacheReadInputTokens ?? 0) || 0, cacheCreationTokens += Number(u.cacheCreationInputTokens ?? 0) || 0;
    }
  return {
    tokens: inputTokens + outputTokens + cacheReadTokens + cacheCreationTokens,
    inputTokens,
    outputTokens,
    cacheReadTokens
  };
}
function sumAgyUsage(usage) {
  if (!usage || typeof usage !== "object")
    return { tokens: 0, inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, thinkingTokens: 0 };
  let inputTokens = Number(usage.input_tokens ?? 0) || 0, outputTokens = Number(usage.output_tokens ?? 0) || 0, thinkingTokens = Number(usage.thinking_tokens ?? 0) || 0, cacheReadTokens = Number(usage.cache_read_tokens ?? 0) || 0;
  return {
    tokens: inputTokens + outputTokens + thinkingTokens + cacheReadTokens,
    inputTokens,
    outputTokens,
    cacheReadTokens,
    thinkingTokens
  };
}
function parseJsonLines(raw) {
  let out = [];
  for (let line of raw.split(`
`)) {
    let trimmed = line.trim();
    if (!trimmed)
      continue;
    try {
      out.push(JSON.parse(trimmed));
    } catch {}
  }
  return out;
}
function createCustomAdapter(opts = {}) {
  return {
    kind: "custom",
    capabilities: {
      streamingJson: !1,
      supportsResume: opts.supportsResume ?? !1,
      reportsCostUsd: opts.reportsCostUsd ?? !1,
      supportsMaxTurns: !1,
      supportsReadOnly: !1,
      supportsSystemPromptFile: !1
    },
    buildCommand(req) {
      let rawTemplate = req.commandTemplate ?? req.command ?? opts.commandTemplate, tokens = Array.isArray(rawTemplate) ? [...rawTemplate] : typeof rawTemplate === "string" && rawTemplate.trim() ? splitCommandLine(rawTemplate) : [];
      if (!tokens.length)
        throw Error("custom agent adapter requires commandTemplate or command");
      let vars = {
        "{{prompt}}": req.prompt,
        "{{cwd}}": req.cwd,
        "{{model}}": req.model ?? "",
        "{{systemPromptFile}}": req.systemPromptFile ?? "",
        "{{turns}}": req.turns !== void 0 ? String(req.turns) : "",
        "{{resume}}": req.resumeSessionId ?? ""
      }, promptUsed = !1, expanded = tokens.map((tok) => {
        let out = tok;
        if (out.includes("{{prompt}}"))
          promptUsed = !0;
        for (let [k, v] of Object.entries(vars))
          if (out.includes(k))
            out = out.replaceAll(k, v);
        return out;
      }), [bin, ...rest] = expanded, args = [...rest, ...req.extraArgs ?? [], ...promptUsed ? [] : [req.prompt]];
      return { bin, args };
    },
    parseOutput(raw, parseOpts) {
      let lastObj = parseJsonLines(raw).at(-1), stderr = parseOpts?.stderr ?? "", exitCode = parseOpts?.exitCode ?? null;
      if (lastObj && typeof lastObj === "object" && !Array.isArray(lastObj)) {
        let text = String(lastObj.text ?? lastObj.response ?? lastObj.result ?? "").trim() || raw.trim(), tokens = Number(lastObj.tokens ?? lastObj.usage?.tokens ?? Number(lastObj.usage?.input_tokens ?? 0) + Number(lastObj.usage?.output_tokens ?? 0)) || 0, costUsd = finiteCostOrUnknown(lastObj.costUsd ?? lastObj.cost_usd ?? lastObj.total_cost_usd ?? lastObj.usage?.costUsd), errText = String(lastObj.error ?? lastObj.rateLimitMessage ?? ""), rateLimited = Boolean(lastObj.rateLimited) || isRateLimitError(errText) || exitCode !== null && exitCode !== 0 && (isRateLimitError(stderr) || isRateLimitError(raw)), rateLimitMessage = rateLimited ? errText || stderr.trim() || "rate limit" : null;
        return {
          ok: lastObj.ok !== void 0 ? Boolean(lastObj.ok) && (exitCode === null || exitCode === 0) : !lastObj.error && (exitCode === null || exitCode === 0),
          kind: "custom",
          text,
          turns: Number(lastObj.turns ?? lastObj.num_turns ?? (text ? 1 : 0)) || 0,
          usage: { tokens, costUsd },
          tokens,
          costUsd,
          rateLimited,
          rateLimitMessage,
          sessionId: typeof lastObj.sessionId === "string" ? lastObj.sessionId : void 0,
          exitCode,
          stderr: parseOpts?.stderr
        };
      }
      let trimmed = raw.trim(), rateLimited = exitCode !== null && exitCode !== 0 && (isRateLimitError(stderr) || isRateLimitError(trimmed)) || isRateLimitError(stderr), rateLimitMessage = rateLimited ? stderr.trim() || trimmed || "rate limit" : null;
      return {
        ok: exitCode === null ? !rateLimited : exitCode === 0,
        kind: "custom",
        text: trimmed,
        turns: trimmed ? 1 : 0,
        usage: { tokens: 0, costUsd: "unknown" },
        tokens: 0,
        costUsd: "unknown",
        rateLimited,
        rateLimitMessage,
        exitCode,
        stderr: parseOpts?.stderr
      };
    },
    isRateLimited(raw) {
      return this.parseOutput(raw).rateLimited || isRateLimitError(raw);
    }
  };
}
function resolveAdapter(opts = {}) {
  if (opts.agent === "claude")
    return claudeAdapter;
  if (opts.agent === "codex")
    return codexAdapter;
  if (opts.agent === "agy")
    return agyAdapter;
  if (opts.agent === "custom")
    return createCustomAdapter({
      commandTemplate: opts.commandTemplate ?? opts.command ?? opts.claude,
      reportsCostUsd: opts.reportsCostUsd
    });
  if (opts.commandTemplate)
    return createCustomAdapter({
      commandTemplate: opts.commandTemplate,
      reportsCostUsd: opts.reportsCostUsd
    });
  let cmdStr = opts.command ?? opts.claude, bin = cmdStr?.trim() ? splitCommandLine(cmdStr)[0] : void 0;
  if (bin) {
    let base = basename(bin);
    if (/^agy(?:\.|$)/i.test(base) || base === "agy")
      return agyAdapter;
    if (/^codex(?:\.|$)/i.test(base) || base === "codex")
      return codexAdapter;
  }
  if (opts.model && /^gemini/i.test(opts.model))
    return agyAdapter;
  return claudeAdapter;
}
function runAdapterCommand(adapter, req, opts = {}) {
  let cmd = adapter.buildCommand(req), { CLAUDECODE: _c1, CLAUDE_CODE_ENTRYPOINT: _c2, ...baseEnv } = process.env, env = { ...baseEnv, ...cmd.env ?? {}, ...req.env ?? {} };
  return new Promise((resolve) => {
    let proc = spawn(cmd.bin, cmd.args, {
      cwd: req.cwd,
      env,
      stdio: ["ignore", "pipe", "pipe"]
    }), outStream = opts.streamFile ? createWriteStream(opts.streamFile) : null, rawStdout = "", lineBuf = "", stderr = "", settled = !1, exitCode = null, killTimer, terminate = () => {
      try {
        proc.kill("SIGTERM");
      } catch {}
      setTimeout(() => {
        try {
          proc.kill("SIGKILL");
        } catch {}
      }, 3000).unref();
    }, onAbort = () => terminate();
    if (opts.signal)
      if (opts.signal.aborted)
        terminate();
      else
        opts.signal.addEventListener("abort", onAbort, { once: !0 });
    if (req.timeoutMs && req.timeoutMs > 0)
      killTimer = setTimeout(terminate, req.timeoutMs);
    let finalize = () => {
      if (settled)
        return;
      if (settled = !0, killTimer)
        clearTimeout(killTimer);
      if (opts.signal)
        opts.signal.removeEventListener("abort", onAbort);
      if (lineBuf && opts.onStdoutLine)
        opts.onStdoutLine(lineBuf);
      outStream?.end(), resolve(adapter.parseOutput(rawStdout, { exitCode, stderr }));
    };
    proc.stdout.setEncoding("utf8").on("data", (chunk) => {
      if (rawStdout += chunk, outStream?.write(chunk), opts.onStdoutLine) {
        lineBuf += chunk;
        let parts = lineBuf.split(`
`);
        lineBuf = parts.pop();
        for (let line of parts)
          opts.onStdoutLine(line);
      }
    }), proc.stderr.on("data", (d) => {
      stderr += d.toString("utf8");
    }), proc.on("error", (err) => {
      stderr += (stderr ? `
` : "") + err.message, exitCode = exitCode ?? 1, finalize();
    }), proc.on("close", (code) => {
      exitCode = code, finalize();
    });
  });
}
var CODEX_MCP_ENV_VARS, RATE_LIMIT_RE, NON_RETRYABLE_LIMIT_RE, DEFAULT_CLAUDE_ALLOWED = "Bash,Edit,Write,Read,Glob,Grep,mcp__plugin_paprika3d_paprika__*,mcp__paprika3d__*", DEFAULT_CLAUDE_NO_PUBLISH = "mcp__plugin_paprika3d_paprika__publish,mcp__paprika3d__publish", DEFAULT_CLAUDE_JUDGE_DISALLOWED, claudeAdapter, codexAdapter, AGY_NO_PLUGIN_SETTINGS, agyAdapter;
var init_agent = __esm(() => {
  CODEX_MCP_ENV_VARS = [
    "PAPRIKA3D_CHROME",
    "PAPRIKA3D_CHROME_ARGS",
    "PAPRIKA3D_FIREFOX",
    "PAPRIKA3D_IMAGE_PROVIDER",
    "PAPRIKA3D_IMAGE_KEY",
    "FAL_KEY",
    "FAL_API_KEY",
    "SCENARIO_API_KEY",
    "SCENARIO_API_SECRET",
    "SCENARIO_PROJECT_ID",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "MESHY_API_KEY",
    "TRIPO_API_KEY",
    "PAPRIKA3D_ENTERPRISE",
    "PAPRIKA3D_ENTERPRISE_STRICT",
    "PAPRIKA3D_ALLOWED_HOSTS",
    "PAPRIKA3D_ASSET_API",
    "PAPRIKA3D_ASSET_MANIFEST",
    "PAPRIKA3D_ENTERPRISE_ALLOW_SHEET",
    "PAPRIKA3D_MAX_ASSET_USD",
    "PAPRIKA3D_ASSET_LEDGER_PATH",
    "PAPRIKA3D_ASSET_PRICE_USD",
    "PAPRIKA3D_CONTRACT_PATH",
    "PAPRIKA3D_PRIVATE",
    "PAPRIKA3D_THREE_DIR",
    "PAPRIKA3D_GPU",
    "PAPRIKA3D_RUNS_DIR",
    "DO_NOT_TRACK",
    "PAPRIKA3D_TELEMETRY"
  ], RATE_LIMIT_RE = /\b429\b|rate[\s_-]?limit|usage[\s_-]?limit|quota[\s_-]?exceeded|resource[\s_-]?exhausted|too\s+many\s+requests|throttl(?:ed|ing)|overloaded_error/i, NON_RETRYABLE_LIMIT_RE = /\b(?:weekly|daily|monthly|billing|spending|account)\s+limit\b|\busage_limit_reached\b/i;
  DEFAULT_CLAUDE_JUDGE_DISALLOWED = `Edit,Write,NotebookEdit,Bash,${DEFAULT_CLAUDE_NO_PUBLISH}`, claudeAdapter = {
    kind: "claude",
    capabilities: {
      streamingJson: !0,
      supportsResume: !0,
      reportsCostUsd: !0,
      supportsMaxTurns: !0,
      supportsReadOnly: !0,
      supportsSystemPromptFile: !0
    },
    buildCommand(req) {
      let parts = splitCommandLine(req.command ?? "claude"), bin = parts[0] ?? "claude", pre = parts.slice(1), allowed = req.allowedTools ?? (req.allowWeb ? `${DEFAULT_CLAUDE_ALLOWED},WebSearch,WebFetch` : DEFAULT_CLAUDE_ALLOWED), disallowed = req.disallowedTools ?? (req.readOnly ? DEFAULT_CLAUDE_JUDGE_DISALLOWED : DEFAULT_CLAUDE_NO_PUBLISH), args = [
        ...pre,
        "-p",
        req.prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        ...req.turns ? ["--max-turns", String(req.turns)] : [],
        "--permission-mode",
        "acceptEdits",
        "--allowedTools",
        allowed,
        ...req.systemPromptFile ? ["--append-system-prompt-file", req.systemPromptFile] : [],
        "--disallowedTools",
        disallowed,
        ...req.model ? ["--model", req.model] : [],
        ...req.settingsJson ? ["--settings", req.settingsJson] : [],
        ...req.plugin !== !1 && req.pluginDir ? ["--plugin-dir", req.pluginDir] : [],
        ...req.resumeSessionId ? ["--resume", req.resumeSessionId] : [],
        ...req.extraArgs ?? []
      ];
      return { bin, args };
    },
    parseOutput(raw, opts) {
      let msgs = parseJsonLines(raw), text = "", sessionId, result = null;
      for (let msg of msgs) {
        if (msg?.type === "system" && msg.subtype === "init" && typeof msg.session_id === "string")
          sessionId ??= msg.session_id;
        if (msg?.type === "assistant" && !msg.parent_tool_use_id && !msg.error) {
          let chunk = (msg.message?.content ?? []).filter((b) => b.type === "text").map((b) => String(b.text ?? "")).join(`
`);
          if (chunk)
            text = chunk;
        }
        if (msg?.type === "result") {
          if (result = msg, typeof msg.session_id === "string")
            sessionId ??= msg.session_id;
          if (!text && !msg.is_error && typeof msg.result === "string" && msg.result.trim())
            text = msg.result;
        }
      }
      let usageTotals = sumClaudeUsage(result?.modelUsage), costUsd = finiteCostOrUnknown(result?.total_cost_usd), resultErrText = result?.is_error ? String(result.result ?? result.error ?? "") : "", stderr = opts?.stderr ?? "", rateLimited = Boolean(result?.is_error && result.api_error_status === 429) || isRateLimitError(resultErrText) || (!result || Boolean(result?.is_error) || opts?.exitCode != null && opts.exitCode !== 0) && isRateLimitError(stderr), rateLimitMessage = rateLimited ? resultErrText || stderr.trim() || "rate limit" : null;
      return {
        ok: Boolean(result) && !result.is_error && (opts?.exitCode == null || opts.exitCode === 0),
        kind: "claude",
        text,
        turns: Number(result?.num_turns ?? 0) || 0,
        usage: {
          tokens: usageTotals.tokens,
          costUsd,
          inputTokens: usageTotals.inputTokens,
          outputTokens: usageTotals.outputTokens,
          cacheReadTokens: usageTotals.cacheReadTokens
        },
        tokens: usageTotals.tokens,
        costUsd,
        rateLimited,
        rateLimitMessage,
        sessionId,
        exitCode: opts?.exitCode ?? null,
        stderr: opts?.stderr
      };
    },
    isRateLimited(raw) {
      return this.parseOutput(raw).rateLimited || isRateLimitError(raw);
    }
  }, codexAdapter = {
    kind: "codex",
    capabilities: {
      streamingJson: !0,
      supportsResume: !0,
      reportsCostUsd: !1,
      supportsMaxTurns: !1,
      supportsReadOnly: !0,
      supportsSystemPromptFile: !1
    },
    buildCommand(req) {
      let parts = splitCommandLine(req.command ?? "codex"), bin = parts[0] ?? "codex", pre = parts.slice(1), envVars = req.codexEnvVars ?? CODEX_MCP_ENV_VARS, mcpCmd = req.codexMcpCommand ?? "bun", mcpArgs = req.codexMcpArgs ?? [], pluginEnabled = req.plugin !== !1, fullPrompt = req.systemPromptText ? `${req.systemPromptText}

${req.prompt}` : req.prompt, args = [
        ...pre,
        "exec",
        ...req.resumeSessionId ? ["resume"] : [],
        "--json",
        "--ignore-user-config",
        "-c",
        'approval_policy="never"',
        ...req.allowWeb ? [] : ["-c", 'web_search="disabled"'],
        "-c",
        `sandbox_mode="${req.readOnly ? "read-only" : "workspace-write"}"`,
        ...pluginEnabled && mcpArgs.length ? [
          "-c",
          `mcp_servers.paprika={command="${mcpCmd}",args=${JSON.stringify(mcpArgs)},env_vars=${JSON.stringify([...envVars])},tool_timeout_sec=180,default_tools_approval_mode="approve",disabled_tools=["publish"]}`
        ] : pluginEnabled ? [] : ["-c", "mcp_servers.paprika.enabled=false"],
        ...req.model ? ["--model", req.model] : [],
        ...req.extraArgs ?? [],
        ...req.resumeSessionId ? [req.resumeSessionId] : [],
        fullPrompt
      ];
      return { bin, args };
    },
    parseOutput(raw, opts) {
      let msgs = parseJsonLines(raw), text = "", sessionId, turns = 0, inputTokens = 0, outputTokens = 0, failed = !1, sawCompletion = !1, limitMsg = null, explicitCost = "unknown";
      for (let msg of msgs)
        if (msg?.type === "thread.started" && typeof msg.thread_id === "string")
          sessionId = msg.thread_id;
        else if (msg?.type === "item.completed" && msg.item?.type === "agent_message") {
          let t = String(msg.item.text ?? "");
          if (t)
            text = t;
        } else if (msg?.type === "turn.completed") {
          sawCompletion = !0, limitMsg = null, turns++, inputTokens += Number(msg.usage?.input_tokens ?? 0) || 0, outputTokens += Number(msg.usage?.output_tokens ?? 0) || 0;
          let reported = finiteCostOrUnknown(msg.cost_usd ?? msg.total_cost_usd ?? msg.usage?.cost_usd);
          if (reported !== "unknown")
            explicitCost = explicitCost === "unknown" ? reported : explicitCost + reported;
        } else if (msg?.type === "turn.failed" || msg?.type === "error") {
          let message = String(msg.error?.message ?? msg.message ?? "");
          if (isRateLimitError(message))
            limitMsg = message;
          if (msg.type === "turn.failed")
            failed = !0, turns++;
        }
      let stderr = opts?.stderr ?? "", rateLimited = limitMsg !== null || (!sawCompletion || failed) && isRateLimitError(stderr), rateLimitMessage = limitMsg ?? (rateLimited ? stderr.trim() || "rate limit" : null), tokens = inputTokens + outputTokens;
      return {
        ok: sawCompletion && !failed && (opts?.exitCode == null || opts.exitCode === 0),
        kind: "codex",
        text,
        turns,
        usage: {
          tokens,
          costUsd: explicitCost,
          inputTokens,
          outputTokens
        },
        tokens,
        costUsd: explicitCost,
        rateLimited,
        rateLimitMessage,
        sessionId,
        exitCode: opts?.exitCode ?? null,
        stderr: opts?.stderr
      };
    },
    isRateLimited(raw) {
      return this.parseOutput(raw).rateLimited || isRateLimitError(raw);
    }
  }, AGY_NO_PLUGIN_SETTINGS = JSON.stringify({ plugins: { paprika3d: { enabled: !1 } } }), agyAdapter = {
    kind: "agy",
    capabilities: {
      streamingJson: !0,
      supportsResume: !0,
      reportsCostUsd: !1,
      supportsMaxTurns: !1,
      supportsReadOnly: !0,
      supportsSystemPromptFile: !1
    },
    buildCommand(req) {
      let parts = splitCommandLine(req.command ?? "agy"), bin = parts[0] ?? "agy", pre = parts.slice(1), timeoutS = req.timeoutMs ? Math.max(30, Math.round(req.timeoutMs / 1000)) : req.deadlineMs ? Math.max(30, Math.round((req.deadlineMs - Date.now()) / 1000)) : void 0, prompt = req.systemPromptText && !req.resumeSessionId ? `${req.systemPromptText.trim()}

${req.prompt}` : req.prompt, args = [
        ...pre,
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--dangerously-skip-permissions",
        ...timeoutS !== void 0 ? ["--print-timeout", `${timeoutS}s`] : [],
        ...req.model ? ["--model", req.model] : [],
        ...req.plugin === !1 ? ["--settings", req.settingsJson ?? AGY_NO_PLUGIN_SETTINGS] : [],
        ...req.resumeSessionId ? ["--resume", req.resumeSessionId] : [],
        ...req.extraArgs ?? []
      ];
      return { bin, args };
    },
    parseOutput(raw, opts) {
      let msgs = parseJsonLines(raw), text = "", sessionId, result = null, stepText = /* @__PURE__ */ new Map, doneSteps = /* @__PURE__ */ new Set;
      for (let msg of msgs)
        if (msg?.event === "init" && typeof msg.conversation_id === "string")
          sessionId ??= msg.conversation_id;
        else if (msg?.event === "step_update" && msg.step_update?.step_type === "agent_response") {
          let idx = Number(msg.step_update.step_index ?? 0);
          if (typeof msg.step_update.text_delta === "string")
            stepText.set(idx, (stepText.get(idx) ?? "") + msg.step_update.text_delta);
          if (msg.step_update.state === "DONE") {
            doneSteps.add(idx);
            let t = (stepText.get(idx) ?? "").trim();
            if (t)
              text = t;
          }
        } else if (msg?.event === "result" && msg.result) {
          if (result = msg.result, typeof msg.result.conversation_id === "string")
            sessionId ??= msg.result.conversation_id;
          if (typeof msg.result.response === "string" && msg.result.response.trim())
            text = msg.result.response;
        }
      let usageTotals = sumAgyUsage(result?.usage), costUsd = finiteCostOrUnknown(result?.total_cost_usd ?? result?.cost_usd ?? result?.usage?.cost_usd), errMsg = String(result?.error ?? (result?.status === "ERROR" ? result?.response : "") ?? ""), stderr = opts?.stderr ?? "", rateLimited = result?.status === "ERROR" && isRateLimitError(errMsg) || (!result || result?.status === "ERROR" || opts?.exitCode != null && opts.exitCode !== 0) && isRateLimitError(stderr), rateLimitMessage = rateLimited ? errMsg || stderr.trim() || "rate limit" : null;
      return {
        ok: Boolean(result) && result?.status !== "ERROR" && (opts?.exitCode == null || opts.exitCode === 0),
        kind: "agy",
        text,
        turns: doneSteps.size || Number(result?.num_turns ?? 0) || 0,
        usage: {
          tokens: usageTotals.tokens,
          costUsd,
          inputTokens: usageTotals.inputTokens,
          outputTokens: usageTotals.outputTokens,
          cacheReadTokens: usageTotals.cacheReadTokens,
          thinkingTokens: usageTotals.thinkingTokens
        },
        tokens: usageTotals.tokens,
        costUsd,
        rateLimited,
        rateLimitMessage,
        sessionId,
        exitCode: opts?.exitCode ?? null,
        stderr: opts?.stderr
      };
    },
    isRateLimited(raw) {
      return this.parseOutput(raw).rateLimited || isRateLimitError(raw);
    }
  };
});

function envKey(env, ...names) {
  for (let name of names) {
    let value = env[name];
    if (!absent(value))
      return { name, value: value.trim() };
  }
}
var absent = (v) => !v || !v.trim() || /^\$\{[^}]*\}$/.test(v.trim()) || v.trim().toLowerCase() === "none", missingKey = (provider, setup) => `no key for ${provider} (${setup})`;

import { cpSync, createWriteStream as createWriteStream2, existsSync as existsSync5, mkdirSync as mkdirSync4, readdirSync as readdirSync4, readFileSync as readFileSync6, renameSync as renameSync2, rmSync as rmSync2, unwatchFile, watchFile, writeFileSync as writeFileSync3 } from "node:fs";
import { basename as basename2, join as join8, sep as sep2 } from "node:path";
function resolveAgent(o) {
  if (o.agent)
    return o.agent;
  let bin = commandBin(o.claude);
  if (o.codex || isCodexBin(bin))
    return "codex";
  if (bin && /^agy(?:\.|$)/i.test(basename2(bin)))
    return "agy";
  if (o.model && /^gemini/i.test(o.model))
    return "agy";
  if (o.model && /^(?:gpt|o[134]|astra)/i.test(o.model))
    return "codex";
  return "claude";
}
function isLongThinking(o) {
  return /astra/i.test(o.model ?? "") || o.reasoningEffort === "xhigh";
}
function codexBudgets(o) {
  return isLongThinking(o) ? { builderCapMs: 1800000, judgeCapMs: 600000, initialJudgeReserveMs: 180000, minJudgeReserveMs: 120000, maxJudgeReserveMs: 600000, verdictMs: 90000, minBuildMs: 120000 } : { builderCapMs: 900000, judgeCapMs: 300000, initialJudgeReserveMs: 90000, minJudgeReserveMs: 60000, maxJudgeReserveMs: 300000, verdictMs: 20000, minBuildMs: 30000 };
}
var PLUGIN_TOOL = "mcp__plugin_paprika3d_paprika__", ALLOWED, NO_PUBLISH, JUDGE_DISALLOWED, AGY_NO_PLUGIN, commandBin = (command) => command?.trim().split(/\s+/)[0], isCodexBin = (bin) => !!bin && /^codex(?:\.|$)/i.test(basename2(bin)), ROOT, HOOK;
var init_loop = __esm(() => {
  init_skills_pack();
  init_agent();
  init_enterprise();
  ALLOWED = `Bash,Edit,Write,Read,Glob,Grep,${PLUGIN_TOOL}*`, NO_PUBLISH = `${PLUGIN_TOOL}publish`, JUDGE_DISALLOWED = `Edit,Write,NotebookEdit,Bash,${NO_PUBLISH}`, AGY_NO_PLUGIN = JSON.stringify({ plugins: { paprika3d: { enabled: !1 } } });
  ROOT = join8(import.meta.dirname, ".."), HOOK = existsSync5(join8(ROOT, "hooks", "revision.js")) ? `node '${join8(ROOT, "hooks", "revision.js")}'` : `bun run '${join8(ROOT, "hooks", "revision.ts")}'`;
});

import { randomBytes as randomBytes3 } from "node:crypto";
import { existsSync as existsSync6, mkdirSync as mkdirSync5, readdirSync as readdirSync5, readFileSync as readFileSync7, realpathSync as realpathSync4, renameSync as renameSync3, rmSync as rmSync3, statSync as statSync4, writeFileSync as writeFileSync4 } from "node:fs";
import { basename as basename3, dirname as dirname5, join as join9, resolve as resolve5 } from "node:path";
import { harnessHome as harnessHome3, locked as locked4 } from "./state.js";
function realish(path) {
  let full = resolve5(path);
  if (existsSync6(full))
    return realpathSync4(full);
  return dirname5(full) === full ? full : join9(realish(dirname5(full)), basename3(full));
}
function writeJson(path, data) {
  let tmp = join9(dirname5(path), `.${basename3(path)}.${process.pid}.tmp`);
  writeFileSync4(tmp, JSON.stringify(data, null, 2) + `
`, { mode: 384 }), renameSync3(tmp, path);
}
function readJson(path) {
  try {
    let data = JSON.parse(readFileSync7(path, "utf8"));
    return data && typeof data === "object" && !Array.isArray(data) ? data : null;
  } catch {
    return null;
  }
}
function isLive(record) {
  if (record?.status !== "running" || typeof record.outDir !== "string")
    return !1;
  try {
    return Date.now() - statSync4(join9(record.outDir, "heartbeat")).mtimeMs < LIVE_MS;
  } catch {
    return !1;
  }
}
function clearLastRun(outDir) {
  if (!existsSync6(join9(outDir, "applied.json")))
    return;
  rmSync3(join9(outDir, "applied.json"));
  for (let [dir, ours] of [["checkpoints", /^wave-\d+-state\.json$/], ["live-workers", /\.json$/], ["screenshots", /^wave-\d+\.png$/]]) {
    if (!existsSync6(join9(outDir, dir)))
      continue;
    for (let name of readdirSync5(join9(outDir, dir)))
      if (ours.test(name))
        rmSync3(join9(outDir, dir, name));
  }
}
async function startRun(record, request) {
  let home = swarmsDir(), dir = join9(home, record.id);
  return mkdirSync5(home, { recursive: !0 }), await locked4(join9(home, "start"), () => {
    for (let name of readdirSync5(home)) {
      let other = readJson(join9(home, name, "run.json"));
      if (other?.projectDir === record.projectDir && isLive(other))
        throw Error(`paprika3d swarm: a swarm is already running in "${record.projectDir}" (${String(other.id)}, since ${String(other.startedAt)}). Stop it or wait for it to end.`);
    }
    mkdirSync5(dir, { recursive: !0 }), mkdirSync5(record.outDir, { recursive: !0 }), clearLastRun(record.outDir), writeJson(join9(record.outDir, "control.json"), {
      v: 1,
      stop: !1,
      limits: {},
      messages: request ? [{ id: "start", at: record.startedAt, text: request }] : []
    }), beat(record.outDir), writeJson(join9(dir, "run.json"), record);
  }), new SwarmRun(dir, record);
}

class SwarmRun {
  dir;
  record;
  constructor(dir, record) {
    this.dir = dir;
    this.record = record;
  }
  watch(stop) {
    let ticks = 0, asked = !1, timer = setInterval(() => {
      try {
        if (++ticks % (BEAT_MS / 1000) === 0)
          beat(this.record.outDir);
      } catch {}
      if (!asked && readJson(join9(this.record.outDir, "control.json"))?.stop === !0)
        asked = !0, stop();
    }, 1000);
    return () => clearInterval(timer);
  }
  finish(status, message) {
    writeJson(join9(this.dir, "run.json"), { ...this.record, status, message, finishedAt: (/* @__PURE__ */ new Date()).toISOString() });
  }
  discard() {
    if (rmSync3(join9(this.dir, "run.json"), { force: !0 }), this.record.outDir === this.dir)
      rmSync3(this.dir, { recursive: !0, force: !0 });
  }
}
var MAX_REQUEST_CHARS = 4000, BEAT_MS = 5000, LIVE_MS, swarmsDir = () => join9(harnessHome3(), "swarms"), newRunId = (project) => `${project.replace(/[^A-Za-z0-9_-]+/g, "-").slice(0, 60) || "swarm"}-${(/* @__PURE__ */ new Date()).toISOString().replace(/\D/g, "").slice(0, 14)}-${randomBytes3(2).toString("hex")}`, beat = (outDir) => writeFileSync4(join9(outDir, "heartbeat"), (/* @__PURE__ */ new Date()).toISOString() + `
`);
var init_swarm_run = __esm(() => {
  LIVE_MS = 4 * BEAT_MS;
});

import { spawn as spawn2, spawnSync as spawnSync2 } from "node:child_process";
import { copyFileSync, existsSync as existsSync7, mkdirSync as mkdirSync6, readdirSync as readdirSync6, readFileSync as readFileSync8, renameSync as renameSync4, rmSync as rmSync4, statSync as statSync5, writeFileSync as writeFileSync5 } from "node:fs";
import { homedir as homedir4 } from "node:os";
import { dirname as dirname6, join as join10, resolve as resolve6 } from "node:path";
import { fileURLToPath } from "node:url";
function shellQuote(arg) {
  if (/^[A-Za-z0-9_./:=+-]+$/.test(arg))
    return arg;
  return `'${arg.replace(/'/g, "'\\''")}'`;
}
function isBuiltPlugin(root = REPO_ROOT) {
  return existsSync7(join10(root, "src", "cli.js"));
}
function resolvePaprikaBin(explicit, root = REPO_ROOT) {
  if (explicit?.trim())
    return explicit.trim();
  if (isBuiltPlugin(root))
    return `${shellQuote(process.execPath)} ${shellQuote(join10(root, "src", "cli.js"))}`;
  return `bun run ${shellQuote(join10(root, "src", "cli.ts"))}`;
}
function resolveCoordinatorRoot(explicit, root = REPO_ROOT, env = process.env) {
  let repoOnly = !env.PAPRIKA3D_CHANNEL, candidates = [
    explicit?.trim(),
    env.PAPRIKA_SWARM_COORDINATOR?.trim(),
    join10(root, "swarm"),
    ...repoOnly ? [resolve6(root, "../rea/swarm-coordinator"), join10(homedir4(), "Projects", "rea", "swarm-coordinator")] : []
  ].filter(Boolean);
  for (let c of candidates)
    if (existsSync7(join10(c, "scripts", "paprika_swarm_smoke.py")))
      return resolve6(c);
  return resolve6(candidates[0] ?? join10(root, "swarm"));
}
function resolvePythonBinary() {
  let candidates = process.platform === "win32" ? [{ bin: "py", prefixArgs: ["-3"] }, { bin: "python3", prefixArgs: [] }, { bin: "python", prefixArgs: [] }] : [{ bin: "python3", prefixArgs: [] }, { bin: "python", prefixArgs: [] }];
  for (let cand of candidates) {
    let res = spawnSync2(cand.bin, [...cand.prefixArgs, "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"], {
      encoding: "utf8",
      timeout: 5000
    });
    if (res.status !== 0)
      continue;
    let match = (res.stdout ?? "").trim().match(/^(\d+)\.(\d+)$/);
    if (!match)
      continue;
    let major = Number(match[1]), minor = Number(match[2]);
    if (major > 3 || major === 3 && minor >= 10)
      return cand;
  }
  return null;
}
function resolveTypescript5Js(projectDir, env = process.env) {
  let isTs5Module = (p) => {
    if (!existsSync7(p))
      return !1;
    try {
      let head = readFileSync8(p, "utf8").slice(0, 4096);
      return head.length > 512 && !head.includes("getExePath");
    } catch {
      return !1;
    }
  }, fromEnv = env.SWARM_TYPESCRIPT_JS?.trim();
  if (fromEnv && isTs5Module(resolve6(fromEnv)))
    return resolve6(fromEnv);
  if (projectDir) {
    let local = join10(resolve6(projectDir), "node_modules", "typescript", "lib", "typescript.js");
    if (isTs5Module(local))
      return local;
  }
  let whichCmd = process.platform === "win32" ? "where" : "which", which = spawnSync2(whichCmd, ["tsc"], { encoding: "utf8", timeout: 3000 });
  if (which.status === 0) {
    let tscPath = (which.stdout ?? "").trim().split(/\r?\n/)[0]?.trim();
    if (tscPath) {
      let candidate = resolve6(dirname6(tscPath), "..", "lib", "typescript.js");
      if (isTs5Module(candidate))
        return candidate;
    }
  }
  return null;
}
function validateDecisionUrl(raw, allowRemote = !1) {
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    throw Error(`paprika3d swarm: invalid --decision-url "${raw}"`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:")
    throw Error(`paprika3d swarm: --decision-url must use http:// or https://, got "${raw}"`);
  let isLoopback = LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase());
  if (!isLoopback && !allowRemote)
    throw Error(`paprika3d swarm: refusing non-loopback --decision-url "${raw}" without --allow-remote-decision-url`);
  if (isLoopback && parsed.protocol !== "http:")
    throw Error(`paprika3d swarm: loopback --decision-url must use http://, got "${raw}"`);
  return raw;
}
function prepareProjectGit(projectDir) {
  let dir = resolve6(projectDir);
  if (!existsSync7(dir))
    return;
  let git = (...args) => {
    let r = spawnSync2("git", ["-c", "user.name=Paprika Swarm", "-c", "user.email=paprika-swarm@local", ...args], { cwd: dir, encoding: "utf8" });
    if (r.status !== 0)
      throw Error(`paprika3d swarm: git ${args[0]} failed in "${dir}": ${(r.stderr || r.stdout || String(r.error ?? "")).trim()}`);
    return r.stdout.trim();
  };
  if (!existsSync7(join10(dir, ".git"))) {
    if (readdirSync6(dir).every((name) => SAFE_PREPROD_ENTRIES.has(name)))
      return;
    if (git("init", "-b", "main"), !existsSync7(join10(dir, ".gitignore")))
      writeFileSync5(join10(dir, ".gitignore"), `node_modules/
paprika3d/runs/
paprika3d/state.json
paprika3d/*.png
paprika-loop/
paprika-swarm/
.mcp.json
.env*
geo.js
fx.js
fx.d.ts
navmesh.js
`);
    git("add", "-A"), git("commit", "-m", "chore: the game before its first swarm");
    return;
  }
  if (!git("status", "--porcelain", "--", "BRIEF.md"))
    return;
  git("add", "--", "BRIEF.md"), git("commit", "-m", "chore(brief): update BRIEF.md", "--", "BRIEF.md");
}
function preflightProjectDir(projectDir, opts = {}) {
  let dir = resolve6(projectDir);
  if (!existsSync7(dir))
    return;
  if (!existsSync7(join10(dir, ".git"))) {
    let unsafe = readdirSync6(dir).filter((name) => !SAFE_PREPROD_ENTRIES.has(name));
    if (unsafe.length > 0)
      throw Error(`paprika3d swarm: refusing to scaffold into non-git --project-dir "${dir}" containing existing files (${unsafe.slice(0, 5).join(", ")}). Initialize git and commit your existing project first (git init && git add ... && git commit) so nothing is overwritten.`);
    return;
  }
  if (!opts.allowDirty) {
    let st = spawnSync2("git", ["status", "--porcelain"], { cwd: dir, encoding: "utf8" });
    if (st.status === 0) {
      let dirty = (st.stdout ?? "").split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !/^[?AMDURB ]+\s+paprika-swarm(?:\/|$)/.test(l));
      if (dirty.length > 0)
        throw Error(`paprika3d swarm: refusing to run in dirty git --project-dir "${dir}" (${dirty.length} uncommitted change${dirty.length === 1 ? "" : "s"}). Commit or stash your changes first, or pass --allow-dirty.`);
    }
  }
}
function buildAdapterOverrideCommand(opts, paprikaBin) {
  let parts = [
    paprikaBin,
    "swarm",
    "--adapter-exec",
    "--role",
    opts.role,
    "--agent",
    opts.agent
  ];
  if (opts.model)
    parts.push("--model", shellQuote(opts.model));
  if (opts.maxTurns !== void 0 && opts.maxTurns > 0)
    parts.push("--max-turns", String(Math.floor(opts.maxTurns)));
  if (opts.billing)
    parts.push("--billing", opts.billing);
  if (opts.reasoningEffort)
    parts.push("--reasoning-effort", opts.reasoningEffort);
  if (opts.allowUnmetered)
    parts.push("--allow-unmetered");
  if (opts.pluginDir)
    parts.push("--plugin-dir", shellQuote(opts.pluginDir));
  if (opts.liveDir)
    parts.push("--live-dir", shellQuote(opts.liveDir));
  return parts.join(" ");
}
function buildSwarmEnv(baseEnv, opts) {
  let clean = {}, scrubbed = new Set(SCRUBBED_SYSTEM1_ENV);
  for (let [k, v] of Object.entries(baseEnv)) {
    if (v === void 0)
      continue;
    if (/^PYTHON/i.test(k) || scrubbed.has(k))
      continue;
    clean[k] = v;
  }
  if (clean.PYTHONPATH = join10(opts.coordRoot, "src"), clean.PYTHONDONTWRITEBYTECODE = "1", clean.SWARM_BOARD_BACKEND = opts.decisionUrl ? "decision-http" : "deterministic-sqlite", opts.decisionUrl) {
    if (clean.SWARM_DECISION_URL = opts.decisionUrl, opts.decisionToken)
      clean.SWARM_DECISION_HOOK_TOKEN = opts.decisionToken;
  }
  if (opts.system1)
    clean.PAPRIKA_ENABLE_DECISION_CRITIC = "1";
  else
    clean.PAPRIKA_DISABLE_DECISION_CRITIC = "1";
  if (opts.criticPromotion)
    clean.PAPRIKA_SWARM_CRITIC_PROMOTES_BEST = "1";
  if (opts.typescriptJs)
    clean.SWARM_TYPESCRIPT_JS = opts.typescriptJs;
  return clean;
}
function buildPublicAdapterRequest(opts, prompt, cwd, root = REPO_ROOT) {
  let readOnly = opts.role === "critic", pluginDir = opts.pluginDir ?? root, bundled = isBuiltPlugin(pluginDir), codexMcpCommand = bundled ? process.execPath : "bun", codexMcpArgs = bundled ? [join10(pluginDir, "src", "cli.js"), "serve"] : ["run", join10(pluginDir, "src", "cli.ts"), "serve"], extraArgs = [];
  if (opts.agent === "codex" && opts.reasoningEffort)
    extraArgs.push("-c", `model_reasoning_effort="${opts.reasoningEffort}"`);
  let env = {};
  if (opts.billing === "api") {
    if (opts.agent === "claude" && !process.env.ANTHROPIC_API_KEY)
      throw Error("paprika3d swarm: --billing api with Claude requires ANTHROPIC_API_KEY");
    if (opts.agent === "codex" && !process.env.CODEX_API_KEY && !process.env.OPENAI_API_KEY)
      throw Error("paprika3d swarm: --billing api with Codex requires CODEX_API_KEY or OPENAI_API_KEY");
    if (opts.agent === "agy" && !process.env.GEMINI_API_KEY)
      throw Error("paprika3d swarm: --billing api with Antigravity requires GEMINI_API_KEY");
    if (opts.agent === "codex" && !process.env.CODEX_API_KEY && process.env.OPENAI_API_KEY)
      env.CODEX_API_KEY = process.env.OPENAI_API_KEY;
  }
  return {
    cwd,
    prompt,
    model: opts.model,
    turns: opts.maxTurns,
    readOnly,
    allowWeb: !1,
    plugin: !0,
    pluginDir,
    codexMcpCommand,
    codexMcpArgs,
    codexEnvVars: CODEX_MCP_ENV_VARS,
    extraArgs,
    ...Object.keys(env).length ? { env } : {}
  };
}
function stageAgySwarmGuards(cwd, readOnly) {
  let agentsDir = join10(cwd, ".agents"), pluginsDir = join10(agentsDir, "plugins"), hadAgents = existsSync7(agentsDir), hadPlugins = existsSync7(pluginsDir), hookDir = join10(pluginsDir, "paprika-swarm-hooks");
  mkdirSync6(hookDir, { recursive: !0 });
  let preToolUse = [{ matcher: "call_mcp_tool", hooks: [{ type: "command", command: `node -e 'const d=JSON.parse(require("fs").readFileSync(0,"utf8"));const t=d?.toolCall?.args?.ToolName;console.log(JSON.stringify(t==="publish"?{decision:"deny",reason:"unattended swarm sessions never publish"}:{decision:"allow"}))'`, timeout: 5 }] }];
  if (readOnly)
    preToolUse.push({
      matcher: AGY_JUDGE_BLOCK,
      hooks: [{ type: "command", command: `printf '{"decision":"deny","reason":"critic sessions are read-only"}'`, timeout: 5 }]
    });
  return writeFileSync5(join10(hookDir, "plugin.json"), JSON.stringify({ name: "paprika-swarm-hooks", version: "0.0.1" }, null, 2) + `
`), writeFileSync5(join10(hookDir, "hooks.json"), JSON.stringify({ "paprika-swarm": { PreToolUse: preToolUse } }, null, 2) + `
`), () => {
    if (rmSync4(hookDir, { recursive: !0, force: !0 }), !hadPlugins && existsSync7(pluginsDir) && !readdirSync6(pluginsDir).length)
      rmSync4(pluginsDir, { recursive: !0, force: !0 });
    if (!hadAgents && existsSync7(agentsDir) && !readdirSync6(agentsDir).length)
      rmSync4(agentsDir, { recursive: !0, force: !0 });
  };
}
function newestLookShot(cwd, sinceMs) {
  let runs = join10(cwd, "paprika3d", "runs");
  if (!existsSync7(runs))
    return null;
  let best = null;
  for (let rel of readdirSync6(runs, { recursive: !0, encoding: "utf8" })) {
    if (!/(?:^|[\\/])look-[^\\/]*\.png$/.test(rel) || /-(?:ids|zoom|diff)\.png$/.test(rel))
      continue;
    let path = join10(runs, rel), at = statSync5(path).mtimeMs;
    if (at >= sinceMs && (!best || at > best.at))
      best = { path, at };
  }
  return best?.path ?? null;
}
function trackLiveAgent(liveDir, agentId, role, cwd) {
  let wave = Number(/^(?:w|critic-)(\d+)/.exec(agentId)?.[1] ?? 0), name = agentId.replace(/[^A-Za-z0-9_.-]+/g, "-"), startedMs = Date.now(), startedAt = new Date(startedMs).toISOString(), write = (status, extra = {}) => {
    try {
      let dir = join10(liveDir, "live-workers");
      mkdirSync6(dir, { recursive: !0 });
      let now = (/* @__PURE__ */ new Date()).toISOString(), tmp = join10(dir, `.${name}.${process.pid}.tmp`);
      writeFileSync5(tmp, JSON.stringify({
        agentId,
        role,
        wave,
        status,
        startedAt,
        updatedAt: now,
        finishedAt: status === "running" ? null : now,
        retries: 0,
        costUsd: extra.costUsd ?? 0,
        tokens: extra.tokens ?? 0,
        error: extra.error ?? null
      }) + `
`), renameSync4(tmp, join10(dir, `${name}.json`));
    } catch {}
  };
  return write("running"), {
    end(ok, extra = {}) {
      if (role === "critic" && wave > 0)
        try {
          let shot = newestLookShot(cwd, startedMs);
          if (shot)
            mkdirSync6(join10(liveDir, "screenshots"), { recursive: !0 }), copyFileSync(shot, join10(liveDir, "screenshots", `wave-${wave}.png`));
        } catch {}
      write(ok ? "ok" : "failed", extra);
    }
  };
}
function hasVerdict(text) {
  try {
    let grade = JSON.parse(text.trim().replace(/^```(?:json)?\s*|\s*```$/g, ""));
    return typeof grade.score === "number" && grade.score >= 1 && grade.score <= 10 && typeof grade.summary === "string" && grade.summary.trim() !== "";
  } catch {
    return !1;
  }
}
async function codexReview(req, opts, deadline) {
  let adapter = resolveAdapter({ agent: "codex" }), remaining = deadline - Date.now();
  if (remaining <= 0)
    throw Error("Review deadline expired");
  let reserve = Math.min(codexBudgets(opts).verdictMs, Math.floor(remaining / 3)), margin = Math.min(5000, Math.floor(remaining / 10)), inspectUntil = deadline - reserve - margin, stop = new AbortController, timer = setTimeout(() => stop.abort(), Math.max(1, inspectUntil - Date.now())), first;
  try {
    first = await runAdapterCommand(adapter, {
      ...req,
      prompt: req.prompt + `
Finish by ${new Date(inspectUntil).toISOString()}. Prioritize changed systems. Stop testing early enough to return the JSON verdict, marking any unsupported findings unverified.`
    }, { signal: stop.signal });
  } finally {
    clearTimeout(timer);
  }
  if (!first.sessionId || first.rateLimited || !first.ok && !stop.signal.aborted || first.ok && hasVerdict(first.text))
    return first;
  let timeoutMs = Math.min(reserve, deadline - Date.now() - Math.min(1500, margin));
  if (timeoutMs <= 0)
    return first;
  let verdict = await runAdapterCommand(adapter, {
    ...req,
    resumeSessionId: first.sessionId,
    plugin: !1,
    readOnly: !0,
    allowWeb: !1,
    timeoutMs,
    prompt: "Stop investigating. Do not use tools. Return only the requested JSON verdict from evidence already collected. Include score, summary with criterion ratings and evidence, glitches and lane_tasks. Mark unknowns unverified. If there is insufficient evidence to grade, return a null score."
  }), costUsd = typeof first.costUsd === "number" && typeof verdict.costUsd === "number" ? first.costUsd + verdict.costUsd : "unknown", tokens = first.tokens + verdict.tokens;
  return {
    ...verdict,
    costUsd,
    tokens,
    turns: first.turns + verdict.turns,
    usage: {
      costUsd,
      tokens,
      inputTokens: (first.usage.inputTokens ?? 0) + (verdict.usage.inputTokens ?? 0),
      outputTokens: (first.usage.outputTokens ?? 0) + (verdict.usage.outputTokens ?? 0)
    }
  };
}
async function runPublicAdapterExec(argv) {
  if (isEnterprise2())
    return process.stderr.write(`paprika3d swarm --adapter-exec: refused in enterprise builds; run swarms through the supervised enterprise workflow.
`), 2;
  let val = (name) => {
    let i = argv.indexOf(name);
    return i >= 0 ? argv[i + 1] : void 0;
  }, role = val("--role") === "critic" ? "critic" : "worker", agentRaw = val("--agent") ?? "claude";
  if (agentRaw !== "claude" && agentRaw !== "codex" && agentRaw !== "agy")
    return process.stderr.write(`paprika3d swarm --adapter-exec: unsupported --agent "${agentRaw}"
`), 2;
  let prompt = (process.env.SWARM_TASK ?? "").trim();
  if (!prompt)
    return process.stderr.write(`paprika3d swarm --adapter-exec: SWARM_TASK env var is required
`), 2;
  let maxTurnsRaw = val("--max-turns"), billingRaw = val("--billing"), effortRaw = val("--reasoning-effort"), opts = {
    role,
    agent: agentRaw,
    model: val("--model"),
    maxTurns: maxTurnsRaw ? Number(maxTurnsRaw) : void 0,
    billing: billingRaw === "api" ? "api" : void 0,
    reasoningEffort: effortRaw === "low" || effortRaw === "medium" || effortRaw === "high" || effortRaw === "xhigh" ? effortRaw : void 0,
    allowUnmetered: argv.includes("--allow-unmetered"),
    pluginDir: val("--plugin-dir"),
    liveDir: val("--live-dir")
  }, cwd = process.cwd(), req = buildPublicAdapterRequest(opts, prompt, cwd), adapter = resolveAdapter({ agent: opts.agent }), cleanup = opts.agent === "agy" ? stageAgySwarmGuards(cwd, role === "critic") : () => {}, agentId = process.env.SWARM_AGENT_ID, live = opts.liveDir && agentId ? trackLiveAgent(opts.liveDir, agentId, role, cwd) : null, onTerm = () => {
    live?.end(!1, { error: "stopped or timed out" }), cleanup(), process.exit(143);
  };
  if (live)
    process.once("SIGTERM", onTerm);
  try {
    let deadline = Number(process.env.PAPRIKA_REVIEW_DEADLINE_MS), res = role === "critic" && agentRaw === "codex" && Number.isFinite(deadline) ? await codexReview(req, opts, deadline) : await runAdapterCommand(adapter, req);
    live?.end(res.ok, {
      costUsd: typeof res.costUsd === "number" ? res.costUsd : void 0,
      tokens: typeof res.tokens === "number" ? res.tokens : void 0,
      error: res.ok ? null : (res.stderr || res.text || "agent failed").trim().slice(0, 240)
    });
    let payload = {
      type: "result",
      is_error: !res.ok,
      result: res.text,
      num_turns: res.turns,
      usage: {
        input_tokens: res.usage.inputTokens ?? 0,
        output_tokens: res.usage.outputTokens ?? 0
      },
      cost_status: typeof res.costUsd === "number" ? "metered" : "unknown",
      ...typeof res.costUsd === "number" ? { total_cost_usd: res.costUsd } : {}
    };
    if (process.stdout.write(JSON.stringify(payload) + `
`), res.stderr)
      process.stderr.write(res.stderr);
    return res.ok ? 0 : res.exitCode ?? 1;
  } catch (e) {
    throw live?.end(!1, { error: e.message.slice(0, 240) }), e;
  } finally {
    process.off("SIGTERM", onTerm), cleanup();
  }
}
async function runSwarmCli(cli) {
  if (isEnterprise2())
    throw Error("paprika3d swarm is disabled in enterprise builds. In Paprika Studio, start one from the Swarms screen.");
  let resolvedAgent = resolveAgent({ agent: cli.agent, model: cli.model });
  if (resolvedAgent !== "claude" && resolvedAgent !== "codex" && resolvedAgent !== "agy")
    throw Error(`paprika3d swarm: --agent must be claude, codex, or agy, not ${resolvedAgent}`);
  if (cli.reasoningEffort && resolvedAgent !== "codex")
    throw Error("paprika3d swarm: --reasoning-effort is only available with Codex");
  let metered = resolvedAgent === "claude";
  if (!metered && (cli.maxSwarmUsd !== void 0 || cli.maxAgentUsd !== void 0) && !cli.allowUnmetered)
    throw Error(`paprika3d swarm: --max-swarm-usd / --max-agent-usd cannot be enforced for ${resolvedAgent} because ${resolvedAgent} does not report authoritative USD cost. Omit USD caps (bound with --minutes and --max-waves) or pass --allow-unmetered to acknowledge unmetered execution.`);
  let request = cli.request?.trim();
  if (request && request.length > MAX_REQUEST_CHARS)
    throw Error(`paprika3d swarm: --request is at most ${MAX_REQUEST_CHARS} characters. Put the rest in BRIEF.md.`);
  let projectDir = cli.projectDir ? realish(cli.projectDir) : void 0, briefPath = projectDir ? join10(projectDir, "BRIEF.md") : void 0, lookPath = projectDir ? join10(projectDir, "LOOK.md") : void 0, prompt = cli.prompt ?? (cli.promptFile ? readFileSync8(resolve6(cli.promptFile), "utf8").trim() : void 0) ?? (briefPath && existsSync7(briefPath) ? readFileSync8(briefPath, "utf8").trim() : void 0), existingGitProject = Boolean(projectDir && existsSync7(join10(projectDir, ".git")));
  if (!cli.preset && !prompt && !existingGitProject)
    throw Error("paprika3d swarm: provide --preset <tilt-shift-train|papercraft-rts|diablo-rpg>, --prompt / --prompt-file, or --project-dir containing BRIEF.md");
  let decisionUrl = cli.decisionUrl ? validateDecisionUrl(cli.decisionUrl, Boolean(cli.allowRemoteDecisionUrl)) : null, system1 = Boolean(cli.system1), structuralRecheck = cli.structuralRecheck !== !1, criticPromotion = cli.criticPromotion !== !1, coordRoot = resolveCoordinatorRoot(cli.coordinatorDir), scriptPath = join10(coordRoot, "scripts", "paprika_swarm_smoke.py"), slug = cli.preset || (projectDir ? projectDir.split(/[\\/]/).pop() || "custom" : "custom"), runId = newRunId(slug), outDir = realish(cli.cwd ?? (projectDir ? join10(swarmsDir(), runId) : ".")), reportPath = join10(outDir, `${slug}-swarm-report.json`), promptPath = prompt && !cli.preset && !projectDir ? join10(outDir, ".paprika-swarm-prompt.md") : void 0, paprikaBin = resolvePaprikaBin(cli.paprikaBin), paprikaRoot = REPO_ROOT, py = resolvePythonBinary();
  if (!py && !cli.dryRun)
    throw Error("paprika3d swarm: Python 3.10+ is required (tried python3, python, py -3) and was not found on PATH.");
  let pythonBin = py?.bin ?? "python3", pythonPrefixArgs = py?.prefixArgs ?? [], typescriptJs = resolveTypescript5Js(projectDir), model = cli.model ?? (resolvedAgent === "claude" ? "opus" : void 0), liveDir = cli.liveDir ? resolve6(cli.liveDir) : outDir, workerCmd = buildAdapterOverrideCommand({
    role: "worker",
    agent: resolvedAgent,
    model,
    maxTurns: cli.maxTurns ?? 18,
    billing: cli.billing,
    reasoningEffort: cli.reasoningEffort,
    allowUnmetered: cli.allowUnmetered,
    pluginDir: paprikaRoot,
    liveDir
  }, paprikaBin), criticCmd = buildAdapterOverrideCommand({
    role: "critic",
    agent: resolvedAgent,
    model,
    maxTurns: cli.maxTurns ?? 20,
    billing: cli.billing,
    reasoningEffort: cli.reasoningEffort,
    allowUnmetered: cli.allowUnmetered,
    pluginDir: paprikaRoot,
    liveDir
  }, paprikaBin), matchSource = [
    prompt ?? cli.preset ?? "",
    lookPath && existsSync7(lookPath) ? readFileSync8(lookPath, "utf8") : ""
  ].filter(Boolean).join(`
`), matchedSkills = cli.styleSkills !== void 0 ? cli.styleSkills.map((s) => s.trim()).filter(Boolean) : matchSkills(`3d three.js game ${matchSource}`, projectDir ?? outDir).map((m) => m.skill).filter((s) => s !== "threejs-game"), command = [
    pythonBin,
    ...pythonPrefixArgs,
    scriptPath,
    "--mode",
    "swarm",
    "--claude-model",
    model ?? "opus",
    "--out-dir",
    outDir,
    "--workers",
    String(cli.workers ?? 8),
    "--waves",
    String(cli.waves ?? 2),
    "--wave2-mode",
    cli.wave2Mode ?? "split",
    "--max-wave2-lanes",
    String(cli.maxWave2Lanes ?? 3),
    "--worker-timeout-s",
    String(cli.workerTimeoutS ?? 480),
    "--heavy-worker-timeout-s",
    String(cli.heavyWorkerTimeoutS ?? 600),
    "--idle-timeout-s",
    String(cli.idleTimeoutS ?? 150),
    "--max-turns",
    String(cli.maxTurns ?? 18),
    "--paprika-bin",
    paprikaBin,
    "--paprika-root",
    paprikaRoot,
    "--worker-command-override",
    workerCmd,
    "--critic-command-override",
    criticCmd
  ];
  if (metered)
    command.push("--max-agent-usd", String(cli.maxAgentUsd ?? 4)), command.push("--max-swarm-usd", String(cli.maxSwarmUsd ?? 25));
  if (structuralRecheck)
    command.push("--structural-recheck");
  if (!criticPromotion)
    command.push("--disable-critic-promotion");
  if (projectDir)
    command.push("--project-dir", projectDir);
  if (cli.preprod)
    command.push("--preprod");
  if (cli.minutes !== void 0 && cli.minutes > 0)
    command.push("--minutes", String(cli.minutes));
  if (cli.maxWaves !== void 0 && cli.maxWaves > 0)
    command.push("--max-waves", String(cli.maxWaves));
  if (cli.targetScore !== void 0 && cli.targetScore > 0)
    command.push("--target-score", String(cli.targetScore));
  if (cli.plateauWaves !== void 0 && cli.plateauWaves > 0)
    command.push("--plateau-waves", String(cli.plateauWaves));
  if (cli.waveCheckpointDir)
    command.push("--wave-checkpoint-dir", resolve6(cli.waveCheckpointDir));
  if (matchedSkills.length)
    command.push("--style-skills", matchedSkills.join(","));
  if (cli.preset)
    command.push("--preset", cli.preset);
  if (cli.title)
    command.push("--title", cli.title);
  if (promptPath)
    command.push("--prompt-file", promptPath);
  let env = buildSwarmEnv(process.env, {
    coordRoot,
    system1,
    decisionUrl,
    decisionToken: cli.decisionToken,
    typescriptJs,
    criticPromotion
  });
  if (cli.dryRun) {
    let plan = {
      coordinatorRoot: coordRoot,
      pythonBin,
      pythonPrefixArgs,
      paprikaBin,
      paprikaRoot,
      agent: resolvedAgent,
      model,
      metered,
      system1,
      boardBackend: decisionUrl ? "decision-http" : "deterministic-sqlite",
      decisionUrl,
      structuralRecheck,
      typescriptJs,
      criticPromotion,
      matchedSkills,
      command,
      env: {
        PYTHONPATH: env.PYTHONPATH,
        PYTHONDONTWRITEBYTECODE: env.PYTHONDONTWRITEBYTECODE,
        SWARM_BOARD_BACKEND: env.SWARM_BOARD_BACKEND,
        ...env.SWARM_DECISION_URL ? { SWARM_DECISION_URL: env.SWARM_DECISION_URL } : {},
        ...env.PAPRIKA_DISABLE_DECISION_CRITIC ? { PAPRIKA_DISABLE_DECISION_CRITIC: env.PAPRIKA_DISABLE_DECISION_CRITIC } : {},
        ...env.PAPRIKA_ENABLE_DECISION_CRITIC ? { PAPRIKA_ENABLE_DECISION_CRITIC: env.PAPRIKA_ENABLE_DECISION_CRITIC } : {},
        ...env.PAPRIKA_SWARM_CRITIC_PROMOTES_BEST ? { PAPRIKA_SWARM_CRITIC_PROMOTES_BEST: env.PAPRIKA_SWARM_CRITIC_PROMOTES_BEST } : {},
        ...env.SWARM_TYPESCRIPT_JS ? { SWARM_TYPESCRIPT_JS: env.SWARM_TYPESCRIPT_JS } : {}
      },
      outDir
    }, result = {
      runner: "local",
      ok: !0,
      dryRun: !0,
      outDir,
      reportPath,
      summary: `dry-run: would run local Paprika Swarm (${cli.workers ?? 8} ${resolvedAgent} workers, ${cli.waves ?? 2} waves, board=${plan.boardBackend}, system1=${system1 ? "on" : "off"}, ast-repair=${typescriptJs ? "ts5" : "agent-fallback"}, cost=${metered ? `cap $${cli.maxSwarmUsd ?? 25}` : "unknown/unmetered"}) in ${projectDir ?? outDir}`,
      plan
    };
    return { ok: !0, text: JSON.stringify(result, null, 2), result };
  }
  if (!existsSync7(scriptPath))
    throw Error(`paprika3d swarm: coordinator script not found at ${scriptPath}. Reinstall paprika3d or set PAPRIKA_SWARM_COORDINATOR.`);
  let waves = cli.waves ?? 2, run = await startRun({
    v: 1,
    id: runId,
    projectDir: projectDir ?? join10(outDir, `${slug}-swarm`),
    outDir,
    request: (request || prompt?.split(`
`).map((l) => l.replace(/^#+\s*/, "").trim()).find(Boolean) || cli.title || slug).slice(0, 300),
    agent: resolvedAgent,
    model: model ?? null,
    workers: cli.workers ?? 8,
    limits: {
      minutes: cli.minutes && cli.minutes > 0 ? cli.minutes : null,
      maxWaves: cli.maxWaves && cli.maxWaves > 0 ? cli.maxWaves : cli.minutes ? Math.max(waves, 10) : waves,
      targetScore: cli.targetScore && cli.targetScore > 0 ? cli.targetScore : null,
      maxUsd: metered ? cli.maxSwarmUsd ?? 25 : null
    },
    metered,
    startedAt: (/* @__PURE__ */ new Date()).toISOString(),
    finishedAt: null,
    status: "running",
    message: null
  }, request);
  if (projectDir)
    try {
      if (cli.prepareGit)
        prepareProjectGit(projectDir);
      preflightProjectDir(projectDir, { allowDirty: Boolean(cli.allowDirty) });
    } catch (e) {
      throw run.discard(), e;
    }
  if (console.error(`paprika3d swarm: launching ${cli.workers ?? 8} parallel ${resolvedAgent} workers (burns tokens much faster than single-agent paprika-loop; cap with --workers, --minutes, --max-waves${metered ? ", or --max-swarm-usd" : ""}).`), system1 && !process.env.GEMINI_API_KEY && !process.env.GOOGLE_API_KEY)
    console.error("paprika3d swarm: --system1 requested but GEMINI_API_KEY is unset; continuing with the sighted Chrome agent critic alone.");
  if (!metered)
    console.error(`paprika3d swarm: ${resolvedAgent} cost is unknown (unmetered harness; bounded by wall-clock --minutes, --max-waves, and worker timeouts).`);
  if (structuralRecheck)
    console.error(typescriptJs ? `paprika3d swarm: structural repair active (zero-LLM JS/TS AST repair via ${typescriptJs}).` : "paprika3d swarm: structural repair active (no TypeScript 5.x lib/typescript.js found; JS/TS mismatches will use short isolated agent fallback).");
  if (promptPath && prompt)
    writeFileSync5(promptPath, prompt + `
`);
  rmSync4(reportPath, { force: !0 });
  let child = spawn2(command[0], command.slice(1), { cwd: dirname6(coordRoot), env, stdio: ["inherit", "inherit", "pipe"] }), stopped = !1, tail = "";
  child.stderr.on("data", (chunk) => {
    process.stderr.write(chunk), tail = (tail + chunk.toString()).slice(-4000);
  });
  let stop = () => {
    stopped = !0, child.kill("SIGTERM");
  }, signals = ["SIGINT", "SIGTERM"];
  for (let signal of signals)
    process.on(signal, stop);
  let unwatch = run.watch(stop), status = await new Promise((done) => {
    child.on("error", (e) => {
      tail = e.message, done(1);
    }), child.on("close", (code) => done(code ?? 1)), child.on("exit", (code) => setTimeout(done, 500, code ?? 1));
  });
  unwatch();
  for (let signal of signals)
    process.off(signal, stop);
  let ok = status === 0, exported = ok || (() => {
    try {
      return JSON.parse(readFileSync8(reportPath, "utf8")).export_ok === !0;
    } catch {
      return !1;
    }
  })();
  run.finish(stopped ? "stopped" : exported ? "succeeded" : "failed", stopped || exported ? null : (tail.trim().split(`
`).at(-1) ?? "").slice(0, 300) || null);
  let result = {
    runner: "local",
    ok,
    outDir,
    reportPath,
    summary: `local Paprika Swarm exited with status ${status} in ${outDir}`
  };
  return { ok, text: JSON.stringify(result, null, 2), result };
}
var THIS_FILE, THIS_DIR, REPO_ROOT, SCRUBBED_SYSTEM1_ENV, SAFE_PREPROD_ENTRIES, LOOPBACK_HOSTS, AGY_JUDGE_BLOCK = "write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content|sed_file|notebook_edit|run_command";
var init_swarm = __esm(() => {
  init_agent();
  init_enterprise();
  init_loop();
  init_swarm_run();
  init_route_skills_lib();
  THIS_FILE = fileURLToPath(import.meta.url), THIS_DIR = dirname6(THIS_FILE), REPO_ROOT = resolve6(THIS_DIR, ".."), SCRUBBED_SYSTEM1_ENV = [
    "SWARM_DECISION_URL",
    "SWARM_DECISION_HOOK_TOKEN",
    "SWARM_DECISION_ADMIN_TOKEN",
    "SWARM_ORACLE_TOKEN",
    "SWARM_BOARD_BACKEND",
    "PAPRIKA_ENABLE_DECISION_CRITIC",
    "PAPRIKA_DISABLE_DECISION_CRITIC",
    "PAPRIKA_SWARM_CRITIC_PROMOTES_BEST"
  ], SAFE_PREPROD_ENTRIES = /* @__PURE__ */ new Set([
    "BRIEF.md",
    "LOOK.md",
    "CHARACTERS.md",
    "DESIGN.md",
    "refs",
    "assets",
    "paprika3d",
    "paprika-loop",
    "paprika-swarm",
    ".DS_Store"
  ]), LOOPBACK_HOSTS = /* @__PURE__ */ new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
});

import { spawn as spawn3, spawnSync as spawnSync3 } from "node:child_process";
import { cpSync as cpSync2, createWriteStream as createWriteStream3, existsSync as existsSync8, mkdirSync as mkdirSync7, readdirSync as readdirSync7, readFileSync as readFileSync9, renameSync as renameSync5, rmSync as rmSync5, unwatchFile as unwatchFile2, watchFile as watchFile2, writeFileSync as writeFileSync6 } from "node:fs";
import { createHash as createHash4 } from "node:crypto";
import { homedir as homedir5 } from "node:os";
import { basename as basename4, join as join11, sep as sep3 } from "node:path";
function resolveAgent2(o) {
  if (o.agent)
    return o.agent;
  let bin = commandBin2(o.claude);
  if (o.codex || isCodexBin2(bin))
    return "codex";
  if (bin && /^agy(?:\.|$)/i.test(basename4(bin)))
    return "agy";
  if (o.model && /^gemini/i.test(o.model))
    return "agy";
  if (o.model && /^(?:gpt|o[134]|astra)/i.test(o.model))
    return "codex";
  return "claude";
}
function isLongThinking2(o) {
  return /astra/i.test(o.model ?? "") || o.reasoningEffort === "xhigh";
}
function codexBudgets2(o) {
  return isLongThinking2(o) ? { builderCapMs: 1800000, judgeCapMs: 600000, initialJudgeReserveMs: 180000, minJudgeReserveMs: 120000, maxJudgeReserveMs: 600000, verdictMs: 90000, minBuildMs: 120000 } : { builderCapMs: 900000, judgeCapMs: 300000, initialJudgeReserveMs: 90000, minJudgeReserveMs: 60000, maxJudgeReserveMs: 300000, verdictMs: 20000, minBuildMs: 30000 };
}
function reviewHistory(cwd, iterations) {
  let last = iterations.findLast((it) => it.score !== null && it.commit);
  if (!last?.commit || !/^[0-9a-f]{4,64}$/.test(last.commit))
    return "";
  if (spawnSync3("git", ["merge-base", "--is-ancestor", last.commit, "HEAD"], { cwd, stdio: "ignore" }).status !== 0)
    return "";
  let diff = spawnSync3("git", ["diff", "--no-renames", "--name-only", last.commit, "HEAD", "--", ".", ":!paprika-loop"], { cwd, encoding: "utf8" });
  if (diff.status !== 0)
    return "";
  let files = diff.stdout.trim();
  return ` Previous full review on ${last.commit} in paprika-loop/judge-${last.n}.md. Changed paths since that review: ${files.length > 2400 ? "Change list incomplete. Recheck all criteria." : files.replaceAll(`
`, ", ") || "(none)"}`;
}
function latestOf(progress, lessons = "") {
  let sections = progress.split(/^(?=## Iteration \d|### Judge \d|## The request changed)/m), last = (head) => sections.findLastIndex((s) => s.startsWith(head)), builder = last("## Iteration"), judge = last("### Judge"), note = last("## The request changed");
  return [
    "The last builder's section and the last judge's verdict; paprika-loop/PROGRESS.md holds every session's.",
    ...[builder, judge, note > judge ? note : -1].filter((i) => i >= 0).sort((a, b) => a - b).map((i) => sections[i].trim()),
    ...lessons.trim() ? [`## Lessons from earlier sessions

${lessons.trim()}`] : []
  ].join(`

`) + `
`;
}
function lessonsWith(file, n, verdict) {
  let old = existsSync8(file) ? lines2(readFileSync9(file, "utf8")).filter((l) => l.startsWith("- ")) : [], now = [...verdict.matchAll(LESSON_LINE)].slice(0, 2).map((m) => `- (${n}) ${m[1].replace(/[*_`\s]+$/, "").slice(0, 240)}`), all = [...old, ...now.filter((l) => !old.some((o) => o.slice(o.indexOf(") ")) === l.slice(l.indexOf(") "))))].slice(-LESSONS_KEPT);
  if (now.length)
    writeFileSync6(file, all.join(`
`) + `
`);
  return all.join(`
`);
}
function diffLines(was, now) {
  let left = lines2(was), added = [];
  for (let l of lines2(now)) {
    let i = left.indexOf(l);
    if (i >= 0)
      left.splice(i, 1);
    else
      added.push(l);
  }
  return [...added.map((l) => `+ ${l}`), ...left.map((l) => `- ${l}`)].join(`
`);
}
function fillPrompt(text, turns) {
  let at = (f) => String(Math.max(1, Math.round(turns * f)));
  return text.replaceAll("{{turns}}", String(turns)).replaceAll("{{early}}", at(0.4)).replaceAll("{{write}}", at(0.7));
}
function webGranted(brief, look = "") {
  if (isEnterprise2())
    return !1;
  if (/\bWeb study:\s*yes\b/i.test(brief))
    return !0;
  let assets = look.match(/^## Assets[ \t]*\n([^\n]*)/m)?.[1] ?? "";
  return /\bsources:[^\n]*\bweb\b/i.test(assets);
}
function stageAgyPlugin(pluginDir, dest) {
  mkdirSync7(join11(dest, ".antigravity-plugin"), { recursive: !0 });
  let manifestSrc = existsSync8(join11(pluginDir, ".antigravity-plugin", "plugin.json")) ? join11(pluginDir, ".antigravity-plugin", "plugin.json") : join11(pluginDir, "plugin.json");
  if (existsSync8(manifestSrc))
    cpSync2(manifestSrc, join11(dest, ".antigravity-plugin", "plugin.json"));
  else
    writeFileSync6(join11(dest, ".antigravity-plugin", "plugin.json"), JSON.stringify({ name: "paprika3d", version: "0.0.0" }, null, 2) + `
`);
  if (existsSync8(join11(pluginDir, "skills", "paprika-make", "SKILL.md")))
    cpSync2(join11(pluginDir, "skills"), join11(dest, "skills"), { recursive: !0 });
  else if (existsSync8(join11(pluginDir, "skills.tar.gz")))
    extractTarGz(join11(pluginDir, "skills.tar.gz"), join11(dest, "skills"));
  else if (existsSync8(join11(pluginDir, "skills")))
    cpSync2(join11(pluginDir, "skills"), join11(dest, "skills"), { recursive: !0 });
  let mcpSrc = join11(pluginDir, "mcp_config.json");
  if (existsSync8(mcpSrc))
    writeFileSync6(join11(dest, "mcp_config.json"), readFileSync9(mcpSrc, "utf8").replaceAll("${PLUGIN_ROOT}", pluginDir));
  else {
    let cli = existsSync8(join11(pluginDir, "src", "cli.js")) ? { command: "node", args: [join11(pluginDir, "hooks", "start.js"), join11(pluginDir, "src", "cli.js"), "serve"] } : { command: "bun", args: ["run", join11(pluginDir, "src", "cli.ts"), "serve"] };
    writeFileSync6(join11(dest, "mcp_config.json"), JSON.stringify({ mcpServers: { paprika: cli } }, null, 2) + `
`);
  }
  let hooksSrc = join11(pluginDir, "hooks.json");
  if (existsSync8(hooksSrc))
    writeFileSync6(join11(dest, "hooks.json"), readFileSync9(hooksSrc, "utf8").replaceAll("./hooks/", `${pluginDir}/hooks/`));
}
function stageAgySession(cwd, plugin, pluginDir, judge) {
  let agentsDir = join11(cwd, ".agents"), pluginsDir = join11(agentsDir, "plugins"), hadAgents = existsSync8(agentsDir), hadPlugins = existsSync8(pluginsDir), hookDir = join11(pluginsDir, "paprika-loop-hooks"), stagedPlugin = join11(pluginsDir, "paprika3d");
  mkdirSync7(hookDir, { recursive: !0 });
  let addedPlugin = !1;
  if (plugin && pluginDir && !existsSync8(stagedPlugin))
    stageAgyPlugin(pluginDir, stagedPlugin), addedPlugin = !0;
  let preToolUse = [{ matcher: "call_mcp_tool", hooks: [{ type: "command", command: `node -e 'const d=JSON.parse(require("fs").readFileSync(0,"utf8"));const t=d?.toolCall?.args?.ToolName;console.log(JSON.stringify(t==="publish"?{decision:"deny",reason:"unattended loop sessions never publish"}:{decision:"allow"}))'`, timeout: 5 }] }];
  if (judge)
    preToolUse.push({ matcher: AGY_JUDGE_BLOCK2, hooks: [{ type: "command", command: `printf '{"decision":"deny","reason":"judge sessions are read-only"}'`, timeout: 5 }] });
  return writeFileSync6(join11(hookDir, "plugin.json"), JSON.stringify({ name: "paprika-loop-hooks", version: "0.0.1" }, null, 2) + `
`), writeFileSync6(join11(hookDir, "hooks.json"), JSON.stringify({
    "paprika-loop": {
      PreInvocation: [{ type: "command", command: `test -f '${join11(cwd, "paprika-loop", ".revision")}' && exec ${HOOK2} || echo '{}'`, timeout: 5 }],
      PreToolUse: preToolUse
    }
  }, null, 2) + `
`), () => {
    if (rmSync5(hookDir, { recursive: !0, force: !0 }), addedPlugin)
      rmSync5(stagedPlugin, { recursive: !0, force: !0 });
    if (!hadPlugins && existsSync8(pluginsDir) && !readdirSync7(pluginsDir).length)
      rmSync5(pluginsDir, { recursive: !0, force: !0 });
    if (!hadAgents && existsSync8(agentsDir) && !readdirSync7(agentsDir).length)
      rmSync5(agentsDir, { recursive: !0, force: !0 });
  };
}
function session(o, prompt, systemFile, turns, file, judge, killAt, resume) {
  let plugin = judge || o.builderPlugin !== !1, cmd = !judge && o.builderClaude || o.claude, codex = o.agent === "codex", agy = o.agent === "agy", read = (f) => existsSync8(f) ? readFileSync9(f, "utf8") : "", web = !judge && webGranted(read(join11(o.cwd, "paprika-loop", "PROMPT.md")), read(join11(o.cwd, "LOOK.md"))), system = read(systemFile), filled = fillPrompt(system, turns);
  if (filled !== system)
    systemFile = join11(o.cwd, "paprika-loop", `.system-${judge ? "judge" : "builder"}.md`), writeFileSync6(systemFile, filled);
  if (o.agent === "custom") {
    let adapter = resolveAdapter({ agent: "custom", command: cmd, commandTemplate: o.commandTemplate });
    return runAdapterCommand(adapter, {
      cwd: o.cwd,
      prompt,
      model: o.model,
      systemPromptFile: systemFile,
      systemPromptText: filled,
      turns,
      readOnly: judge,
      allowWeb: web,
      plugin,
      pluginDir: o.pluginDir,
      resumeSessionId: resume,
      timeoutMs: Math.max(1000, killAt - Date.now()),
      command: cmd,
      commandTemplate: o.commandTemplate
    }, { streamFile: file }).then((res) => {
      let scored = res.text && VERDICT_END.test(res.text.trimEnd().split(`
`).at(-1)) ? res.text : null, limit = res.rateLimited ? res.rateLimitMessage ?? "rate limit" : null;
      return {
        ok: res.ok,
        text: res.text,
        scored,
        turns: res.turns,
        tokens: res.tokens,
        costUsd: typeof res.costUsd === "number" ? res.costUsd : 0,
        limit,
        retryableLimit: limit !== null && !isNonRetryableUsageLimit(limit),
        sessionId: res.sessionId
      };
    });
  }
  let cleanup = agy ? stageAgySession(o.cwd, plugin, o.pluginDir, judge) : () => {}, agyPrompt = agy && !resume ? `${readFileSync9(systemFile, "utf8").trim()}

${judge ? `You are a read-only judge: do not edit files, run shell commands, or call publish.

` : `Do not call publish.

`}${prompt}` : prompt, timeoutS = Math.max(30, Math.round((killAt - Date.now()) / 1000)), bundled = existsSync8(join11(ROOT2, "src", "cli.js")), serverArgs = bundled ? [join11(ROOT2, "src", "cli.js"), "serve"] : ["run", join11(ROOT2, "src", "cli.ts"), "serve"], effort = judge && resume ? "low" : o.reasoningEffort, cliBin = commandBin2(o.claude), args = codex ? [
    "exec",
    ...resume ? ["resume"] : [],
    "--json",
    "--ignore-user-config",
    "-c",
    'approval_policy="never"',
    ...web ? [] : ["-c", 'web_search="disabled"'],
    "-c",
    `sandbox_mode="${judge ? "read-only" : "workspace-write"}"`,
    ...plugin ? [
      "-c",
      `mcp_servers.paprika={command="${bundled ? "node" : "bun"}",args=${JSON.stringify(serverArgs)},env_vars=${JSON.stringify([...CODEX_MCP_ENV_VARS])},tool_timeout_sec=180,default_tools_approval_mode="approve",disabled_tools=["publish"]}`
    ] : ["-c", "mcp_servers.paprika.enabled=false"],
    ...effort ? ["-c", `model_reasoning_effort="${effort}"`] : [],
    ...o.model ? ["--model", o.model] : [],
    ...resume ? [resume] : [],
    `${filled}

${prompt}

This session ends at ${new Date(killAt).toISOString().slice(11, 19)} UTC. ${resume ? "Write the verdict immediately using the evidence you already collected." : judge ? "Prioritize checks needed to score the brief, and finish the verdict before the cutoff." : "Wrap up edits and write the handoff before the cutoff."} Pass the project's absolute path as cwd to paprika tools. Re-read paprika-loop/PROMPT.md before each new improvement or before scoring, since the user may edit it during this session. Do not publish.`
  ] : agy ? [
    "-p",
    agyPrompt,
    "--output-format",
    "stream-json",
    "--dangerously-skip-permissions",
    "--print-timeout",
    `${timeoutS}s`,
    ...o.model ? ["--model", o.model] : [],
    ...!plugin ? ["--settings", AGY_NO_PLUGIN2] : [],
    ...resume ? ["--resume", resume] : []
  ] : [
    "-p",
    prompt,
    "--output-format",
    "stream-json",
    "--verbose",
    "--max-turns",
    String(turns),
    "--permission-mode",
    "acceptEdits",
    "--allowedTools",
    web ? `${ALLOWED2},WebSearch,WebFetch` : ALLOWED2,
    "--append-system-prompt-file",
    systemFile,
    "--disallowedTools",
    judge ? JUDGE_DISALLOWED2 : NO_PUBLISH2,
    ...o.model ? ["--model", o.model] : [],
    "--settings",
    SETTINGS(plugin),
    ...plugin && o.pluginDir ? ["--plugin-dir", o.pluginDir] : [],
    ...resume ? ["--resume", resume] : []
  ], { CLAUDECODE, CLAUDE_CODE_ENTRYPOINT, ...env } = process.env;
  if (codex && o.codexApiAlias)
    env.CODEX_API_KEY = envKey(env, "OPENAI_API_KEY")?.value;
  if (turns > 40 && !env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE)
    env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE = "30";
  return new Promise((resolve) => {
    let [bin, ...pre] = codex ? [o.codex ?? (isCodexBin2(cliBin) ? cliBin : "codex")] : cmd.split(" ").filter(Boolean), proc = spawn3(bin, [...pre, ...args], { cwd: o.cwd, env, stdio: ["ignore", "pipe", "pipe"] }), out = createWriteStream3(file), buf = "", text = "", scored = null, result = null, err = "", done = !1, exit, sessionId, codexLimit = null, codexTurns = 0, codexTokens = 0, agyText = /* @__PURE__ */ new Map, agyResponses = /* @__PURE__ */ new Set, noteText = (t) => {
      if (t)
        text = t;
      if (t && VERDICT_END.test(t.trimEnd().split(`
`).at(-1)))
        scored = t;
    }, line = (l) => {
      let msg;
      try {
        msg = JSON.parse(l);
      } catch {
        return;
      }
      if (codex) {
        if (msg?.type === "thread.started")
          sessionId = msg.thread_id;
        if (msg?.type === "item.completed" && msg.item?.type === "agent_message")
          msg = { type: "assistant", message: { content: [{ type: "text", text: msg.item.text }] } };
        else if (msg?.type === "turn.completed")
          codexLimit = null, codexTurns++, codexTokens += (msg.usage?.input_tokens ?? 0) + (msg.usage?.output_tokens ?? 0), msg = { type: "result", num_turns: codexTurns };
        else if (msg?.type === "turn.failed" || msg?.type === "error") {
          let message = msg.error?.message ?? msg.message ?? "";
          if (isRateLimitError(message))
            codexLimit = message;
          if (msg.type === "turn.failed")
            msg = { type: "result", num_turns: codexTurns + 1, is_error: !0 };
        }
      } else if (agy || msg?.event) {
        if (msg?.event === "init")
          sessionId ??= msg.conversation_id;
        if (msg?.event === "step_update" && msg.step_update?.step_type === "agent_response") {
          let idx = Number(msg.step_update.step_index ?? 0);
          if (typeof msg.step_update.text_delta === "string")
            agyText.set(idx, (agyText.get(idx) ?? "") + msg.step_update.text_delta);
          if (msg.step_update.state === "DONE") {
            agyResponses.add(idx);
            let t = (agyText.get(idx) ?? "").trim();
            if (t)
              noteText(t);
            if (agyResponses.size > turns)
              proc.kill("SIGTERM");
          }
        }
        if (msg?.event === "result" && msg.result) {
          if (result = msg.result, sessionId ??= msg.result.conversation_id, typeof msg.result.response === "string" && msg.result.response.trim())
            noteText(msg.result.response);
          exit ??= setTimeout(() => proc.kill("SIGTERM"), o.exitMs ?? EXIT_MS);
        }
        return;
      }
      if (msg?.type === "system" && msg.subtype === "init")
        sessionId ??= msg.session_id;
      if (msg?.type === "assistant" && !msg.parent_tool_use_id && !msg.error) {
        let t = (msg.message?.content ?? []).filter((b) => b.type === "text").map((b) => b.text).join(`
`);
        noteText(t);
      }
      if (msg?.type === "result")
        result = msg, exit ??= setTimeout(() => proc.kill("SIGTERM"), o.exitMs ?? EXIT_MS);
    };
    proc.stdout.setEncoding("utf8").on("data", (chunk) => {
      if (done)
        return;
      out.write(chunk), buf += chunk;
      let parts = buf.split(`
`);
      buf = parts.pop(), parts.forEach(line);
    }), proc.stderr.on("data", (d) => {
      err += d.toString();
    });
    let timer = setTimeout(() => proc.kill("SIGTERM"), Math.max(killAt - Date.now(), 1000)), finish = () => {
      if (done)
        return;
      if (done = !0, clearTimeout(timer), clearTimeout(exit), buf)
        line(buf);
      if (out.end(), cleanup(), (!result || codex && result.is_error) && err.trim())
        console.error(`paprika-loop: ${err.trim().split(`
`).at(-1)}`);
      if (agy) {
        let errMsg = String(result?.error ?? (result?.status === "ERROR" ? result?.response : "") ?? ""), limit = result?.status === "ERROR" && isRateLimitError(errMsg) ? errMsg || "usage limit" : null;
        resolve({ ok: !!result, text, scored, turns: agyResponses.size || result?.num_turns || 0, tokens: sumAgy(result?.usage), costUsd: 0, limit, retryableLimit: limit !== null && !isNonRetryableUsageLimit(limit), sessionId });
        return;
      }
      let claudeLimit = result?.is_error && (result.api_error_status === 429 || isRateLimitError(String(result.result ?? ""))) ? String(result.result || "usage limit") : null, limit = codex ? codexLimit : claudeLimit, nonRetryable = limit !== null && (result?.api_error === "usage_limit_reached" || isNonRetryableUsageLimit(limit));
      resolve({
        ok: !!result && (!codex || !result.is_error),
        text,
        scored,
        turns: result?.num_turns ?? 0,
        tokens: codex ? codexTokens : sum(result?.modelUsage),
        costUsd: result?.total_cost_usd ?? 0,
        limit,
        retryableLimit: limit !== null && !nonRetryable,
        sessionId
      });
    };
    proc.on("exit", () => {
      if (result)
        finish();
    }), proc.on("error", (error) => {
      err += error.message, finish();
    }), proc.on("close", finish);
  });
}
function loopBilling(agent, useApi, env = process.env, home = homedir5()) {
  let setup = {
    claude: "ANTHROPIC_API_KEY",
    codex: "CODEX_API_KEY or OPENAI_API_KEY",
    agy: 'GEMINI_API_KEY and "modelProvider": "gemini" in ~/.gemini/antigravity-cli/settings.json',
    custom: "provider API key configured for the custom agent command"
  }, fail = () => {
    throw Error(missingKey(agent, setup[agent]));
  }, apiName, codexAlias = !1;
  if (agent === "agy") {
    let provider;
    try {
      provider = JSON.parse(readFileSync9(join11(home, ".gemini", "antigravity-cli", "settings.json"), "utf8"))?.modelProvider;
    } catch {}
    if (provider === "gemini") {
      if (apiName = envKey(env, "GEMINI_API_KEY")?.name, !apiName)
        fail();
    }
  } else if (agent === "codex")
    apiName = envKey(env, "CODEX_API_KEY", ...useApi ? ["OPENAI_API_KEY"] : [])?.name, codexAlias = apiName === "OPENAI_API_KEY";
  else if (agent === "claude")
    apiName = envKey(env, "ANTHROPIC_API_KEY")?.name;
  if (!apiName && useApi)
    fail();
  return {
    text: apiName ? `Agent billing (${agent}): provider API via ${apiName}.` : `Agent billing (${agent}): managed by the CLI's sign-in or configuration; billing type not verified.`,
    codexAlias
  };
}
async function loop(opts) {
  let agent = resolveAgent2(opts), billing = loopBilling(agent, opts.billing === "api");
  console.log(`paprika-loop: ${billing.text}`);
  let loopSkill = opts.twoD ? "paprika-loop-2d" : "paprika-loop", prompts = join11(ROOT2, "skills", loopSkill);
  if (!existsSync8(join11(prompts, "builder.md")) && existsSync8(join11(ROOT2, "skills.tar.gz"))) {
    let unpackedPrompts = join11(opts.cwd, "paprika-loop", ".prompts");
    extractTarGz(join11(ROOT2, "skills.tar.gz"), unpackedPrompts, (rel) => rel.startsWith(`${loopSkill}/`)), prompts = join11(unpackedPrompts, loopSkill);
  }
  let o = {
    builderTurns: 150,
    judgeTurns: 20,
    claude: agent === "agy" ? "agy" : "claude",
    idleStop: !1,
    builderPrompt: join11(prompts, "builder.md"),
    judgePrompt: join11(prompts, "judge.md"),
    pluginDir: ROOT2.includes(`${sep3}plugins${sep3}cache${sep3}`) ? void 0 : ROOT2,
    ...opts,
    agent,
    codexApiAlias: billing.codexAlias
  }, minIteration = o.minIterationMinutes ?? (agent === "codex" ? 1 : o.builderTurns > 40 ? 15 : 5), dir = join11(o.cwd, "paprika-loop"), progress = join11(dir, "PROGRESS.md"), status = join11(dir, "loop.json"), promptFile = join11(dir, "PROMPT.md"), lessons = join11(dir, "LESSONS.md"), handoff = (n = 0, verdict = "") => writeFileSync6(join11(dir, "LATEST.md"), latestOf(readFileSync9(progress, "utf8"), lessonsWith(lessons, n, verdict))), brief = () => existsSync8(promptFile) ? readFileSync9(promptFile, "utf8") : "";
  mkdirSync7(dir, { recursive: !0 });
  let ignore = join11(dir, ".gitignore"), ignored = existsSync8(ignore) ? readFileSync9(ignore, "utf8") : `*.jsonl
`, more = [".revision*", ".system-*", ".prompts/"].filter((l) => !new RegExp(`^${l.replace(/[.*]/g, (c) => c === "*" ? "\\*" : "\\.")}$`, "m").test(ignored));
  if (more.length)
    writeFileSync6(ignore, `${ignored.trimEnd()}
${more.join(`
`)}
`);
  let before = existsSync8(status) ? JSON.parse(readFileSync9(status, "utf8")) : {}, previous = existsSync8(promptFile) ? readFileSync9(promptFile, "utf8") : null;
  if (previous?.trim() !== o.prompt.trim())
    writeFileSync6(promptFile, o.prompt.trim() + `
`);
  if (!existsSync8(progress))
    writeFileSync6(progress, "# Progress\n\nThe request is in PROMPT.md. Each session of the loop appends one section here: a builder's `## Iteration n` (Did, Saw, Next, Open) and the judge's `### Judge n` (its scores, Next). LATEST.md holds the last of each, rewritten by the loop after every session; the next builder reads the latest Judge's Next there first.\n");
  handoff();
  let revision = join11(dir, ".revision"), lastPrompt = before.brief ?? previous ?? brief(), seen = "", written = null, fresh = () => {
    rmSync5(revision, { force: !0 }), seen = brief(), written = null;
  };
  if (watchFile2(promptFile, { interval: 1000 }, () => {
    let now = brief();
    if (written !== null && !existsSync8(revision))
      seen = written;
    let changes = diffLines(seen, now);
    if (!changes) {
      rmSync5(revision, { force: !0 }), written = null;
      return;
    }
    writeFileSync6(revision, `paprika-loop/PROMPT.md changed while this session runs; what changed is what the person wants next:
${changes}
`), written = now;
  }).unref(), spawnSync3("git", ["rev-parse", "--is-inside-work-tree"], { cwd: o.cwd, stdio: "ignore" }).status !== 0)
    git(o.cwd, "init", "-q");
  let start = Date.now(), deadline = start + o.minutes * 60000, { builderCapMs, judgeCapMs, initialJudgeReserveMs, minJudgeReserveMs, maxJudgeReserveMs, verdictMs, minBuildMs } = codexBudgets2(o), codexJudgeReserve = initialJudgeReserveMs, sessionDeadline = (judge) => {
    if (o.agent !== "codex")
      return deadline + GRACE_MS;
    let now = Date.now(), remaining = deadline - now, judgeShare = remaining >= codexJudgeReserve + minBuildMs ? codexJudgeReserve : remaining * 0.4, budget = judge ? Math.min(judgeCapMs, remaining) : Math.min(builderCapMs, remaining - judgeShare);
    return now + budget;
  }, iterations = before.iterations ?? [], earlier = iterations.length, best = before.best ?? null, stale = 0, crashes = 0, stopped = "", briefFrom = 0, midLimitRetries = 0, maxRateLimitRetries = Math.max(0, o.maxRateLimitRetries ?? 3), rateLimitBaseMs = o.rateLimitBaseMs ?? 2000, rateLimitMaxMs = o.rateLimitMaxMs ?? 60000, sleep = o.sleep ?? ((ms) => new Promise((r) => setTimeout(r, ms))), sessionWithBackoff = async (promptText, systemFile, turns, streamFile, judge, getDeadline, resume) => {
    let attempt = 0;
    while (!0) {
      let res = await session(o, promptText, systemFile, turns, streamFile, judge, getDeadline(), resume);
      if (!res.limit || !res.retryableLimit || !judge && res.turns > 1 || attempt >= maxRateLimitRetries)
        return res;
      let waitMs = computeRateLimitBackoffMs(attempt, rateLimitBaseMs, rateLimitMaxMs);
      if (Date.now() + waitMs >= deadline)
        return res;
      attempt++, await sleep(waitMs);
    }
  };
  if (best && spawnSync3("git", ["cat-file", "-e", `${best.commit}^{commit}`], { cwd: o.cwd }).status !== 0)
    best = null, spawnSync3("git", ["tag", "-d", "paprika-loop/best"], { cwd: o.cwd, stdio: "ignore" });
  let save = () => writeJson2(status, { deadline: new Date(deadline).toISOString(), minutes: o.minutes, model: o.model ?? null, iterations, best, brief: lastPrompt });
  save();
  let firstN = (iterations.at(-1)?.n ?? 0) + 1;
  for (let n = firstN;Date.now() < deadline && (n === firstN || (deadline - Date.now()) / 60000 >= minIteration); n++) {
    let t0 = Date.now(), left = Math.round((deadline - t0) / 60000);
    if (o.agent === "codex" && n !== firstN && deadline - t0 < codexJudgeReserve + minBuildMs)
      break;
    let head0 = spawnSync3("git", ["rev-parse", "-q", "--verify", "HEAD"], { cwd: o.cwd, encoding: "utf8" }).stdout.trim() || EMPTY_TREE(o.cwd), now = brief(), changes = diffLines(lastPrompt, now);
    if (lastPrompt = now, changes)
      writeFileSync6(progress, readFileSync9(progress, "utf8").trimEnd() + `

## The request changed

paprika-loop/PROMPT.md changed before session ${n}; the Next lists above were written before it. Changed lines:
${changes}
`), handoff();
    if (changes)
      briefFrom = iterations.length;
    let last3 = iterations.slice(briefFrom).filter((i) => i.score !== null).slice(-3), flat = last3.length === 3 && last3.every((i) => i.score === last3[0].score) ? ` The last three judges (iterations ${last3[0].n} to ${last3[2].n}) each scored ${last3[0].score}: what those sessions changed did not move the score.` : "";
    fresh();
    let b = await sessionWithBackoff(BUILDER_PROMPT(n, left, iterations.length === 0, !!changes, flat, new Date(deadline).toISOString().slice(11, 16)), o.builderPrompt, o.builderTurns, join11(dir, `stream-${n}.jsonl`), !1, () => sessionDeadline(!1));
    if (b.ok)
      crashes = 0;
    else if (++crashes > 1) {
      console.error("paprika-loop: two sessions in a row ended without a result; stopping");
      break;
    }
    if (b.limit && b.turns <= 1) {
      stopped = b.limit;
      break;
    }
    if (!b.limit)
      midLimitRetries = 0;
    if (!new RegExp(`^## Iteration ${n}\\b`, "m").test(readFileSync9(progress, "utf8")))
      writeFileSync6(progress, readFileSync9(progress, "utf8").trimEnd() + `

## Iteration ${n}

${b.text.trim() || "(no reply)"}
`);
    if (handoff(), existsSync8(join11(o.cwd, "node_modules")) && spawnSync3("git", ["check-ignore", "-q", "node_modules"], { cwd: o.cwd }).status !== 0)
      writeFileSync6(join11(o.cwd, ".gitignore"), (existsSync8(join11(o.cwd, ".gitignore")) ? readFileSync9(join11(o.cwd, ".gitignore"), "utf8").trimEnd() + `
` : "") + `node_modules
`);
    if (spawnSync3("git", ["ls-files", "--error-unmatch", "node_modules"], { cwd: o.cwd, stdio: "ignore" }).status === 0)
      git(o.cwd, "rm", "-r", "-q", "--cached", "node_modules");
    git(o.cwd, "add", "-A");
    let changed = spawnSync3("git", ["diff", "--cached", "--quiet", head0, "--", ".", ":!paprika-loop"], { cwd: o.cwd }).status === 1;
    if (spawnSync3("git", ["diff", "--cached", "--quiet"], { cwd: o.cwd }).status === 1)
      git(o.cwd, "commit", "-qm", `paprika-loop ${n}: ${(b.text.split(`
`).find((l) => l.trim()) ?? "iteration").trim().slice(0, 72)}`);
    let commit = changed ? git(o.cwd, "rev-parse", "--short", "HEAD") : null, it = { n, turns: b.turns, tokens: b.tokens, costUsd: b.costUsd, minutes: 0, commit, score: null, judgeTurns: 0, judgeTokens: 0 };
    if (iterations.push(it), b.limit) {
      if (b.retryableLimit && midLimitRetries < maxRateLimitRetries) {
        let waitMs = computeRateLimitBackoffMs(midLimitRetries, rateLimitBaseMs, rateLimitMaxMs);
        if (Date.now() + waitMs < deadline) {
          midLimitRetries++, it.minutes = Math.round((Date.now() - t0) / 6000) / 10, save(), await sleep(waitMs);
          continue;
        }
      }
      stopped = b.limit, it.minutes = Math.round((Date.now() - t0) / 6000) / 10, save();
      break;
    }
    if (!changed && ++stale > 1 && o.idleStop) {
      it.minutes = Math.round((Date.now() - t0) / 6000) / 10, save(), console.error("paprika-loop: two sessions in a row changed nothing; stopping");
      break;
    }
    if (changed) {
      stale = 0, fresh();
      let judged = briefKey(brief()), judgeStarted = Date.now(), judgeDeadline = sessionDeadline(!0), inspectionDeadline = o.agent === "codex" && judgeDeadline - judgeStarted >= verdictMs * 3 ? judgeDeadline - verdictMs : judgeDeadline, history = judged === briefKey(now) ? reviewHistory(o.cwd, iterations.slice(briefFrom)) : "", j = await sessionWithBackoff(JUDGE_PROMPT(n) + history, o.judgePrompt, o.judgeTurns, join11(dir, `judge-stream-${n}.jsonl`), !0, () => inspectionDeadline), codexCanFinish = o.agent === "codex" && Date.now() < judgeDeadline && (j.ok || Date.now() >= inspectionDeadline);
      if ((o.agent === "codex" ? codexCanFinish : j.ok) && !j.limit && j.sessionId && !j.scored) {
        fresh();
        let more = await session(o, VERDICT_PROMPT, o.judgePrompt, 2, join11(dir, `judge-stream-${n}-verdict.jsonl`), !0, o.agent === "codex" ? judgeDeadline : sessionDeadline(!0), j.sessionId), keep = !more.scored && SCORE_LINE.test(j.text) ? { text: j.text } : {};
        if (more.text.trim())
          j = { ...more, ok: !0, turns: j.turns + more.turns, ...more.ok ? {} : { tokens: j.tokens, costUsd: j.costUsd }, ...more.ok && o.agent === "codex" ? { tokens: j.tokens + more.tokens } : {}, ...keep };
      }
      if (o.agent === "codex")
        codexJudgeReserve = Math.min(maxJudgeReserveMs, Math.max(minJudgeReserveMs, Date.now() - judgeStarted + verdictMs));
      if (j.limit) {
        stopped = j.limit, it.minutes = Math.round((Date.now() - t0) / 6000) / 10, save();
        break;
      }
      let verdict = (j.scored ?? j.text).replace(/^#+\s*Judge[^\n]*\n/, "").trim();
      if (writeFileSync6(join11(dir, `judge-${n}.md`), verdict + `
`), writeFileSync6(progress, readFileSync9(progress, "utf8").trimEnd() + `

### Judge ${n}

${verdict || "(no reply)"}
`), handoff(n, verdict), it.judgeTurns = j.turns, it.judgeTokens = j.tokens, it.costUsd += j.costUsd, it.score = Number([...verdict.matchAll(new RegExp(SCORE_LINE, "gm"))].at(-1)?.[1] ?? NaN) || null, it.score !== null && (!best || best.brief !== judged || it.score > best.score))
        best = { n, commit, score: it.score, brief: judged }, git(o.cwd, "tag", "-f", "paprika-loop/best", commit);
      if (git(o.cwd, "add", "-A"), spawnSync3("git", ["diff", "--cached", "--quiet"], { cwd: o.cwd }).status === 1)
        git(o.cwd, "commit", "-qm", `paprika-loop ${n}: judge`);
    }
    it.minutes = Math.round((Date.now() - t0) / 6000) / 10, save();
  }
  unwatchFile2(promptFile), rmSync5(revision, { force: !0 });
  let run = iterations.slice(earlier), cost = run.reduce((s, i) => s + i.costUsd, 0), latest = iterations.findLast((i) => i.commit)?.commit, text = [
    "# paprika-loop report",
    "",
    billing.text,
    "",
    `${run.length} iteration${run.length === 1 ? "" : "s"} in ${Math.round((Date.now() - start) / 60000)} minutes${o.agent === "codex" ? "." : `, $${cost.toFixed(2)}.`}`,
    "",
    "| n | min | turns | tokens | commit | score |",
    "|---|---|---|---|---|---|",
    ...run.map((i) => `| ${i.n} | ${i.minutes} | ${i.turns} | ${i.tokens} | ${i.commit ?? "none"} | ${i.score ?? "-"} |`),
    "",
    best ? `Best: iteration ${best.n} at ${best.commit} (score ${best.score}), tagged paprika-loop/best${latest && latest !== best.commit ? `; the latest is ${latest}. \`git checkout paprika-loop/best\` shows the best one` : ""}.` : "No iteration was scored.",
    ...stopped ? [`Stopped early: the API refused a session for a usage limit ("${stopped}").`] : [],
    "The agents' notes are in paprika-loop/PROGRESS.md."
  ].join(`
`);
  if (stopped)
    console.error(`paprika-loop: stopped, usage limit: ${stopped}`);
  return writeFileSync6(join11(dir, "REPORT.md"), text + `
`), { iterations, best, text };
}
var PLUGIN_TOOL2 = "mcp__plugin_paprika3d_paprika__", ALLOWED2, NO_PUBLISH2, JUDGE_DISALLOWED2, AGY_JUDGE_BLOCK2 = "write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content|sed_file|notebook_edit|run_command", NO_PLUGIN, AGY_NO_PLUGIN2, GRACE_MS = 300000, EXIT_MS = 1e4, commandBin2 = (command) => command?.trim().split(/\s+/)[0], isCodexBin2 = (bin) => !!bin && /^codex(?:\.|$)/i.test(basename4(bin)), ROOT2, HOOK2, SETTINGS = (plugin) => JSON.stringify({ ...plugin ? {} : NO_PLUGIN, hooks: { PostToolUse: [{ hooks: [{ type: "command", command: `test -f "\${CLAUDE_PROJECT_DIR:-.}/paprika-loop/.revision" && exec ${HOOK2} || true`, timeout: 5 }] }] } }), BUILDER_PROMPT = (n, left, first, changed, flat = "", ends = "") => `This is session ${n} of a loop that builds the request in paprika-loop/PROMPT.md; about ${left} minutes of the loop are left${ends ? ` (it ends at ${ends} UTC)` : ""}, and this session does as many of the improvements as fit in it. First read paprika-loop/LATEST.md (the last builder's section and the last judge's verdict; PROGRESS.md holds every session's, for history) and run \`git log --oneline -5\`. ${first ? "Nothing is built yet: write the page whole and as impressive as you can make it from the request, risks welcome, then run and polish it with the tools." : `The latest "Judge" section's Next list is the judge's three next improvements; the tools show what each change did.`}${changed ? " paprika-loop/PROMPT.md changed since the last session: LATEST.md shows the changed lines, and the Judge's Next list was written before them." : ""}${flat} Then append a section \`## Iteration ${n}\` to paprika-loop/PROGRESS.md with four short parts: Did, Saw (the look's numbers and fault lines), Next, Open. Write it while you still have room, then stop: no summary.`, JUDGE_PROMPT = (n) => `You judge session ${n} of a loop that builds the request in paprika-loop/PROMPT.md. Read it and paprika-loop/LATEST.md (PROGRESS.md holds every session's section), open the page with the \`open\` tool and judge it as your instructions say. Reply with a section the next builder will read: the scores from 1 to 10, one line each with the evidence in the page's own object names; then "Next:" and the three improvements your instructions ask for, concrete enough to start on (each checked against the last Iteration's Did and Open: what was done there is not asked again, and what its Open records as found nothing or impossible needs a different way); then, on its own last line, \`SCORE: n\` with the mean to one decimal.`, VERDICT_PROMPT = "Your turns are up. Write the verdict now from what you saw: the score lines, Next, and `SCORE: n` on the last line.", SCORE_LINE, VERDICT_END, EMPTY_TREE = (cwd) => spawnSync3("git", ["hash-object", "-t", "tree", "--stdin"], { cwd, input: "", encoding: "utf8" }).stdout.trim(), LESSON_LINE, LESSONS_KEPT = 20, lines2 = (s) => s.split(`
`).map((l) => l.trimEnd()).filter(Boolean), briefKey = (s) => createHash4("sha1").update(lines2(s).join(`
`)).digest("hex").slice(0, 12), sum = (usage = {}) => Object.values(usage).reduce((n, u) => n + (u.inputTokens ?? 0) + (u.outputTokens ?? 0) + (u.cacheReadInputTokens ?? 0) + (u.cacheCreationInputTokens ?? 0), 0), sumAgy = (u) => !u ? 0 : (u.input_tokens ?? 0) + (u.output_tokens ?? 0) + (u.thinking_tokens ?? 0) + (u.cache_read_tokens ?? 0), git = (cwd, ...args) => {
  let r = spawnSync3("git", args, { cwd, encoding: "utf8" });
  if (r.status !== 0)
    throw Error(`git ${args[0]}: ${r.stderr.trim()}`);
  return r.stdout.trim();
}, writeJson2 = (file, data) => {
  writeFileSync6(`${file}.tmp`, JSON.stringify(data, null, 2) + `
`), renameSync5(`${file}.tmp`, file);
};
var init_loop2 = __esm(() => {
  init_skills_pack();
  init_agent();
  init_enterprise();
  ALLOWED2 = `Bash,Edit,Write,Read,Glob,Grep,${PLUGIN_TOOL2}*`, NO_PUBLISH2 = `${PLUGIN_TOOL2}publish`, JUDGE_DISALLOWED2 = `Edit,Write,NotebookEdit,Bash,${NO_PUBLISH2}`, NO_PLUGIN = { enabledPlugins: { "paprika3d@paprika3d": !1, "paprika3d@paprika3d-dev": !1 } }, AGY_NO_PLUGIN2 = JSON.stringify({ plugins: { paprika3d: { enabled: !1 } } });
  ROOT2 = join11(import.meta.dirname, ".."), HOOK2 = existsSync8(join11(ROOT2, "hooks", "revision.js")) ? `node '${join11(ROOT2, "hooks", "revision.js")}'` : `bun run '${join11(ROOT2, "hooks", "revision.ts")}'`;
  SCORE_LINE = /^[\s*_`]*SCORE:\**\s*(\d+(?:\.\d+)?)/m, VERDICT_END = /^[\s*_`]*SCORE:\**\s*\d+(?:\.\d+)?(?:\s*\/\s*10)?[\s*_`.]*$/;
  LESSON_LINE = /^[\s*_`-]*Lessons?:[\s*_`]*(\S.*)$/gm;
});

import { existsSync as existsSync9, readFileSync as readFileSync10 } from "fs";
import { join as join12, resolve as resolve7 } from "path";
import { spawnSync as spawnSync4 } from "child_process";

import { existsSync, lstatSync, mkdirSync, readFileSync, realpathSync } from "node:fs";
import { harnessDir, harnessHome, locked } from "./state.js";

import { createHash } from "node:crypto";
var digest = (bytes) => createHash("sha256").update(bytes).digest("hex");
var CHUNK = Buffer.allocUnsafe(65536);

import { dirname, isAbsolute, join } from "node:path";
import { createHash as createHash2 } from "node:crypto";
var OPS = ["==", "!=", "<", "<=", ">", ">=", "in", "exists"], FILE = "game-contract.json", MAX_FRAMES = 600, MAX_ACTION_FRAMES = MAX_FRAMES, SAFE_KEYPOINT_ID = /^[a-z0-9][a-z0-9._-]{0,63}$/i, VIEWPORT = { width: 1280, height: 800 }, VIEWPORTS = { phone: [390, 844, 3], tablet: [820, 1180, 2], laptop: [1440, 900, 2], desktop: [1920, 1080, 1] };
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
var ACTION_KINDS = ["key", "mouse", "touch", "wait", "action"], TEST_KINDS = [...ACTION_KINDS, "state", "until", "wheel", "scroll", "resize", "pad"];
var HAND_EDITED = `${FILE} was changed by hand; run \`contract\` again with the user's prompt`, issuedFile = () => join(harnessHome(), "issued.json"), isObj = (x) => !!x && typeof x === "object" && !Array.isArray(x), isCount = (x) => Number.isInteger(x) && x >= 0, isPositiveNumber = (x) => typeof x === "number" && Number.isFinite(x) && x > 0, isSafeKeypointId = (id, tests) => {
  if (id.includes(".."))
    return !1;
  if (!tests)
    return SAFE_KEYPOINT_ID.test(id);
  return id.length <= 128 && id.trim().length > 0 && !id.startsWith(".") && !/[\\/\x00-\x1f\x7f]/.test(id);
};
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
var REPEATED = "holds expectVisual, or a key inside one, twice in one object, where JSON keeps only the last: keep one of each", REPLAY_KEYS = ["viewport", "device", "buffer", "camera", "frame", "software"], isReplay = (r) => isObj(r) && Object.keys(r).every((key) => REPLAY_KEYS.includes(key)) && Array.isArray(r.viewport) && r.viewport.length === 3 && r.viewport.every(isPositiveNumber) && (r.device === void 0 || r.device === "phone") && Array.isArray(r.buffer) && r.buffer.length === 2 && r.buffer.every((n) => isCount(n) && n > 0) && (r.camera === "perspective" || r.camera === "orthographic") && isCount(r.frame) && typeof r.software === "boolean";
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
var canonical = (x) => Array.isArray(x) ? `[${x.map(canonical).join(",")}]` : isObj(x) ? `{${Object.keys(x).sort().map((k) => `${JSON.stringify(k)}:${canonical(x[k])}`).join(",")}}` : JSON.stringify(x), hashOf = (c) => createHash2("sha256").update(canonical(c)).digest("hex"), isTime = (x) => typeof x === "string" && !Number.isNaN(Date.parse(x)), isPair = (x) => typeof x.hash === "string" && /^[0-9a-f]{64}$/.test(x.hash) && isTime(x.issued), isIssued = (r) => isObj(r) && typeof r.project === "string" && !!r.project && (r.pending === void 0 ? isPair(r) : isObj(r.pending) && isPair(r.pending) && Object.keys(r.pending).every((k) => k === "hash" || k === "issued") && (isPair(r) || r.hash === null && r.issued === null));
function readIssued() {
  let text;
  try {
    text = readFileSync(issuedFile(), "utf8");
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
function loadContract(cwd, opts = {}) {
  return loadChecks(cwd, opts).contract;
}

class MissingChecks extends Error {
}
function loadChecks(cwd, opts = {}) {
  let project = realpathSync(cwd), file = opts.file ?? FILE, path = join(project, file);
  if (!existsSync(path))
    throw new MissingChecks(file === FILE ? `no ${FILE} in ${project}; run \`contract\` with the user's prompt` : `no ${file} in ${project}`);
  let bytes = readFileSync(path), text = bytes.toString("utf8"), c;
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
var replayOpen = (c) => ((r) => r && contractViewport(r))(c.keypoints.find((k) => k.replay)?.replay);
function loadExternalContract(absPath) {
  if (typeof absPath !== "string" || !absPath.trim() || !isAbsolute(absPath))
    throw Error(`external contract path must be an absolute path: ${JSON.stringify(absPath)}`);
  if (!existsSync(absPath))
    throw Error(`external contract not found: ${absPath}`);
  let raw;
  try {
    raw = readFileSync(absPath, "utf8");
  } catch (e) {
    throw Error(`external contract ${absPath} could not be read: ${e.message}`);
  }
  let c;
  try {
    c = JSON.parse(raw);
  } catch (e) {
    throw Error(`external contract ${absPath} is not valid JSON: ${e.message}`);
  }
  let errs = validateContract(c, { tests: !1 });
  if (errs.length)
    throw Error(`external contract ${absPath} is not valid:
${errs.join(`
`)}`);
  return c;
}
var show = (v) => {
  let s = v === void 0 ? "nothing" : JSON.stringify(v) ?? String(v);
  return s.length > 200 ? `${s.slice(0, 200)}…` : s;
};
function pageOf(url) {
  let u = new URL(url), path = u.pathname.replace(/\/index\.html$/, "/");
  return (["127.0.0.1", "localhost"].includes(u.hostname) ? path : u.origin + path) + u.search;
}
var pathOf = (page) => /^https?:/.test(page) ? new URL(page).pathname : page.replace(/\?.*$/, ""), queryOf = (page) => {
  let i = page.indexOf("?");
  return i < 0 ? "" : page.slice(i);
};
function onPage(c, page) {
  let elsewhere = {}, here = (k) => !k.page || pathOf(k.page) === pathOf(page) && (!queryOf(k.page) || queryOf(k.page) === queryOf(page));
  for (let k of c.keypoints)
    if (!here(k))
      elsewhere[k.page] = (elsewhere[k.page] ?? 0) + 1;
  let keypoints = c.keypoints.filter(here);
  return { contract: { ...c, keypoints }, elsewhere };
}
var recordedGames = (s) => Object.entries({ ...s.url || s.command || s.server ? { main: { url: s.url, command: s.command, server: s.server } } : {}, ...s.games }).map(([name, g]) => ({ name, ...g })).sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""));
function checkTarget(s, url, command, exact = !1) {
  let named = recordedGames(s).filter((g) => exact ? (g.url ?? void 0) === url && (g.command ?? void 0) === command : (!url || url === g.url) && (command ? command === g.command : !url || !g.command)), from = named.find((g) => g.url || g.command), target = exact ? { url, command } : { url: url ?? from?.url ?? void 0, command: command ?? from?.command ?? void 0 };
  return { mine: named.filter((g) => (g.url ?? void 0) === target.url && (g.command ?? void 0) === target.command && (!g.page || !from?.page || g.page === from.page)), target };
}

import { readState } from "./state.js";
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

function isEnterprise(env) {
  if (env && env !== process.env)
    return env.PAPRIKA3D_ENTERPRISE === "1" || env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE === "1" || process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}

import { readState as readState2 } from "./state.js";
if (!import.meta.filename.endsWith(".ts"))
  try {
    (await import("module")).enableCompileCache();
  } catch {}
if (process.argv[2] === "statusline") {
  await Promise.resolve().then(() => init_statusline());
  try {
    await statuslineCommand(process.argv.slice(3));
  } catch (e) {
    console.error(e.message), process.exitCode = 1;
  }
  process.exit(process.exitCode ?? 0);
}
function selfInstall() {
  let root = join12(import.meta.dirname, ".."), enterprise = isEnterprise(), run = (cmd) => {
    if (spawnSync4(cmd[0], cmd.slice(1), { cwd: root, stdio: ["ignore", 2, 2] }).status !== 0)
      console.error(`paprika3d: ${cmd.join(" ")} failed in ${root}`), process.exit(1);
  };
  if (!existsSync9(join12(root, "node_modules", "puppeteer-core"))) {
    if (enterprise)
      console.error(`paprika3d: enterprise mode refuses network self-install (missing node_modules/puppeteer-core in ${root}). Pre-install dependencies in the image or use a bundled build.`), process.exit(1);
    run([process.execPath, "install", "--frozen-lockfile"]);
  }
  if (!existsSync9(join12(root, "runtime", "dist", "index.js")))
    run([process.execPath, "runtime/build.ts"]);
  if (!existsSync9(join12(root, "geo", "dist", "studio.js")))
    run([process.execPath, "geo/build.ts"]);
  if (["fx.js", "fx.d.ts", "navmesh.js"].some((f) => !existsSync9(join12(root, "fx", "dist", f))))
    run([process.execPath, "fx/build.ts"]);
  if (!existsSync9(join12(root, "state", "dist", "physics-worker.js")))
    run([process.execPath, "state/build.ts"]);
  if (["paprika-mp.js", "paprika-mp.d.ts"].some((f) => !existsSync9(join12(root, "mp", "dist", f))))
    run([process.execPath, "mp/build.ts"]);
}
if (import.meta.filename.endsWith(".ts"))
  selfInstall();
var REPO = !1, usageText = async () => {
  await Promise.resolve().then(() => init_usage_consent());
  return `usage: paprika3d <command>
  serve                      the MCP server on stdin/stdout
  statusline [--segment | --json | --codex-mcp] [--cwd DIR] [--session ID] [--plain]
                             render live paprika3d activity for Claude Code, Antigravity or Codex status lines
${rollout ? `  usage status|preview|enable|basic|disable   manage daily usage summaries and opt-in diagnostics
` : ""}  check [--cwd DIR] [--url URL | --command CMD] [--tests] [--contract ABS_PATH] [--strict] [--edit-ref ID --edit-file PATH --edit-time ISO --session ID] [--ci] [--json]
                             rerun the project's saved checks, game-tests.json (its game-contract.json instead, when it has
                             one, unless --tests asks for the saved checks), and exit 1 on failures; a saved visual check
                             replays in a Chrome opened at the size it was saved at; --contract <abs-path> (or PAPRIKA3D_CONTRACT_PATH) and --strict
                             load an external contract strictly in a fresh browser matching its viewport/device, never reuse
                             an open server, and exit 1 unless every keypoint executes and passes; --json adds whether the failing
                             keypoints changed since the check before, for the after-edit hook;
                             PAPRIKA3D_TESTED_WITH=1 ends the plain report with a "Tested with paprika3d" line (never with --json)
${REPO ? `  contract-lint <files...>   check game contract files against the format (no hash check)
  bench --tasks a,b [--runs 1] [--models opus] [--conditions with,without,contract] [--parallel 1] [--run-id ID] [--demand TEXT]
                             run the benchmark grid in /tmp/paprika3d-bench and write bench/out/results-<run-id>.md;
                             --demand adds TEXT to the plugin arms' prompt (with, contract), for models that never pick the plugin up by themselves
` : ""}  swarm (--preset NAME | --prompt TEXT | --prompt-file PATH | --project-dir DIR) [--cwd DIR] [--workers 8] [--waves 2]
        [--minutes N] [--max-waves N] [--target-score N] [--plateau-waves 2] [--agent claude|codex|agy] [--model ID]
        [--billing api] [--reasoning-effort low|medium|high|xhigh] [--max-swarm-usd 25] [--max-agent-usd 4] [--allow-unmetered]
        [--preprod] [--system1] [--decision-url URL] [--no-structural-recheck] [--no-critic-promotion] [--allow-dirty] [--dry-run]
        [--request TEXT]   what this swarm should do to the project, beside its BRIEF.md: every worker of the first wave gets it
        [--prepare-git]    commit an edited BRIEF.md first, and give a game with no git of its own a repository
        [--wave-checkpoint-dir DIR] [--live-dir DIR]   full wave checkpoints; live worker status and wave pictures (default: the run's folder)
                             A swarm on a project writes its run to ~/.paprika3d/swarms/<id>/ unless --cwd names a folder, and
                             Paprika Studio's Swarms screen shows it.
                             run a multi-agent Paprika Swarm locally (macOS/Linux, Python 3.10+ stdlib only; parallel
                             workers burn tokens much faster than single-agent loop; System 1 models are optional and
                             off by default; disabled in locked-down enterprise builds).
  loop --minutes N (--prompt TEXT | --prompt-file PATH) [--cwd DIR] [--model ID] [--agent claude|agy|codex] [--billing api] [--builder-turns 150] [--judge-turns 20]
       [--2d] [--reasoning-effort low|medium|high|xhigh] [--builder-prompt FILE] [--judge-prompt FILE] [--idle-stop] [--builder-no-plugin] [--claude CMD] [--builder-claude CMD]
                             build the request over N minutes in fresh agent sessions, judged and
                             committed; the agents' notes land in paprika-loop/PROGRESS.md (the paprika-loop skill).
                             --agent agy (auto-selected for gemini-* models) runs Antigravity CLI sessions instead of Claude Code.
                             For Google AI Ultra, sign in with the plan's Google Account in agy first; the loop uses that sign-in.
                             For ChatGPT, run codex login first and choose --agent codex.
                             --billing api requires a provider API key instead of relying on a saved login.
                             The request is kept as paprika-loop/PROMPT.md: edited while the loop runs, the running session
                             gets the changed lines at its next tool call, or rereads the brief between improvements in Codex.
                             --agent codex (auto-selected for gpt-*, astra* and o1/o3/o4 models) uses the wall-clock budget
                             in place of turn caps and Claude command overrides. Astra models and --reasoning-effort xhigh
                             get longer Codex sessions within the same overall budget.
                             --2d uses the paprika-loop-2d builder and judge for 2D games.
                             --builder-prompt and --judge-prompt replace the built-in prompts
                             (builder-scene.md and judge-scene.md rebuild the scene in the pictures in refs/); --idle-stop
                             stops after two sessions in a row that change nothing; by default the loop runs to its time
                             limit; --builder-no-plugin runs the builder without paprika3d (the judge keeps it), the no-plugin arm of an A/B; --claude runs each session through
                             a command ("bun bench/pool.ts claude --" for the bench account pool), and --builder-claude the builder's sessions
                             alone (a sandboxed one, the judge outside it). A session over 40 turns compacts at 30%
                             of its window (CLAUDE_AUTOCOMPACT_PCT_OVERRIDE, unless set).
`;
}, [cmd, ...args] = process.argv.slice(2), flag = (name) => args.includes(name), value = (name) => {
  let i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : void 0;
};
switch (REPO || !["contract-lint", "bench"].includes(cmd) ? cmd : void 0) {
  case "usage": {
    await Promise.resolve().then(() => init_usage_consent());
    try {
      await usageCommand(args);
    } catch (e) {
      console.error(e.message), process.exitCode = 1;
    }
    break;
  }
  case "serve": {
    await Promise.resolve().then(() => init_mcp_serve());
    await serve();
    break;
  }
  case "check": {
    let { allKeypointsExecuted, check } = await import("./server.js"), { drewOn, guarded, openGame, runCheck } = await import("./server.js"), dir = resolve7(value("--cwd") ?? "."), url = value("--url"), command = value("--command"), ci = flag("--ci"), json = flag("--json"), hasContractFlag = flag("--contract"), rawContract = value("--contract"), envContract = process.env.PAPRIKA3D_CONTRACT_PATH?.trim() || void 0, strict = flag("--strict") || hasContractFlag || Boolean(envContract), ref = value("--edit-ref"), edit = ref ? { ref, file: value("--edit-file") ?? "", time: value("--edit-time") ?? (/* @__PURE__ */ new Date()).toISOString(), session: value("--session") ?? "" } : void 0;
    try {
      let footer = process.env.PAPRIKA3D_TESTED_WITH ? (await Promise.resolve().then(() => exports_tested_with)).testedWith(process.env, json) : "", print = (r) => console.log(json ? JSON.stringify({ passed: r.passed, failed: r.failed, changed: r.changed, text: r.text }) : r.text + (r.drew ? `
${r.drew}` : "") + footer);
      if (strict) {
        if (hasContractFlag && (!rawContract || rawContract.startsWith("--")))
          throw Error("--contract requires an absolute path to a contract JSON file");
        let contractPath = hasContractFlag ? rawContract : envContract ?? join12(dir, "game-contract.json"), contract = loadExternalContract(contractPath), vp = contractViewport(contract), runsDir = process.env.PAPRIKA3D_RUNS_DIR?.trim() ? resolve7(process.env.PAPRIKA3D_RUNS_DIR.trim()) : void 0, game = await openGame({
          url,
          command,
          cwd: dir,
          engine: "chromium",
          viewport: { width: vp.width, height: vp.height, deviceScaleFactor: vp.deviceScaleFactor },
          ...vp.device ? { device: vp.device } : {}
        });
        try {
          let own = await guarded(check(game, contract, { cwd: dir, strict: !0, runsDir }), "check", () => game), ok = allKeypointsExecuted(contract, own);
          print({
            passed: own.passed,
            failed: ok ? 0 : Math.max(1, own.failed),
            changed: !1,
            text: own.text,
            drew: drewOn(game).line
          }), await game.close().catch(() => {}), process.exit(ok ? 0 : 1);
        } catch (e) {
          throw await game.close().catch(() => {}), e;
        }
      }
      let s = readState2(dir);
      if (!existsSync9(join12(dir, "game-tests.json")) && !existsSync9(join12(dir, "game-contract.json")))
        print({ passed: 0, failed: 0, changed: !1, text: `No saved checks in ${dir}: no game-tests.json to rerun. \`interact\` with \`expect\` and \`save\` keeps a play as a check that this reruns.` }), process.exit(0);
      let tests = flag("--tests") || void 0, hook = flag("--edit-ref") && flag("--session") && !!(url || command), { mine, target } = checkTarget(s, url, command, hook);
      if (!hook)
        for (let g of mine) {
          if (!g.server)
            continue;
          let r = await askServer(dir, { game: g.name, edit, ci, ...tests && { tests } }, g.server);
          switch (r.kind) {
            case "ok":
              print(r.reply), process.exit(r.reply.failed ? 1 : 0);
            case "cancelled":
              process.exit(0);
            case "gone":
            case "refused":
              continue;
            case "timeout":
            case "error":
              throw Error(r.message ?? (r.kind === "timeout" ? "control socket timed out" : `control socket error${r.status ? ` (${r.status})` : ""}`));
          }
        }
      let saved;
      if (tests ?? (!existsSync9(join12(dir, "game-contract.json")) && existsSync9(join12(dir, "game-tests.json"))))
        try {
          saved = loadContract(dir, { ci: !0, file: "game-tests.json" });
        } catch {}
      if (tests && !target.url && !target.command && saved?.keypoints.some((k) => k.expectVisual))
        throw Error("--tests has saved visual checks to rerun and no page to rerun them on: no `open` is recorded for this project; name the page with --url or --command");
      let viewOn = (page) => saved && page !== void 0 ? replayOpen(onPage(saved, page).contract) : void 0, open = (at) => openGame({
        ...target,
        cwd: dir,
        engine: "chromium",
        ...at && { viewport: { width: at.width, height: at.height, deviceScaleFactor: at.deviceScaleFactor }, ...at.device && { device: at.device } }
      }), first = viewOn(mine.find((g) => (g.url ?? void 0) === target.url && (g.command ?? void 0) === target.command)?.page), game = await open(first), at = viewOn(pageOf(game.url));
      if (JSON.stringify(at) !== JSON.stringify(first))
        await game.close().catch(() => {}), game = await open(at);
      let own = await guarded(runCheck(game, dir, { edit, ci, tests, reload: !1 }), "check", () => game).catch(async (e) => {
        throw await game.close(), e;
      });
      print(own), process.exit(own.failed ? 1 : 0);
    } catch (e) {
      console.error(`paprika3d check: ${e.message}`), process.exit(1);
    }
    break;
  }
  case "contract-lint": {
    if (!args.length)
      console.error(await usageText()), process.exit(1);
    let bad = 0;
    for (let f of args) {
      let errs;
      try {
        errs = validateContract(JSON.parse(readFileSync10(f, "utf8")));
      } catch (e) {
        errs = [e.message];
      }
      if (errs.length)
        bad++, console.error(`${f}:
  ${errs.join(`
  `)}`);
      else
        console.log(`ok ${f}`);
    }
    process.exit(bad ? 1 : 0);
  }
  case "bench": {
    let list = (name, fallback = "") => (value(name) ?? fallback).split(",").filter(Boolean);
    try {
      let { bench } = await Promise.resolve().then(() => (init_run(), exports_run)), path = await bench({
        tasks: list("--tasks"),
        runs: Number(value("--runs") ?? 1),
        models: list("--models", "opus"),
        conditions: list("--conditions", "with,without"),
        parallel: Number(value("--parallel") ?? 1),
        runId: value("--run-id"),
        demand: value("--demand")
      });
      console.log(`results: ${path}`);
    } catch (e) {
      console.error(`paprika3d bench: ${e.message}`), process.exit(1);
    }
    break;
  }
  case "swarm": {
    try {
      await Promise.resolve().then(() => init_swarm());
      if (flag("--adapter-exec"))
        process.exit(await runPublicAdapterExec(args));
      let num = (name) => {
        let v = value(name);
        return v !== void 0 ? Number(v) : void 0;
      }, agent = value("--agent");
      if (agent !== void 0 && agent !== "claude" && agent !== "codex" && agent !== "agy")
        throw Error(`--agent must be claude, codex or agy, not ${agent}`);
      let billing = value("--billing");
      if (flag("--billing") && billing !== "api")
        throw Error("--billing must be api; omit it to use the agent CLI's authentication");
      let effort = value("--reasoning-effort");
      if (flag("--reasoning-effort") && effort !== "low" && effort !== "medium" && effort !== "high" && effort !== "xhigh")
        throw Error("--reasoning-effort must be low, medium, high or xhigh");
      let r = await runSwarmCli({
        preset: value("--preset"),
        title: value("--title"),
        prompt: value("--prompt"),
        promptFile: value("--prompt-file"),
        request: value("--request"),
        cwd: value("--cwd"),
        projectDir: value("--project-dir"),
        workers: num("--workers"),
        waves: num("--waves"),
        minutes: num("--minutes"),
        maxWaves: num("--max-waves"),
        targetScore: num("--target-score"),
        plateauWaves: num("--plateau-waves"),
        agent,
        model: value("--model"),
        billing: billing === "api" ? "api" : void 0,
        reasoningEffort: effort,
        maxTurns: num("--max-turns"),
        maxAgentUsd: num("--max-agent-usd"),
        maxSwarmUsd: num("--max-swarm-usd"),
        allowUnmetered: flag("--allow-unmetered"),
        allowDirty: flag("--allow-dirty"),
        workerTimeoutS: num("--worker-timeout-s"),
        heavyWorkerTimeoutS: num("--heavy-worker-timeout-s"),
        idleTimeoutS: num("--idle-timeout-s"),
        preprod: flag("--preprod"),
        styleSkills: value("--style-skills")?.split(",").map((s) => s.trim()).filter(Boolean),
        wave2Mode: value("--wave2-mode"),
        maxWave2Lanes: num("--max-wave2-lanes"),
        coordinatorDir: value("--coordinator-dir"),
        paprikaBin: value("--paprika-bin"),
        structuralRecheck: !flag("--no-structural-recheck"),
        criticPromotion: !flag("--no-critic-promotion"),
        system1: flag("--system1"),
        decisionUrl: value("--decision-url"),
        decisionToken: value("--decision-token"),
        allowRemoteDecisionUrl: flag("--allow-remote-decision-url"),
        prepareGit: flag("--prepare-git"),
        waveCheckpointDir: value("--wave-checkpoint-dir"),
        liveDir: value("--live-dir"),
        dryRun: flag("--dry-run")
      });
      console.log(r.text), process.exit(r.ok ? 0 : 1);
    } catch (e) {
      console.error(`paprika3d swarm: ${e.message}`), process.exit(1);
    }
    break;
  }
  case "loop": {
    let file = value("--prompt-file"), prompt = value("--prompt") ?? (file ? readFileSync10(file, "utf8") : void 0), minutes = Number(value("--minutes"));
    if (!prompt || !(minutes > 0))
      console.error(await usageText()), process.exit(1);
    let agent = value("--agent");
    if (agent !== void 0 && agent !== "claude" && agent !== "agy" && agent !== "codex")
      console.error(`paprika3d loop: --agent must be claude, agy or codex, not ${agent}`), process.exit(1);
    let billing = value("--billing");
    if (flag("--billing") && billing !== "api")
      console.error("paprika3d loop: --billing must be api; omit it to use the agent CLI's authentication"), process.exit(1);
    let reasoningEffort;
    if (flag("--reasoning-effort")) {
      let effort = value("--reasoning-effort");
      if (effort !== "low" && effort !== "medium" && effort !== "high" && effort !== "xhigh")
        console.error("paprika3d loop: --reasoning-effort must be low, medium, high or xhigh"), process.exit(1);
      reasoningEffort = effort;
    }
    await Promise.resolve().then(() => init_loop2());
    let model = value("--model"), claude = value("--claude"), resolvedAgent = resolveAgent2({ agent, model, claude });
    if (resolvedAgent === "codex" && ["--builder-turns", "--judge-turns", "--claude", "--builder-claude"].some((name) => flag(name)))
      console.error("paprika3d loop: turn caps and Claude command overrides are unavailable with Codex"), process.exit(1);
    if (reasoningEffort && resolvedAgent !== "codex")
      console.error("paprika3d loop: --reasoning-effort is only available with Codex"), process.exit(1);
    let path = (name) => {
      let v = value(name);
      return v ? resolve7(v) : void 0;
    }, opts = {
      cwd: resolve7(value("--cwd") ?? "."),
      prompt,
      minutes,
      model,
      agent: resolvedAgent,
      billing: billing === "api" ? billing : void 0,
      reasoningEffort,
      builderTurns: Number(value("--builder-turns") ?? 150),
      judgeTurns: Number(value("--judge-turns") ?? 20),
      twoD: flag("--2d"),
      builderPrompt: path("--builder-prompt"),
      judgePrompt: path("--judge-prompt"),
      idleStop: flag("--idle-stop") || void 0,
      builderPlugin: !flag("--builder-no-plugin"),
      claude,
      builderClaude: value("--builder-claude")
    };
    for (let k of Object.keys(opts))
      if (opts[k] === void 0)
        delete opts[k];
    try {
      console.log((await loop(opts)).text);
    } catch (e) {
      console.error(`paprika3d loop: ${e.message}`), process.exit(1);
    }
    break;
  }
  default:
    console.error(await usageText()), process.exit(1);
}
