// evaluate(): runs the agent's JavaScript in the open game's page and returns what it returns as short text, the
// three.js counterpart of Blender's execute code tool. The code is an async function body with scene (the main scene,
// the one with the most children), camera, renderer, find(name), stats(target, opts) (__harness.stats from
// inject/geometry.js), realNow() (real milliseconds: performance.now is the harness's clock) and window in scope.
// It steps the clock only while the code awaits a timer or animation frame. Changes made by eval vanish on reload, so put what works into the game's source. THREE is in scope
// when the code names it, always the page's own three so instanceof holds (PAGE_THREE), and the code's import() gets the
// copy of a module the page runs (IMPORT).
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, extname, join, relative, resolve } from "node:path";
import { NOT_GAME, printedLines, uniq, type Game } from "./browser.ts";
import { FIRST } from "./look.ts";

export interface EvalResult { text: string; failed?: true; stepped?: number; saved?: { path: string; bytes: number } }

const EVAL_CHARS = 2_048; // the same cap as observe; agents act on little of what tools return
const HEAD = 1_500;

// Runs in the page: turns the returned value into text there, so a stray `return scene` never crosses as a dump.
// JSON.stringify calls toJSON before the replacer sees a value (Object3D.toJSON is the whole scene), so the replacer
// looks at the raw value on its holder, this[k].
export const FORMAT = `(v) => {
  if (typeof v === "string") return v;
  if (v?.kind === "stats" && Array.isArray(v.meshes)) {
    const n = x => x.toLocaleString("en-US");
    const lines = v.meshes.map(m => [m.name || "(" + m.type + ")", n(m.vertices) + " v", n(m.triangles) + " tri",
      m.instances != null ? n(m.instances) + " instances" : null,
      m.closed ? "closed" : "open (" + m.openEdges + " edges)",
      m.volume != null ? "vol " + m.volume : null, m.genus != null ? "genus " + m.genus : null,
      m.parts > 1 ? m.parts + " parts" : null,
      "size " + m.bounds.size.join("×"), "[" + m.attributes.map(a => a.split(":")[0]).join(", ") + "]"].filter(x => x != null).join("  "));
    lines.unshift("total  " + n(v.total.meshes) + " meshes  " + n(v.total.vertices) + " v  " + n(v.total.triangles) + " tri");
    if (v.cut) lines.push("… " + v.cut + " meshes");
    return lines.join("\\n");
  }
  const seen = new WeakSet();
  const s = JSON.stringify(v, function (k, x) {
    const o = this[k];
    if (typeof o === "number") return Number.isInteger(o) ? o : Number.isFinite(o) ? +o.toFixed(3) : String(o); // JSON writes NaN as null
    if (typeof o === "bigint") return o + "n";
    if (typeof o === "function") return "<function " + (o.name || "anonymous") + ">";
    if (o && typeof o === "object") {
      if (o.isObject3D || o.isBufferGeometry || o.isMaterial || o.isTexture) return "<" + (o.type || o.constructor?.name) + (o.name ? " " + o.name : "") + ">";
      if (o instanceof Map || o instanceof Set) return { ["<" + o.constructor.name + " " + o.size + ">"]: [...o] };
      if (o instanceof Error) return "<" + o.name + ": " + o.message + ">";
      if (o instanceof RegExp) return String(o);
      if (o.nodeType === 1) return "<" + o.localName + (o.id ? "#" + o.id : "") + ">";
      if (ArrayBuffer.isView(o)) return "<" + o.constructor.name + " " + (o.length ?? o.byteLength) + ">";
      if (seen.has(o)) return "<seen>"; // cycles, and objects already printed
      seen.add(o);
    }
    return x;
  });
  return s ?? String(v);
}`;

// Runs in the page for `save`: the returned value as [base64, MIME type]. The scene loops wrote a local server or a
// Python script to get a baked GLB or a painted mask out of the page. `text` is the MIME type of a .json, .txt, .md or
// .csv target, which also takes a string (as UTF-8) or any JSON value (indented JSON). A value it cannot write is
// printed in the error as the reply would print it: 55 saves failed on a value that was the code's own diagnostic
// ('pending', {bad: …}), and agents ran the code again without save to read it.
const SAVE_MAX = 64 * 1024 * 1024;
const TEXT_SAVE: Record<string, string> = { ".json": "application/json", ".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv" };
const SAVE = `async (v, text) => {
  const given = v;
  if (v instanceof HTMLCanvasElement) v = v.toDataURL("image/png");
  else if (typeof OffscreenCanvas !== "undefined" && v instanceof OffscreenCanvas) v = await v.convertToBlob();
  let mime = "application/octet-stream", b64, bytes;
  if (typeof v === "string" && v.startsWith("data:")) {
    const comma = v.indexOf(","), head = v.slice(5, comma), body = v.slice(comma + 1);
    mime = head.split(";")[0] || "text/plain";
    if (head.endsWith(";base64")) b64 = body; else v = new TextEncoder().encode(decodeURIComponent(body));
  }
  if (v instanceof Blob) { mime = v.type || mime; v = await v.arrayBuffer(); }
  if (!b64) {
    bytes = v instanceof ArrayBuffer ? new Uint8Array(v) : ArrayBuffer.isView(v) ? new Uint8Array(v.buffer, v.byteOffset, v.byteLength) : null;
    const t = !bytes && text ? (typeof v === "string" ? v : JSON.stringify(v, null, 2)) : undefined;
    if (t !== undefined) { bytes = new TextEncoder().encode(t); mime = text; }
    if (!bytes) {
      const kind = v === null ? "null" : typeof v === "object" ? (v.constructor?.name ?? "an object") : typeof v === "string" ? "a string that is not a data URL" : typeof v;
      const shown = String((${FORMAT})(given)), cut = shown.length > 300 ? shown.slice(0, 300) + "…" : shown;
      throw new Error("save needs an ArrayBuffer, typed array, Blob, canvas or data URL to write; the code returned " + kind + (cut === kind || v === undefined ? "" : ": " + cut) + (text ? "" : ". A .json, .txt, .md or .csv path takes text or any JSON value"));
    }
  }
  const size = bytes ? bytes.length : b64.length * 0.75;
  if (size > ${SAVE_MAX}) throw new Error("the result is " + (size / 1048576).toFixed(1) + " MB; save at most 64 MB per eval");
  if (!b64) { let s = ""; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)); b64 = btoa(s); }
  return [b64, mime];
}`;

let spills = 0;
/** Runs in the page after its first frame: the page's own three for `THREE`, or null. An import-map page's bare "three";
    else a three module the page loaded by URL (Vite's dev server serves it as /node_modules/.vite/deps/three.js), kept
    only when the scene is its Object3D; else, on a bundle (esbuild, Vite or Bun output), a namespace of the
    classes its scenes, cameras and renderers are made of, each named by the flag or type its own source sets (`this.isMesh
    = true`, `this.type = "BoxGeometry"`), so a minified class and a game's own subclass are named right. A second copy of
    three would make instanceof false, so a class the page never made throws, saying so. */
export const PAGE_THREE = `(async () => {
  const h = window.__harness, scene = h.mainScene(), own = T => T && scene && scene instanceof T.Object3D ? T : null;
  const bare = await import("three").catch(() => null);
  if (bare) return bare;
  if (!scene) return null;
  const gpu = h.renderers.some(r => r.isWebGPURenderer), re = /\\/(?:three(?:\\.module|\\.webgpu)?(?:\\.min)?|\\.vite\\/deps\\/three(?:_webgpu)?)\\.js(?:\\?|$)/;
  const urls = performance.getEntriesByType("resource").map(e => e.name).filter(u => re.test(u)).sort((a, b) => gpu ? /webgpu/.test(b) - /webgpu/.test(a) : /webgpu/.test(a) - /webgpu/.test(b));
  for (const u of urls) { const T = own(await import(u).catch(() => null)); if (T) return T; }
  const ns = {}, seen = new Set(), done = new Set(), flag = /(?:\\bthis|[\\w$]+\\.prototype)\\.is([A-Z][\\w$]*)\\s*=\\s*(?:true|!0)/, type = /\\bthis\\.type\\s*=\\s*(["'\x60])([A-Z]\\w*)\\1/;
  const name = C => { let src = ""; try { src = Function.prototype.toString.call(C); } catch {} if (!src.startsWith("class")) return null; return flag.exec(src)?.[1] ?? type.exec(src)?.[2] ?? null; };
  const add = C => { for (; typeof C === "function" && C !== Object && !seen.has(C); C = Object.getPrototypeOf(C)) { seen.add(C); const n = name(C); if (n && !(n in ns)) ns[n] = C; } };
  const R = window.__threeRuntime?.THREE;
  if (R?.Vector3 && scene.position instanceof R.Vector3) for (const C of Object.values(R)) add(C);
  const queue = [...h.scenes, ...h.renderers, ...[...h.views.values()].map(v => v.camera)];
  for (const s of h.scenes) s.traverse(o => queue.push(o));
  for (let i = 0; i < queue.length && i < 50000; i++) {
    const o = queue[i], C = o?.constructor;
    if (!o || typeof o !== "object" || o instanceof Node || ArrayBuffer.isView(o) || done.has(C)) continue;
    done.add(C); add(C);
    for (const k of Object.keys(o)) { const v = Array.isArray(o[k]) ? o[k][0] : o[k]; if (v && typeof v === "object") queue.push(v); }
  }
  if (!Object.keys(ns).length) return null;
  ns.REVISION ??= window.__THREE__;
  const names = Object.keys(ns).length;
  return new Proxy(ns, { get(t, k) {
    if (k in t || typeof k !== "string" || !/^[A-Z]/.test(k)) return t[k];
    throw new TypeError("THREE." + k + " is not in this page's three: the page bundles three, so THREE holds the " + names + " classes its scene, camera and renderer are made of (Object.keys(THREE)) and no second copy, so instanceof holds. Import " + k + " in the game's source, or build from a class it has");
  } });
})()`;

// The eval code's import(s) goes through IMPORT (the code's `import(` rewritten to `__imp_(`, the same length, so
// columns in an error hold). Vite adds ?t=<last hot update> to every import of a file edited while the dev server runs,
// so the page runs /src/sim/sim.ts?t=… and a literal import("/src/sim/sim.ts") was a second copy with its own state
// (1,598 imports in 149 sessions, 884 evals that dug the ?t= URL out of Resource Timing by hand). A same-origin path
// with no query imports the URL the page last loaded for that path; bare "three" is the page's own three (PAGE_THREE)
// when no import map resolves it; three/addons/* and three/examples/jsm/* are the copy the page loaded (Vite's
// .vite/deps/three_examples_jsm_* or a node_modules path) when none resolves them. `notes` gets one line per remap.
const IMPORT_AS = /(?<![\w$.])import\s*\(/g;
const IMPORT = `async (s, opts, notes) => {
  const h = window.__harness, o = location.origin, imp = u => opts === undefined ? import(u) : import(u, opts);
  const unresolved = e => /resolve module specifier/.test(e?.message);
  const latest = test => { let best; for (const e of performance.getEntriesByType("resource")) { let u; try { u = new URL(e.name); } catch { continue; } if (test(u) && (!best || e.startTime >= best.startTime)) best = e; } return best?.name; };
  if (s instanceof URL) s = s.href;
  if (typeof s !== "string") return imp(s);
  if (s === "three") {
    try { return await imp(s); } catch (e) { if (!unresolved(e)) throw e; }
    const T = h.evalThree ?? (h.evalThree = await ${PAGE_THREE}.catch(() => null));
    if (T) { notes.push("import(\\"three\\") gave the page's own three, the one in scope as THREE"); return T; }
    return imp(s);
  }
  const addon = /^three\\/(?:addons|examples\\/jsm)\\/(.+?)(?:\\.js)?$/.exec(s);
  if (addon) {
    try { return await imp(s); } catch (e) { if (!unresolved(e)) throw e; }
    const rest = addon[1], flat = rest.replace(/[\\/:]/g, "_").replace(/\\./g, "__");
    const hit = latest(u => { const p = decodeURIComponent(u.pathname), d = p.lastIndexOf("/.vite/deps/");
      return p.endsWith("/examples/jsm/" + rest + ".js") || d >= 0 && ["three_addons_", "three_examples_jsm_"].some(k => [k + flat + ".js", k + flat + "__js.js"].includes(p.slice(d + 12))); });
    if (!hit) return imp(s);
    notes.push("imported " + (hit.startsWith(o + "/") ? hit.slice(o.length) : hit) + ", the copy the page loaded");
    return imp(hit);
  }
  let url; try { url = new URL(s, location.href); } catch { return imp(s); }
  if (!/^(?:\\/|\\.\\.?\\/)/.test(s) && !s.startsWith(o + "/") || url.origin !== o || url.search) return imp(s);
  // Vite's queries that name the same module: ?t= (a hot update), ?v= (a dependency's hash), ?import (a non-JS file as a module)
  const hit = latest(u => u.origin === o && u.pathname === url.pathname && [...u.searchParams.keys()].every(k => k === "t" || k === "v" || k === "import"));
  if (!hit || !new URL(hit).search) return imp(s);
  notes.push("imported " + hit.slice(o.length) + ", the copy the page runs");
  return imp(hit);
}`;

// the most a pending eval steps the clock: 300 s of game time, or 120 s of real time on a slow scene (under the 180 s
// protocol timeout, so the reply is the harness's own). While the page has a request in flight (inject/network.js) the
// steps are paced to one per FRAME_MS of real time: a loop polling a load with setTimeout(0) had 3,600 frames stepped in
// 1.3-2.5 s and stopped before the model came (14 of 34 cap hits). A request older than FLIGHT_MS (a long poll) paces nothing.
const STEP_MAX = 18_000, STEP_MS = 120_000, FRAME_MS = 16, FLIGHT_MS = 30_000;
// the requests a stopped eval still waited on, named, and the way to wait for one
const INFLIGHT = `(net) => !net.length ? "" : " " + net.length + (net.length > 1 ? " requests are" : " request is") + " still in flight (" + net.slice(0, 3).map(r => r.url.startsWith(location.origin + "/") ? r.url.slice(location.origin.length) : r.url).join(", ") + (net.length > 3 ? ", …" : "") + "): to wait for a load, await its promise itself (the fetch, or loader.loadAsync()), which steps no frames."`;
// what to do instead when eval code waits too long (AA-3D: agents loaded and waited in real time here, then wrote Playwright rigs)
const INSTEAD = "The code keeps running in the page. To let the game run, use `interact` { steps: [{ wait: N }] } and then `look`; for frame cost use `perf`; to time a piece of code use realNow().";

/** Run in the page after guarded() (server.ts) stopped an `eval`'s script with Runtime.terminateExecution: ends the eval's
    evaluate when the task stopped was the code's own after an await (after `import("three")` for THREE, a fetch), which
    would leave it waiting for ever, and is false when the stop cut a clock step short (code that awaited a timer or frame,
    or the game's frame): a stopped script runs no `finally`, so the clock would stay mid-step and frames undrawn. */
export const AFTER_STOP = "window.__harness?.stopEval?.(), window.__clock.paused()";

export async function sceneEdit(game: Game, edit: Record<string, unknown>): Promise<string> {
  const { op, target, name, property, value } = edit;
  if (op !== "set" && op !== "list" && op !== "undo" && op !== "inspect") throw new Error("edit.op: use set, list, undo, or inspect");
  const fields = op === "set" ? ["op", "target", "name", "property", "value"] : op === "inspect" ? ["op", "name"] : ["op"];
  if (Object.keys(edit).some(k => !fields.includes(k))) throw new Error(`edit: ${op} takes ${fields.join(", ")}`);
  const options = target === "camera" ? ["position", "fov", "zoom"] : target === "light" ? ["position", "intensity", "color"]
    : target === "material" ? ["color", "roughness", "metalness", "emissive", "emissiveIntensity", "opacity", "transparent"] : [];
  const isColor = property === "color" || property === "emissive";
  const flag = property === "transparent";
  if (op === "inspect" && (typeof name !== "string" || !name)) throw new Error("edit.name: give the mesh name");
  if (op === "set") {
    if (!options.length) throw new Error("edit.target: use camera, light, or material");
    if (target === "camera" ? name !== undefined : typeof name !== "string" || !name)
      throw new Error("edit.name: give the light or mesh name; omit for the active camera");
    if (typeof property !== "string" || !options.includes(property)) throw new Error(`edit.property: ${options.join(", ")}`);
    if (property === "position" ? !(Array.isArray(value) && value.length === 3 && value.every(Number.isFinite))
      : isColor ? !(typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value))
      : flag ? typeof value !== "boolean"
      : typeof value !== "number" || !Number.isFinite(value) || value < 0 ||
        (property === "roughness" || property === "metalness" || property === "opacity") && value > 1 ||
        (property === "zoom" || property === "fov") && value === 0 || property === "fov" && value >= 180)
      throw new Error(`edit.value: invalid ${property}; use a boolean for transparent, a finite value in range, a three-number position, or a #rrggbb color`);
  }
  return game.queue(async () => {
    if ((op === "set" || op === "inspect") && !await game.page.evaluate("!!__harness.main()?.[1].screen")) await game.page.evaluate(FIRST);
    return await game.page.evaluate(({ op, target, name, property: key, value, isColor: color, flag }: any) => {
      const h = (window as any).__harness;
      const entries = h.sceneEdits ??= [] as { line: string; undo: () => void }[];
      if (op === "list") return entries.length ? entries.map((e: { line: string }) => e.line).join("\n") : "No pending scene edits.";
      if (op === "undo") {
        const entry = entries.at(-1);
        if (!entry) return "No pending scene edits.";
        entry.undo(); entries.pop();
        return `Undid ${entry.line}`;
      }
      const scene = h.mainScene();
      let object: any;
      if (target === "camera") object = h.views.get(scene)?.camera;
      else {
        const matches = scene?.getObjectsByProperty("name", name) ?? [];
        if (matches.length !== 1) throw new Error(`edit: expected one scene object named ${JSON.stringify(name)}, found ${matches.length}`);
        const match = matches[0];
        object = target === "light" ? match.isLight && match : match.isMesh && match.material?.isMaterial && match.material;
      }
      if (op === "inspect") {
        if (!object) throw new Error("edit: inspect needs a mesh with one material");
        const { type, opacity, transparent, alphaTest } = object;
        const lines = [`${JSON.stringify(name)}: ${type}, opacity ${opacity}, transparent ${transparent}, alphaTest ${alphaTest}`];
        if (opacity < 1 && !transparent) lines.push("Opacity blending is off: enable transparent for a fade, or use alphaTest for cutouts.");
        for (const slot of ["map", "emissiveMap", "normalMap", "roughnessMap", "metalnessMap", "aoMap", "alphaMap"]) {
          const t = object[slot];
          if (!t?.isTexture) continue;
          const { width, height } = t.image ?? {}, space = t.colorSpace;
          const data = slot !== "map" && slot !== "emissiveMap";
          const hint = data && space ? "; data map: use NoColorSpace"
            : !data && !space ? "; for color art encoded as sRGB, use SRGBColorSpace" : "";
          lines.push(`${slot}: ${width && height ? `${width}×${height}` : "size unknown"}, ${space || "NoColorSpace"}${hint}`);
        }
        return lines.length === 1 ? `${lines[0]}\nNo supported texture maps assigned.` : lines.join("\n");
      }
      if (entries.length >= 20) throw new Error("edit: journal holds 20 edits; undo or reload before adding more");
      const current = object?.[key];
      const vector = key === "position";
      if (vector ? !current?.isVector3 : color ? !current?.isColor : typeof current !== (flag ? "boolean" : "number"))
        throw new Error(`edit: ${target} has no supported ${key}`);
      const before = vector || color ? current.clone() : current;
      const print = (v: any) => JSON.stringify(vector ? v.toArray() : color ? `#${v.getHexString()}` : v);
      const expr = target === "camera" ? "camera" : `scene.getObjectByName(${JSON.stringify(name)})${target === "material" ? ".material" : ""}`;
      const invalidate = flag && before !== value;
      const suffix = target === "camera" && !vector ? ` ${expr}.updateProjectionMatrix();`
        : invalidate ? ` ${expr}.needsUpdate = true;` : "";
      const code = vector ? `${expr}.${key}.set(${value.join(", ")});` : color ? `${expr}.${key}.set(${JSON.stringify(value)});` : `${expr}.${key} = ${value};`;
      const update = () => { if (invalidate) object.needsUpdate = true; else if (suffix) object.updateProjectionMatrix(); };
      if (vector) current.fromArray(value);
      else if (color) current.set(value);
      else object[key] = value;
      update();
      const line = `${expr}.${key}: ${print(before)} → ${print(object[key])}; ${code}${suffix}`;
      entries.push({ line, undo: () => {
        if (vector || color) object[key].copy(before);
        else object[key] = before;
        update();
      } });
      return line;
    }, { op, target, name, property, value, isColor, flag }) as string;
  });
}

/** Runs `code` as an async function body in the page and returns its value as text under 2 KB (the full text spills to
    the run folder), followed by up to 5 console log/warn/info lines the code printed and up to 5 console errors raised
    during the call. With `save` (a path under `cwd`), the value is written there as bytes and the reply gives its size. */
export function evaluate(game: Game, code: string, save?: string, cwd = game.root): Promise<EvalResult> {
  const target = save ? resolve(cwd, save) : "";
  if (save && (!relative(cwd, target) || relative(cwd, target).startsWith(".."))) throw new Error(`save: ${save} is outside the project (${cwd}); give a path under it, e.g. assets/baked.glb`);
  return game.queue(async () => {
    const before = game.errors.length, logs = printedLines(game.page);
    let out: string, stepped: number, mime = "", notes: string[], r: [string, number, string, string[]] | null;
    try {
      // camera and renderer come from the first frame drawn: after a reload there is none, and an eval straight after
      // open or feel threw on camera (4 of 9 agents), so step to one first, as a look does
      if (!await game.page.evaluate("!!__harness.main()?.[1].screen")) await game.page.evaluate(FIRST);
      // a const cannot be declared conditionally in the page, so find the page's three first, from the scene that drew
      const three = /\bTHREE\b/.test(code) && await game.page.evaluate(`${PAGE_THREE}.then(T => !!(__harness.evalThree = T), () => false)`);
      // Draw stepped frames when the code reads back the canvas or saves a result so toDataURL() and similar readbacks
      // see a rendered frame instead of a cleared drawing buffer; non-readback stepping keeps fast-skip.
      const wantsDraw = Boolean(save) || /\b(?:toDataURL|toBlob|convertToBlob|drawImage|getImageData|readPixels|createImageBitmap)\b/.test(code);
      // Code that awaits a timer or an animation frame waits on the paused clock, which nothing moves: it hung until the
      // 180 s protocol timeout in two AA-3D cells. When the code is still pending and has scheduled a timer or frame,
      // the clock steps a frame at a time until it settles, and the reply says how far it moved. It races stopEval (AFTER_STOP).
      r = await game.page.evaluate(`(() => {
  let stopped = false;
  const stop = new Promise(ok => { window.__harness.stopEval = () => { stopped = true; ok(null); }; });
  return Promise.race([stop, (async () => {
  const h = window.__harness, scene = h.mainScene(),
    view = h.views.get(scene), camera = view?.camera, renderer = view?.renderer ?? h.renderers[0], // a renderer before any frame drew (AA-3D colosseum: getPixelRatio of undefined)
    find = n => scene?.getObjectByName(n), stats = (t, o) => h.stats(t, o), c = window.__clock, realNow = c.realNow;
  ${three ? "const THREE = h.evalThree;" : ""}
  const from = c.scheduled(), start = realNow(), notes = [], __imp_ = (s, o) => (${IMPORT})(s, o, notes);
  let done = false, value, error, stepped = 0, last = 0, flying = () => (h.inflight?.() ?? []).filter(r => r.age < ${FLIGHT_MS});
  const [, self, mark] = /^\\s*at (?:async )?(.*):(\\d+):\\d+$/.exec(String(new Error().stack).split("\\n")[1]) ?? []; // this script's url, and this line: the code starts two lines down
  (async () => {
${code.replace(IMPORT_AS, "__imp_(")}
  })().then(v => { value = v; }, e => { error = e; }).finally(() => { done = true; });
  while (!done && !stopped) {
    await (stepped ? c.realTick() : c.realSleep(20)); // a real task between frames lets guarded()'s pings in, without setTimeout's 4 ms clamp
    // checked on every pass: a running clock or a real-time promise skips the stepping below and ran into the 180 s protocol timeout
    if (!done && realNow() - start > ${STEP_MS}) throw new Error("the code still waits after ${STEP_MS / 1000} s of real time; the clock was " + (c.paused() ? "paused" : "running") + ", the code scheduled " + (c.scheduled() - from) + " timers or frames, and the harness stepped " + stepped + " frames. It awaits something real (a fetch, a decode, a real-time promise)." + (${INFLIGHT})(h.inflight?.() ?? []) + " " + ${JSON.stringify(INSTEAD)});
    if (done || stopped || !c.paused() || (!stepped && c.scheduled() === from)) continue; // waits on something real (a fetch, a decode)
    const net = flying();
    if (net.length && realNow() - last < ${FRAME_MS}) { await c.realSleep(${FRAME_MS} - (realNow() - last)); if (done || stopped) continue; } // a load in flight: real frames
    if (stepped >= ${STEP_MAX}) throw new Error("the code still waits after the harness stepped the clock " + stepped + " frames (" + (stepped / 60).toFixed(1) + " s of game time), the most one \`eval\` steps." + (net.length ? (${INFLIGHT})(net) : " A loop over more frames than that ends here, as does one waiting for a state the game never reaches: split a long run into calls (the next call carries on where this one left the page; keep what you need on window), or cap the loop and return the state it reached.") + " " + ${JSON.stringify(INSTEAD)});
    ${wantsDraw ? "await c.step(1);" : "window.__harness.skip = true; try { await c.step(1); } finally { window.__harness.skip = false; }"} stepped++; last = realNow(); // skip drawing unless code reads back pixels
  }
  if (error) { // the harness learns camera from the first render call
    // puppeteer reports a thrown plain object as "Object" and a cyclic one as nothing: show its JSON, or its keys
    if (typeof error === "object" && !(error instanceof Error)) { let j; try { j = JSON.stringify(error); } catch { j = "{" + Object.keys(error).join(", ") + "} (cyclic)"; } throw new Error("threw object: " + j); }
    if (!view && error instanceof TypeError) error.message += " (camera and renderer are undefined: the page drew no three.js frame in 5 s of stepping)";
    if (error instanceof ReferenceError && /THREE is not defined/.test(error.message)) error.message += " (the page has no three the harness can reach: no bare \\"three\\" to import and no three.js scene drawn)";
    // find(name) returns undefined for a name not in the scene, and agents read .parent off it (AA-3D 2026-10-15)
    else if (error instanceof TypeError && /Failed to resolve module specifier/.test(error.message)) error.message += " (THREE is in scope already, the page's own three; for another module import a URL the page loaded: performance.getEntriesByType('resource').map(e => e.name))";
    else if (error instanceof TypeError && /reading '(parent|position|children|material|geometry)'/.test(error.message)) error.message += " (find(name) returns undefined for a name not in the scene; list names with scene.children.map(c => c.name))";
    // where it threw, as an agent opens it: up to three frames in the code's lines or the page's own files (#167: one
    // error repeated ten times in a scene loop with nothing but its message)
    const top = +mark + 2, end = top + ${code.split(/\r\n?|\n/).length}, o = location.origin, where = [];
    for (const l of error instanceof Error ? String(error.stack).split("\\n").slice(1) : []) {
      const i = self ? l.indexOf(self + ":") : -1, m = /(https?:\\/\\/\\S+?):(\\d+):(\\d+)\\)?$/.exec(l), u = m?.[1].replace(/[?#].*/, "");
      if (i >= 0) { const [L, C] = l.slice(i + self.length + 1).split(":").map(parseFloat); if (L >= top && L < end) where.push("at line " + (L - top + 1) + ":" + C + " of the eval code"); }
      else if (u?.startsWith(o + "/") && !${NOT_GAME}.test(u.slice(o.length))) where.push("at " + u.slice(o.length + 1).replace(/(^|\\/)$/, "$1index.html") + ":" + m[2] + ":" + m[3]); // a folder serves its index.html
      if (where.length === 3) break;
    }
    throw where.length ? new Error(String(error.message).split("\\n")[0] + "\\n" + where.join("\\n")) : error; // a new Error: a DOMException's message is read-only
  }
  ${save ? `const [b64, mime] = await (${SAVE})(value, ${JSON.stringify(TEXT_SAVE[extname(target).toLowerCase()] ?? "")}); return [b64, stepped, mime, notes];` : `return [(${FORMAT})(value), stepped, "", notes];`}
})()]);
})()`) as [string, number, string, string[]] | null;
    } catch (e) {
      const message = String((e as Error)?.message ?? e).split("\n").slice(0, 4).join("\n"); // the message and where it threw
      // the code navigated the page (location.reload(), location.href = …): call() in server.ts puts the game back (#29); a
      // script guarded() stopped (Runtime.terminateExecution) ends its evaluate with V8's bare Internal error: guarded() answers
      if (/Execution context was destroyed|Cannot find context with specified id|\(Runtime\.evaluate\): Internal error/.test(message)) throw e;
      // puppeteer's own advice ("Increase the 'protocolTimeout'…") is nothing the agent can do
      if (/Runtime\.evaluate timed out/.test(message)) return { text: [`eval threw: the code ran past 180 s, the longest one \`eval\` waits for. ${INSTEAD}`, ...logs()].join("\n"), failed: true };
      return { text: [`eval threw: ${message}`, ...logs()].join("\n"), failed: true };
    }
    if (!r) throw new Error("eval stopped by the harness"); // AFTER_STOP ended code stopped after an await: guarded() answers
    [out, stepped, mime, notes] = r;
    let saved: EvalResult["saved"];
    if (save) {
      const data = Buffer.from(out, "base64");
      mkdirSync(dirname(target), { recursive: true });
      writeFileSync(target, data);
      saved = { path: target, bytes: data.length };
      out = `Saved ${relative(cwd, target)} (${Math.ceil(data.length / 1024).toLocaleString("en-US")} KB, ${mime})`;
    } else if (out.length > EVAL_CHARS) {
      const path = join(game.runDir, `eval-${++spills}.txt`);
      writeFileSync(path, out);
      out = `${out.slice(0, HEAD)}\n… cut: ${out.length} characters, full result in ${path}\n${out.slice(out.lastIndexOf("\n") + 1).slice(-300)}`;
    }
    const errors = uniq(game.errors.slice(before).map(e => e.split("\n")[0]!), 5).map(e => `errors: ${e}`);
    const wantsDraw = Boolean(save) || /\b(?:toDataURL|toBlob|convertToBlob|drawImage|getImageData|readPixels|createImageBitmap)\b/.test(code);
    const clock = stepped ? [`(the code awaited the paused clock, so the harness stepped it ${stepped} frames, ${(stepped / 60).toFixed(2)} s of game time${wantsDraw ? "" : ", without drawing"}, until the code finished)`] : [];
    return { text: [out, ...new Set(notes), ...clock, ...logs(), ...errors].join("\n"), stepped, ...saved && { saved } };
  });
}
