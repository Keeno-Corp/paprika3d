// `model_run` and `model_look`: a modelling scene the server keeps in a page of its own in the shared Chrome, apart from the
// game, the way the Blender MCP keeps Blender's scene between its execute-code calls. The agent builds a model there with
// three and geo (Manifold) in code, sees it from four sides with each mesh's measurements, saves a GLB into the project and
// the game loads it, as it would a model exported from Blender. In the 2026-10-24 scene loops agents built every shape in
// the page's source, lost what `eval` made at each reload, and ran local servers and Python to get a GLB out of the page.
// The scene is saved to <project>/paprika3d/model/scene.glb after each run that changed it, and a new page (a server
// restart, Chrome closed, a crash, a project's page closed for room) loads it back first; Manifold objects held in
// variables do not last between calls, meshes do. Each project keeps its own page, so parallel subagents on other
// projects do not reload each other's scene (26 of 32 "loaded back" notes in the 2026-12 session review).
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { cpus, loadavg } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import type { Browser, CDPSession, Page } from "puppeteer-core";
import { printedLines, uniq } from "./browser.ts";
import { FORMAT } from "./eval.ts";
import { logSourcing, proceduralSkillHint, readSourcing, searchedBefore } from "./asset.ts";
import { MODELS } from "./library.ts";

const STUDIO = resolve(import.meta.dirname, "..", "geo/dist/studio.js");
const GEOMETRY = join(import.meta.dirname, "inject", "geometry.js");
const SCENE = "paprika3d/model/scene.glb";
const CHARS = 2_048, HEAD = 1_500; // eval's cap
const RUN_MS = 60_000; // a run past this (scaled by the host's load) is stopped; the scene is kept

export interface View { label: string; position: number[]; lookAt?: number[] }
/** A project's modelling page; `lost` says why it can no longer be used (a crash), `dropped` that it was let go on purpose. */
type Studio = { page: Page; watch: CDPSession; cwd: string; lost?: string; dropped?: true; inUse: number };
const PAGES = 4; // modelling pages at once, one per project, least recently used closed first
/** The pages by project, least recently used first, and why a project's last page went, for its next page's note. */
const studios = new Map<string, Studio>(), gone = new Map<string, string>();
/** Projects with a modelling page currently being created (counted synchronously against PAGES before newPage()). */
const openingCwd = new Set<string>();
const waiters = new Set<() => void>();
const wake = () => {
  const list = [...waiters];
  waiters.clear();
  for (const w of list) w();
};
const waitSlot = () => new Promise<void>(ok => { waiters.add(ok); });
let spills = 0;

/** A path the code names, under the project, or a refusal naming the project. */
function inside(cwd: string, path: string): string {
  const to = resolve(cwd, String(path)), rel = relative(cwd, to);
  if (!rel || rel.startsWith("..") || resolve(rel) === rel) throw new Error(`${path} is outside the project (${cwd}); give a path under it, e.g. assets/model.glb`);
  return to;
}

/** The code a model_run call runs: its `code`, or the .js file `file` names under the project, read as it is now. */
export function script(cwd: string, a: { code?: string; file?: string }): string {
  if (a.file == null) {
    if (a.code == null) throw new Error("model_run needs `code` (an async function body) or `file` (a .js file under the project holding one)");
    return String(a.code);
  }
  if (a.code != null) throw new Error("model_run takes `code` or `file`, not both");
  const to = inside(cwd, a.file);
  if (!/\.m?js$/i.test(to)) throw new Error(`model_run's file is a .js file holding an async function body, got ${a.file}`);
  if (!existsSync(to)) throw new Error(`model_run: ${relative(cwd, to)} does not exist under ${cwd}`);
  return readFileSync(to, "utf8");
}

/** Drops `cwd`'s page, saying why for the note on the next one; closes it unless it is already gone. */
function drop(cwd: string, why: string): Promise<void> {
  const s = studios.get(cwd);
  if (!s) return Promise.resolve();
  studios.delete(cwd); gone.set(cwd, why); s.dropped = true;
  const closing = s.page.isClosed() ? Promise.resolve() : s.page.close().catch(() => {});
  wake();
  return closing;
}

/** Acquires the modelling page for `cwd` (incrementing its active `inUse` count synchronously before returning),
    creating it when it has none or it was lost. Reserves capacity synchronously before async `newPage()`, evicts only
    idle LRU pages (`inUse === 0`), and waits when all `PAGES` slots are actively in use or opening. */
async function acquire(chrome: () => Promise<Browser>, cwd: string): Promise<{ studio: Studio; note: string }> {
  let evictedPage: Promise<void> | null = null;
  for (;;) {
    const had = studios.get(cwd);
    if (had && !had.lost && !had.page.isClosed() && had.page.browser().connected) {
      studios.delete(cwd); studios.set(cwd, had);
      had.inUse++;
      return { studio: had, note: "" };
    }
    if (had) {
      if (had.inUse > 0) { await waitSlot(); continue; }
      evictedPage = drop(cwd, had.lost ?? (had.page.browser().connected ? "the page holding it was closed" : "Chrome closed"));
    }
    if (openingCwd.has(cwd)) { await waitSlot(); continue; }
    // Prune any dead idle pages first before evicting a healthy LRU page
    for (const [other, st] of [...studios]) {
      if (st.inUse === 0 && (st.lost || st.page.isClosed() || !st.page.browser().connected)) {
        drop(other, st.lost ?? (st.page.browser().connected ? "the page holding it was closed" : "Chrome closed"));
      }
    }
    if (studios.size + openingCwd.size >= PAGES) {
      let evicted = false;
      for (const [other, st] of studios) {
        if (st.inUse === 0) {
          evictedPage = drop(other, `its page was closed to make room for other projects' (${PAGES} modelling pages at most)`);
          evicted = true;
          break;
        }
      }
      if (!evicted) { await waitSlot(); continue; }
    }
    openingCwd.add(cwd);
    break;
  }
  let p: Page | undefined;
  try {
    if (evictedPage) await evictedPage;
    if (!existsSync(STUDIO)) throw new Error(`model: ${STUDIO} is missing: run bun geo/build.ts`);
    p = await (await chrome()).newPage();
    const s: Studio = { page: p, watch: await p.createCDPSession(), cwd, inUse: 1 };
    // a crashed page never answers again (an evaluate on it waits forever): mark it, so the next call makes a new one
    p.on("error", e => { s.lost ??= `the page holding it crashed (${String(e?.message ?? e).split("\n")[0]})`; });
    await p.exposeFunction("__studioRead", (path: string) => readFileSync(inside(s.cwd, path)).toString("base64"));
    await p.exposeFunction("__studioWrite", (path: string, b64: string) => {
      const to = inside(s.cwd, path);
      mkdirSync(dirname(to), { recursive: true });
      writeFileSync(to, Buffer.from(b64, "base64"));
      return relative(s.cwd, to);
    });
    // a module (manifold.js reads import.meta), which runs after addScriptTag returns; this page has no faked clock to wait on
    await p.addScriptTag({ content: readFileSync(STUDIO, "utf8"), type: "module" });
    await p.waitForFunction("window.__studio", { timeout: 30_000 });
    await p.addScriptTag({ content: readFileSync(GEOMETRY, "utf8") });
    await p.evaluate("__studio.ready");
    const file = join(cwd, SCENE), why = gone.get(cwd) ?? "this server had no page for it yet (it started since, or another server built it)";
    gone.delete(cwd);
    let note = "";
    if (existsSync(file)) {
      const n = await p.evaluate((b64: string) => (window as any).__studio.restore(b64), readFileSync(file).toString("base64"));
      note = `The modelling scene was loaded back from ${SCENE} (${n} object${n === 1 ? "" : "s"} at the top) on a new page: ${why}, so variables from earlier runs are gone.\n`;
    }
    studios.set(cwd, s);
    openingCwd.delete(cwd);
    wake();
    return { studio: s, note };
  } catch (e) {
    openingCwd.delete(cwd);
    if (p && !p.isClosed()) void p.close().catch(() => {});
    wake();
    throw e;
  }
}

/** A page lost under a call: closed, crashed, or its Chrome gone. */
const LOST = /Target closed|Session closed|Connection closed|Target crashed|Page crashed|detached Frame|Execution context was destroyed/i;
/** Runs `fn` on `cwd`'s page; when the page is lost under it, once more on a new page (a new Chrome if that one went),
    with a line saying so. A page that crashes leaves its evaluate waiting forever, so the run races its crash. */
async function onPage<T>(chrome: () => Promise<Browser>, cwd: string, fn: (p: Page, note: string, s: Studio) => Promise<T>, again = false): Promise<T> {
  let s: Studio | undefined, off = () => {};
  try {
    const { studio, note } = await acquire(chrome, cwd);
    s = studio;
    const p = s.page, b = p.browser(), t = s;
    let lose: (e: Error) => void = () => {};
    const lost = new Promise<never>((_, no) => { lose = no; });
    const onCrash = (e: Error) => lose(new Error(`Target crashed (${e?.message ?? e})`)), onClose = () => { if (!t.dropped) lose(new Error("Target closed")); };
    p.on("error", onCrash); p.on("close", onClose); b.on("disconnected", onClose);
    off = () => { p.off("error", onCrash); p.off("close", onClose); b.off("disconnected", onClose); };
    return await Promise.race([fn(p, note, s), lost]);
  } catch (e) {
    const why = String((e as Error)?.message ?? e).split("\n")[0]!;
    if (again || s?.dropped || !LOST.test(why)) throw e;
    if (s) {
      s.inUse = Math.max(0, s.inUse - 1);
      const dead = s;
      s = undefined;
      drop(cwd, dead.lost ?? `the page holding it was lost (${why})`);
      wake();
    }
    return await onPage(chrome, cwd, (q, n, t) => fn(q, `The modelling page was lost during this call (${why}); the call ran again on a new page.\n${n}`, t), true);
  } finally {
    off();
    if (s) { s.inUse = Math.max(0, s.inUse - 1); wake(); }
  }
}

/** The text a run's value or a summary becomes, cut to the cap with the whole of it in paprika3d/model/. */
function capped(cwd: string, out: string): string {
  if (out.length <= CHARS) return out;
  const path = join(cwd, "paprika3d/model", `run-${++spills}.txt`);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, out);
  return `${out.slice(0, HEAD)}\n… cut: ${out.length} characters, full text in ${path}\n${out.slice(out.lastIndexOf("\n") + 1).slice(-300)}`;
}

/** Code that makes geometry, and code that adds anything to the scene (a `load()`ed file too, which is not built in code). */
const MAKES = /new\s+THREE\.Mesh\b|\bManifold\.|\bscatter\(/, ADDS = /\bscene\.add\(/;
/** The one line the first geometry-making run of a project with no model search on record gets, or "" (and logs that it
    was said, so the next run says nothing). No refusal: the run goes ahead either way. A `searched` sentence is logged and
    skips the line for its own call only: it is a reason, not a search (S8). One read of each log. */
export function sourceHint(cwd: string, code: string, searched?: string): string {
  if (searched?.trim()) { logSourcing(cwd, s => { s.built.push({ at: new Date().toISOString(), searched: searched.trim().slice(0, 300) }); }); return ""; }
  if (!MAKES.test(code) && !(ADDS.test(code) && !/\bload\(/.test(code))) return "";
  const s = readSourcing(cwd);
  const proc = proceduralSkillHint(`${searched ?? ""} ${code}`);
  const procLine = proc ? `${proc}\n` : "";
  if (s.hinted || searchedBefore(cwd, s)) return "";
  const names = [...new Set([...code.matchAll(/\.name\s*=\s*["'`]([^"'`\n]{1,40})["'`]/g)].map(m => m[1]!))].slice(0, 4);
  logSourcing(cwd, x => { x.hinted = new Date().toISOString(); }, s);
  return `No asset search on record for ${names.length ? `"${names.join(", ")}"` : "this model"}: asset_search (${MODELS} free models, searched by a reference crop) usually looks better than a model built in code.\n${procLine}`;
}

/** Runs `code` as an async function body against the modelling scene and returns its value as text, its logged lines and
    errors, and what it saved; the scene is saved to the project when the run changed it. `chrome` gives the shared
    Chrome, launched again when it went. */
export async function modelRun(chrome: () => Promise<Browser>, cwd: string, code: string, searched?: string): Promise<{ text: string; failed?: true }> {
  const hint = sourceHint(cwd, code, searched); // one read of each log; nothing on any other tool
  return onPage(chrome, cwd, (p, loaded, s) => runOn(p, s, code, hint + loaded));
}

async function runOn(p: Page, s: Studio, code: string, note: string): Promise<{ text: string; failed?: true }> {
  const cwd = s.cwd, logs = printedLines(p as never), errors: string[] = [];
  const onError = (e: unknown) => errors.push(String((e as Error)?.message ?? e).split("\n")[0]!);
  p.on("pageerror", onError);
  const bound = RUN_MS * Math.min(4, Math.max(1, loadavg()[0]! / cpus().length));
  let timer: ReturnType<typeof setTimeout> | undefined, late = false;
  try {
    const run = p.evaluate(`(async () => {
  const before = __studio.signature(), { THREE, BufferGeometryUtils, scene, geo, scatter, find, stats, save, load, clear } = await __studio.scope(), saved = [];
  const keep = save; // what the code saved, for the reply
  const [, self, mark] = /^\\s*at (?:async )?(.*):(\\d+):\\d+$/.exec(String(new Error().stack).split("\\n")[1]) ?? [];
  let value, error;
  try {
    value = await (async (save) => {
${code}
    })(async (path, object) => { const s = await keep(path, object); saved.push(s); return s; });
  } catch (e) { error = e; }
  const changed = await __studio.keep(before, ${JSON.stringify(SCENE)});
  if (error) {
    if (typeof error === "object" && !(error instanceof Error)) { let j; try { j = JSON.stringify(error); } catch { j = "{" + Object.keys(error).join(", ") + "}"; } error = new Error("threw object: " + j); }
    const top = +mark + 4, end = top + ${code.split(/\r\n?|\n/).length}, where = [];
    for (const l of error instanceof Error ? String(error.stack).split("\\n").slice(1) : []) {
      const i = self ? l.indexOf(self + ":") : -1;
      if (i >= 0) { const [L, C] = l.slice(i + self.length + 1).split(":").map(parseFloat); if (L >= top && L < end) where.push("at line " + (L - top + 1) + ":" + C + " of the code"); }
      if (where.length === 3) break;
    }
    return { error: String(error?.message ?? error).split("\\n")[0] + (where.length ? "\\n" + where.join("\\n") : ""), changed, saved };
  }
  return { value: (${FORMAT})(value), changed, saved };
})()`) as Promise<{ value?: string; error?: string; changed: boolean; saved: { saved: string; bytes: number; triangles: number }[] }>;
    const stop = new Promise<never>((_, no) => { timer = setTimeout(() => { late = true; no(new Error("late")); }, bound); });
    const r = await Promise.race([run, stop]);
    const lines = [...r.saved.map(s => `Saved ${s.saved} (${Math.ceil(s.bytes / 1024).toLocaleString("en-US")} KB, ${s.triangles.toLocaleString("en-US")} triangles). The game loads it with:\n${loading(s.saved)}`),
      ...logs(), ...uniq(errors, 5).map(e => `errors: ${e}`)];
    // the page is about:blank with three bundled in, so a bare import fails: say what is in scope instead
    if (r.error && /Failed to resolve module specifier 'three/.test(r.error)) r.error += "\nThe modelling page has no import map: use THREE and BufferGeometryUtils from scope, load(path) for a model file.";
    if (r.error) return { text: [note + `model_run threw: ${r.error}`, ...lines, r.changed ? `The scene was saved with what the code did before it threw.` : ""].filter(Boolean).join("\n"), failed: true };
    return { text: [note + capped(cwd, r.value ?? "undefined"), ...lines].join("\n") };
  } catch (e) {
    if (!late) throw e;
    // the code is still running: stop it (a loop that never yields), or close the page when it waits on nothing (the next
    // call loads the scene back from its last save)
    await s.watch.send("Runtime.terminateExecution").catch(() => {});
    const done = await Promise.race([p.evaluate("1").then(() => true, () => false), new Promise<boolean>(ok => setTimeout(() => ok(false), 2_000))]);
    if (!done) drop(cwd, `the run before was stopped after ${Math.round(bound / 1000)} s and its page closed`);
    return { text: [`model_run ran ${Math.round(bound / 1000)} s without finishing and was stopped; ${done ? "the page is kept with the scene as the code left it (not saved)" : `the page was closed, and the next call loads the scene back from ${SCENE}`}. Split long work across calls, or await a 0 ms timer every few hundred iterations.`, ...logs()].join("\n"), failed: true };
  } finally { clearTimeout(timer); p.off("pageerror", onError); logs(); }
}

/** The game's code to load a saved model, as asset_search gives a pick's. */
const loading = (file: string) => [
  `import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";`,
  `const model = (await new GLTFLoader().loadAsync(${JSON.stringify(file.split("\\").join("/"))})).scene; // where it stood in the modelling scene`,
  "scene.add(model);"].join("\n");

/** The scene (or `object`) from four sides, or from `cameras`, in one labelled picture, with one line per object and its measurements. */
export async function modelLook(chrome: () => Promise<Browser>, cwd: string, o: { object?: string; cameras?: View[]; size?: number }): Promise<{ text: string; jpeg?: string }> {
  return onPage(chrome, cwd, (p, note) => lookOn(p, cwd, o, note));
}

async function lookOn(p: Page, cwd: string, o: { object?: string; cameras?: View[]; size?: number }, note: string): Promise<{ text: string; jpeg?: string }> {
  const lines = await p.evaluate((name?: string) => (window as any).__studio.summary(name), o.object) as string;
  if (lines === "The modelling scene is empty.") return { text: `${note}${lines} Make something with model_run first, e.g. \`scene.add(new THREE.Mesh(geo.toGeometry(geo.Manifold.cube([1, 1, 1], true)), new THREE.MeshStandardMaterial()))\`.` };
  const jpeg = await p.evaluate((a: typeof o) => (window as any).__studio.picture(a), o) as string;
  const views = o.cameras?.length ? o.cameras.map(c => c.label).join(", ") : "front, right and top (orthographic, true to size) and three-quarter (perspective)";
  return { text: `${note}${capped(cwd, lines)}\nPicture: ${views}, framed to ${o.object ?? "the whole scene"}, under a neutral studio light with a grid on the ground.`, jpeg };
}
