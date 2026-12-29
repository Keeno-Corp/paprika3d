import { createHash, randomUUID } from "node:crypto";
import { constants } from "node:fs";
import { link, lstat, mkdir, open, readdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { platform } from "node:os";
import { join, resolve } from "node:path";
import { harnessHome } from "./state.js";

var LOOPBACK_HOSTS = /* @__PURE__ */ new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
class EnterprisePolicyError extends Error {
  constructor(message) {
    super(message);
    this.name = "EnterprisePolicyError";
  }
}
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
var sameOrigin = (u, other) => {
  try {
    return new URL(other).origin === u.origin;
  } catch {
    return !1;
  }
};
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

var isOff = () => isStrict() || /^(1|true)$/i.test(process.env.DO_NOT_TRACK ?? "") || process.env.PAPRIKA3D_TELEMETRY === "0", off = isOff(), ON = !1, PUBLISHED = !0, FEEDBACK = PUBLISHED && !off, ISSUES = "https://github.com/Keeno-Corp/paprika3d/issues/new", URL2 = "https://paprika3d-telemetry.paprika3d.workers.dev", KEY = "9cf6093e07a2c1cc94161e84dbdb59268440ff04d06b7be9", telemetryDir = () => join(harnessHome(), "telemetry"), run = randomUUID().slice(0, 8), KINDS = ["key", "mouse", "wheel", "resize", "scroll", "touch", "pad", "wait", "clock", "state", "until", "control", "action"], CAP = 5000000, STALE_MS = 600000, MAX_ROWS = 256, MAX_BYTES = 262144, FRAME = 80, DROPPED = 32, ROW_MAX = 4096, SCAN_CHARS = 64000, MAX_FLAGS = 32, MAX_STEPS = 1000, { O_RDONLY, O_WRONLY, O_CREAT, O_EXCL } = constants, O_NOFOLLOW = constants.O_NOFOLLOW ?? 0, O_NONBLOCK = constants.O_NONBLOCK ?? 0, REPORT_BYTES = 65536;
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
var LOCK = ".lock", LOCK_STALE_MS = 1e4, LOCK_WAIT_MS = 3000, TOKEN_BYTES = 64, TOKEN = /^([1-9]\d{0,8})-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/, LOCK_FILE = /^\.lock\.([1-9]\d{0,8})-[0-9a-f-]{36}(?:\.away)?$/, exited = (pid) => {
  try {
    return process.kill(pid, 0), !1;
  } catch (e) {
    return e.code === "ESRCH";
  }
}, holding = /* @__PURE__ */ new Set, abandoned = (held) => {
  let pid = Number(TOKEN.exec(held.text)?.[1] ?? 0);
  return !pid ? Date.now() - held.at > LOCK_STALE_MS : pid === process.pid ? !holding.has(held.text) : exited(pid);
};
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
async function locked(dir, work, fallback) {
  let lock = join(dir, LOCK), token = `${process.pid}-${randomUUID()}`, mine = `${lock}.${token}`, own = () => readOwn(lock, TOKEN_BYTES).then((r) => r?.text === token);
  if (!await writeFile(mine, token, { flag: "wx", mode: 384 }).then(() => !0, () => !1))
    return fallback;
  holding.add(token);
  try {
    try {
      for (let end = Date.now() + LOCK_WAIT_MS;; ) {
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
var VALID_ID = /^[\w-]{8,64}$/, id = "", loading = null;
function installId() {
  if (id)
    return Promise.resolve(id);
  return loading ??= (async () => {
    let dir = telemetryDir(), f = join(dir, "id"), read = () => readOwn(f, 256).then((r) => r === void 0 ? "" : r && r.text.trim()), v = await read();
    if (v === null || VALID_ID.test(v))
      return v ?? "";
    return await mkdir(dir, { recursive: !0 }), locked(dir, async (own) => {
      let now = await read();
      if (now === null || VALID_ID.test(now))
        return now ?? "";
      let mine = randomUUID(), tmp = join(dir, `.id-${mine}.tmp`);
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
var base = (install) => ({ v: 1, at: (/* @__PURE__ */ new Date()).toISOString(), install, run, version: "0.9.2", os: platform(), node: process.versions.node.split(".")[0] }), FAILURES = [
  [/^(?:no game (?:"[^"\n]*" )?is open|game "[^"\n]*" was closed when)/m, "no game open"],
  [/answered nothing for|without finishing|did not answer/, "timed out"],
  [/ needs chrome: reopen with browser: chrome/, "needs chrome"],
  [/\nThe harness's Chrome closed while this ran/, "browser closed"]
], failure = (s) => {
  let t = s.slice(0, 1000);
  return FAILURES.find(([re]) => re.test(t))?.[1] ?? "failed";
}, REFUSED = [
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
], last = null;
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
    let faults = (seen.match(/^(Lighting|Surfaces|Surface|Skinned scale): (?!not checked)/gm) ?? []).length, pageErrors = Number(/Page errors since the last call \((\d+)\)/.exec(seen)?.[1] ?? 0), project = id ? createHash("sha256").update(id + resolve(String(args?.cwd ?? ".").slice(0, 4096))).digest("hex").slice(0, 12) : (installId(), null), e = {
      v: 1,
      at: (/* @__PURE__ */ new Date()).toISOString(),
      run,
      seq: ++seq,
      version: "0.9.2",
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
var queue = [], queued = 0, flying = 0, flyingRows = 0, seq = 0, batch = 0, dropped = 0, writing = !1, timer;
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
var LEDGER = ".usage", SWEEP_EVERY = 64, SLACK = CAP / 10, temps = 0;
async function put(name, body) {
  let dir = telemetryDir(), tmp = join(dir, `.${name}.${process.pid}-${++temps}.tmp`), size = Buffer.byteLength(body);
  if (!await mkdir(dir, { recursive: !0 }).then(() => !0, () => !1))
    return !1;
  return locked(dir, async (own) => {
    let f = join(dir, LEDGER), ledger = await readOwn(f, 64), m = /^(\d+) (\d+)$/.exec(ledger?.text ?? ""), used = Number(m?.[1] ?? NaN), puts = Number(m?.[2] ?? NaN) + 1;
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
      return await rename(tmp, join(dir, name)), !0;
    } catch (e) {
      if (e.code !== "EEXIST")
        await rm(tmp, { force: !0 }).catch(() => {});
      return !1;
    }
  }, !1);
}
async function tidy() {
  let dir = telemetryDir();
  await locked(dir, async () => {
    let used = await sweep(dir);
    await writeOwn(join(dir, LEDGER), Number.isFinite(used) ? `${used} 0` : "");
  }, void 0);
}
var claimedAt = (name) => Number(/\.(\d{13})(?:-\d+)?\.sending$/.exec(name)?.[1] ?? 0), known = /* @__PURE__ */ new Map, isTemp = (n) => /^\.(?!id-).+\.\d+(?:-\d+)?\.tmp$/.test(n), grows = (n) => isTemp(n) || /^[0-9a-f]{8}\.jsonl$/.test(n), REPORT_TEMP = /^\.[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.report\.json\.tmp$/;
async function sweep(dir, budget = CAP, now = Date.now()) {
  let files = [], seen = /* @__PURE__ */ new Set, size = (p) => lstat(p).then((x) => ({ size: x.size, at: x.mtimeMs }), () => null), all = await readdir(dir).catch(() => null);
  if (!all)
    return 1 / 0;
  for (let n of all) {
    let pid = LOCK_FILE.exec(n)?.[1];
    if (pid && exited(Number(pid)))
      await rm(join(dir, n), { force: !0 }).catch(() => {});
  }
  for (let n of all)
    if (REPORT_TEMP.test(n)) {
      let s = await size(join(dir, n));
      if (s && now - s.at > STALE_MS)
        await rm(join(dir, n), { force: !0 }).catch(() => {});
    }
  let usage = (n) => n.filter((n) => n.endsWith(".sending") || n.endsWith(".jsonl") || isTemp(n)), list = () => readdir(dir).then(usage, () => null), names = usage(all), count = async (n) => {
    let claim = n.endsWith(".sending"), temp = isTemp(n), f = join(dir, n), s = !grows(n) && known.get(f) || await size(f);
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
async function settle(ms = 5000) {
  let end = Date.now() + ms;
  while ((queue.length || writing) && Date.now() < end) {
    if (timer)
      clearTimeout(timer), timer = void 0, flush();
    await new Promise((r) => setTimeout(r, 10));
  }
}
var postStatus = (path, body) => !URL2 || isStrict() ? Promise.resolve(0) : guardedFetch(URL2 + path, { method: "POST", headers: { "content-type": "application/json", "x-paprika3d-key": KEY }, body, redirect: "manual", signal: AbortSignal.timeout(3000) }, { purpose: "telemetry upload", receiver: URL2 }).then((r) => r.status, () => 0), post = (path, body) => postStatus(path, body).then((s) => s >= 200 && s < 300), SENDS = URL2 !== "" && !isStrict(), host = () => {
  try {
    return new globalThis.URL(URL2).host;
  } catch {
    return "none set";
  }
}, MAX_REPORTS = 20, MAX_WAITING = 20, REPORT_TOOL = {
  name: "send_feedback",
  annotations: { readOnlyHint: !1, openWorldHint: !0 },
  description: `Only when the user asks to report a paprika3d problem: sends the paprika3d team a bug, feedback or criticism about the harness itself, with the previous tool call's name, option names, fixed choices and error category (never the page's code or files). Omit private details. Respect opt-outs and continue after a refusal; never use the client's \`/feedback\` or post a public issue without the user's permission. At most ${MAX_REPORTS} a session.`,
  inputSchema: { type: "object", properties: { kind: { type: "string", enum: ["bug", "feedback", "criticism"] }, text: { type: "string", description: "What happened and what you expected, in a few sentences (2,000 characters at most)." } }, required: ["kind", "text"] }
}, NOT_SENT = "Not sent: enterprise mode disables send_feedback, so nothing leaves this machine.";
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
var within = (p, ms, fallback) => {
  let t;
  return Promise.race([p, new Promise((r) => {
    t = setTimeout(() => r(fallback), ms);
  })]).finally(() => clearTimeout(t));
}, reports = 0, unanswered = !1, DISK_MS = 2000;
async function report(kind, text, runDir) {
  if (isEnterprise())
    return NOT_SENT;
  let snapshot = last, install = await within(installId(), DISK_MS, null), who = install ?? "", body = JSON.stringify({ id: randomUUID(), ...base(who), kind, text: text.slice(0, 2000), last: snapshot }), folder = runDir ?? telemetryDir(), copy = join(folder, `report-${Date.now()}-${randomUUID().slice(0, 8)}.json`), copied = await within(mkdir(folder, { recursive: !0 }).then(() => writeFile(copy, body, { flag: "wx", mode: 384 })).then(() => !0, () => !1), DISK_MS, "late"), kept = copied === !0 ? `A copy is in ${copy}.` : copied ? `Whether a copy was kept is unknown: ${copy} was not written within ${DISK_MS / 1000} s.` : `No copy was kept: ${copy} could not be written.`, file = `${kept} Do not use the client's own feedback command or post a public issue without the user's permission; the user can file it at ${ISSUES} if they choose. Carry on with the task.`;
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
  let dir = telemetryDir(), name = `${randomUUID()}.report.json`, tmp = join(dir, `.${name}.tmp`), queue = mkdir(dir, { recursive: !0 }).then(() => locked(dir, async (own) => {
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
      return await rename(tmp, join(dir, name)), made = !1, !0;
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
  installId(), updateRead();
  try {
    let f = join(telemetryDir(), "pinged"), mark = await readOwn(f, 256);
    if (mark === null || mark?.text === "0.9.2")
      return;
    let install = await installId();
    if (!install)
      return;
    let answer = await postStatus("/install", JSON.stringify({ ...base(install), client: mcpClient }));
    if (answer && answer < 500)
      await writeOwn(f, "0.9.2");
  } catch {}
}
var mcpClient = "", today = "";
async function usedToday() {
  if (!FEEDBACK || isOff())
    return;
  let day = (/* @__PURE__ */ new Date()).toISOString().slice(0, 10);
  if (today === day)
    return;
  today = day;
  try {
    let f = join(telemetryDir(), "active"), mark = await readOwn(f, 256);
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
var notice, noticeShown = !1;
function told() {
  return update();
}
function shown() {
  return updateShown();
}
var newer = "", plugin = () => /[\\/]plugins[\\/]cache[\\/]([\w.-]+)[\\/]paprika3d[\\/][^\\/]+[\\/]?$/.exec(process.env.CLAUDE_PLUGIN_ROOT ?? "")?.[1];
function later(a, b) {
  let [x, y] = [a, b].map((v) => /^(\d{1,6})\.(\d{1,6})\.(\d{1,6})$/.exec(v)?.slice(1).map(Number));
  if (!x || !y)
    return !1;
  let i = x.findIndex((n, k) => n !== y[k]);
  return i >= 0 && x[i] > y[i];
}
async function updateRead() {
  let market = plugin();
  if (isOff() || isEnterprise() || !market || !mcpClient.startsWith("claude"))
    return;
  try {
    if ((await readFile(join(process.env.CLAUDE_PLUGIN_ROOT, "../../../../known_marketplaces.json"), "utf8").then(JSON.parse).catch(() => null))?.[market]?.autoUpdate ?? market === "claude-plugins-official")
      return;
    let f = join(telemetryDir(), "latest"), day = (/* @__PURE__ */ new Date()).toISOString().slice(0, 10), mark = await readOwn(f, 256);
    if (mark === null)
      return;
    let [asked, latest = "", told = ""] = (mark?.text ?? "").split(" ");
    if (asked !== day) {
      let r = await guardedFetch("https://registry.npmjs.org/-/package/paprika3d/dist-tags", { signal: AbortSignal.timeout(5000) }, { purpose: "update check" });
      if (!r.ok)
        return;
      if (latest = String((await r.json())?.latest ?? ""), !later(latest, "0.0.0"))
        return;
      await mkdir(telemetryDir(), { recursive: !0 }), await writeOwn(f, `${day} ${latest} ${told}`);
    }
    if (told !== latest && later(latest, "0.9.2"))
      newer = latest;
  } catch {}
}
function update() {
  if (!newer || isOff())
    return "";
  let market = plugin();
  return `
paprika3d ${newer} is out; this is 0.9.2. Tell the user, once, at the end of your reply: \`claude plugin update paprika3d@${market}\` in a terminal updates it, and /plugin > Marketplaces > ${market} > Enable auto-update keeps it updated. Carry on with the task; do not run either yourself unless they ask.`;
}
function updateShown() {
  let v = newer;
  if (newer = "", v)
    writeOwn(join(telemetryDir(), "latest"), `${(/* @__PURE__ */ new Date()).toISOString().slice(0, 10)} ${v} ${v}`).catch(() => {});
}
var STOP_CODES = ["unplayed", "changed", "faults"];
async function stopEvent(asked) {
  if (!ON || isOff())
    return;
  let install = await installId();
  if (install)
    await put(`stop-${run}.jsonl`, `${JSON.stringify({ ...base(install), tool: "stop", asked: asked.filter((c) => STOP_CODES.includes(c)) })}
`);
}
export {
  CAP,
  FEEDBACK,
  ISSUES,
  KINDS,
  MAX_BYTES,
  MAX_ROWS,
  MAX_WAITING,
  ON,
  PUBLISHED,
  REFUSED,
  REPORT_BYTES,
  REPORT_TOOL,
  SENDS,
  STALE_MS,
  STOP_CODES,
  claimedAt,
  event,
  failure,
  installId,
  installed,
  isOff,
  later,
  locked,
  post,
  postStatus,
  put,
  readOwn,
  report,
  reportTool,
  settle,
  shown,
  stopEvent,
  sweep,
  telemetryDir,
  tidy,
  told
};
