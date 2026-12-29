// `asset_search`: a client of the hosted asset library (asset-cdn/api/search_api.py, reached through the Worker at
// assets.keeno.dev): the models in library.ts (CC BY or CC0, meshopt + WebP .glb; a row may also or instead carry a USD file, `usd_url`), CC0 PBR textures and HDRIs, all files on R2. A search
// answers one numbered line per hit and a contact sheet of their thumbnails, ranked by text or, with an image (a crop of a reference picture), by how alike they look; `pick` downloads one into the project with its loading code, and for a model reports the
// choice and credits it in CREDITS.md. The API logs model searches, picks and rejections with the agent's name (sent as
// x-agent-model) so its ranking can learn; texture and HDRI searches are not logged.
// A pick never overwrites a project file (see "Writing a pick into the project" below): the same file is reused, and a
// name that holds anything else is refused.
import { closeSync, constants, existsSync, fstatSync, linkSync, lstatSync, mkdirSync, mkdtempSync, openSync, readFileSync, realpathSync, rmSync, statSync, unlinkSync, writeFileSync, writeSync } from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { tmpdir } from "node:os";
import { basename, dirname, extname, isAbsolute, join, relative, resolve, sep } from "node:path";
import type { Browser } from "puppeteer-core";
import { heavyPick, readModel, shrink } from "./glb.ts";
import { utilPage } from "./reference.ts";
import { harnessDir, locked } from "./state.ts";
import { assertOutboundAllowed, EnterprisePolicyError, guardedFetch, isEnterprise } from "./enterprise.ts";

const DEFAULT_API = "https://assets.keeno.dev"; // default hosted library (never used in enterprise mode)

/** Resolves the asset library base URL. In enterprise mode, fails closed unless PAPRIKA3D_ASSET_MANIFEST
 *  or an explicit loopback/allowlisted PAPRIKA3D_ASSET_API is configured. */
export function resolveAssetApi(env: NodeJS.ProcessEnv = process.env): string {
  const configured = env.PAPRIKA3D_ASSET_API?.trim();
  if (isEnterprise(env)) {
    if (!configured) {
      if (env.PAPRIKA3D_ASSET_MANIFEST?.trim()) {
        throw new EnterprisePolicyError(
          "asset_search: enterprise mode refuses fallback to assets.keeno.dev; use the local manifest loader for PAPRIKA3D_ASSET_MANIFEST or configure a loopback/allowlisted PAPRIKA3D_ASSET_API.",
        );
      }
      throw new EnterprisePolicyError(
        "asset_search: disabled in enterprise mode unless PAPRIKA3D_ASSET_MANIFEST or an explicit loopback/allowlisted PAPRIKA3D_ASSET_API is set (assets.keeno.dev is blocked).",
      );
    }
    assertOutboundAllowed(configured, "asset_search API", env);
    return configured.replace(/\/+$/, "");
  }
  return (configured || DEFAULT_API).replace(/\/+$/, "");
}

export type Kind = "model" | "texture" | "hdri" | "sprite";
export type StyleRefImage = { data: Uint8Array; mime: string; hash: string };
export type Query = { query?: string; kind?: Kind; slot?: string; style?: string; type?: string; maxTris?: number; animated?: boolean; rigged?: boolean; not?: string[]; more?: boolean;
  /** models with a file of this format; the API reads it as `format` */ format?: "glb" | "usd";
  /** a JPEG (base64) to rank models by how alike they look, with `query` too when given */ image?: string;
  /** explicit opt-in model UID to rank results by visual style (zero files uploaded) */ styleRef?: string;
  /** explicit opt-in local image bytes (validated under cwd) to rank results by visual style */ styleRefImage?: StyleRefImage;
  /** with styleRef / styleRefImage: share of visual style vs text relevance (0..1, default 0.5) */ styleWeight?: number;
  /** a path under cwd the contact sheet is written to as well (refs/assets/fox.jpg), for a person to look at */ save?: string };

/** True when a `styleRef` argument is syntactically a file path (needs `cwd` + realpath containment, never a model UID). */
export const isStyleRefFile = (ref: unknown): boolean =>
  typeof ref === "string" && (/[\\/]/.test(ref) || ref.includes("..") || /\.(jpe?g|png|webp|gif)$/i.test(ref));
type Model = { uid: string; name: string; style?: string; tris: number; mb: number; bbox?: number[]; real_height_m?: number | null; scale_to_real?: number | null;
  animated?: boolean; /** it has a skeleton, so its pose can change */ rigged?: boolean; license: string; author?: string; source_url?: string; attribution: string; thumb_url: string;
  /** a row has one file or both: a meshopt + WebP .glb, a USD file (.usdz) */ glb_url?: string; usd_url?: string };
type Texture = { tid: string; name: string; size_m?: number[]; maps: Record<string, Record<string, string>>; license: string; preview_url: string };
type Hdri = { hid: string; name: string; tags: string[]; urls: Record<string, string>; license: string; preview_url: string };
type Hit = { kind: "model"; sid?: string; m: Model } | { kind: "texture"; m: Texture } | { kind: "hdri"; m: Hdri };

/** Every hit shown this session by id, with the model search that showed it, so `pick` and `not` report back to it. */
const seen = new Map<string, Hit>();
/** The ids each query (by kind and text) has shown this session, so `more` can page past them without rejecting them. */
const shown = new Map<string, string[]>();
const idOf = (h: Hit) => h.kind === "model" ? h.m.uid : h.kind === "texture" ? h.m.tid : h.m.hid;
/** Every id a project's searches showed, any session's, with its kind and the search that showed it, in
    `<cwd>/paprika3d/asset-hits.json`: a loop's judge named ids it was shown by their first 8 characters, and the builder's
    later session, whose server had shown nothing, got the API's 404 for them. The row
    itself is fetched again, so a pick after a catalog repair gets the repaired one. */
type Shown = { kind: Kind; sid?: string };
const HITS = "asset-hits.json";
const projectHits = (cwd: string): Record<string, Shown> => { try { return JSON.parse(readFileSync(join(cwd, "paprika3d", HITS), "utf8")); } catch { return {}; } };

/** What a project searched for and why a thing was built in code, any session's, in `<cwd>/paprika3d/sourcing.json`:
    `asset_search` adds each model search (textures and skies are not logged), `model_run` each `searched` sentence and the once-per-project hint it gave, so the
    critic and a loop's judge can tell an object nobody searched for from one built in code by choice. */
export type Sourcing = { searches: { at: string; kind: Kind; query?: string; image?: boolean; hits: number }[]; built: { at: string; searched: string }[]; hinted?: string };
const SOURCING = "sourcing.json";
export function readSourcing(cwd: string): Sourcing {
  try { const j = JSON.parse(readFileSync(join(cwd, "paprika3d", SOURCING), "utf8")); return { searches: j.searches ?? [], built: j.built ?? [], hinted: j.hinted }; }
  catch { return { searches: [], built: [] }; }
}
/** Changes the project's sourcing log; a folder it cannot be written to costs only the log. */
export function logSourcing(cwd: string, change: (s: Sourcing) => void, read?: Sourcing) {
  try { const s = read ?? readSourcing(cwd); change(s); writeFileSync(join(harnessDir(cwd), SOURCING), JSON.stringify(s, null, 1) + "\n"); } catch {}
}
/** Whether the project has a model search on record: a model id its searches showed, or a logged model search. A
    `searched` line is a reason logged for one model, not a search: it never counts (S8). */
export function searchedBefore(cwd: string, s: Sourcing = readSourcing(cwd)): boolean {
  return Object.values(projectHits(cwd)).some(h => h.kind === "model") || s.searches.some(x => x.kind === "model");
}

const reason = (e: unknown) => String((e as { cause?: Error })?.cause?.message ?? (e as Error)?.message ?? e);
/** fetch, with a dead network, a timeout and a 5xx (the Worker answers 5xx when the pod is down) as one "unreachable" error. */
async function get(url: string, init: RequestInit = {}, ms = 30_000): Promise<Response> {
  assertOutboundAllowed(url, "asset_search");
  let r: Response;
  try { r = await guardedFetch(url, { ...init, signal: AbortSignal.timeout(ms) }, { purpose: "asset_search" }); } catch (e) { if (e instanceof EnterprisePolicyError) throw e; throw new Error(`asset library unreachable: ${reason(e)}`); }
  if (r.status >= 500) throw new Error(`asset library unreachable: HTTP ${r.status}`);
  if (!r.ok) throw new Error(`asset library answered ${r.status} for ${new URL(url).pathname}: ${(await r.text()).slice(0, 200)}`);
  return r;
}
const api = async (path: string, agent: string, body?: object) => {
  const url = resolveAssetApi() + path;
  const r = await get(url, body
    ? { method: "POST", headers: { "x-agent-model": agent, "content-type": "application/json" }, body: JSON.stringify(body) }
    : { headers: { "x-agent-model": agent } });
  try { return await r.json() as any; }
  catch (e) { throw new Error(`asset library unreachable: ${reason(e)} (${new URL(url).pathname})`); }
};
// logging only: a report that fails never costs the agent its search or its file
const report = (path: string, agent: string, body: object) => api(path, agent, body).catch(() => {});
const downloadMs = () => {
  const n = Number(process.env.PAPRIKA3D_ASSET_DOWNLOAD_MS);
  return Number.isFinite(n) && n > 0 ? n : 120_000;
};
/** A library file's bytes, whole: a download that fails, is cut short, or answers a part of the file (206) or an empty
    one throws before anything is written. */
const fetched = async (url: string) => {
  const r = await get(url, {}, downloadMs());
  let bytes: Buffer;
  try { bytes = Buffer.from(await r.arrayBuffer()); }
  catch (e) { throw new Error(`asset library unreachable: ${reason(e)} (${new URL(url).pathname})`); }
  if (r.status !== 200 || !bytes.length) throw new Error(`asset library sent ${r.status !== 200 ? `HTTP ${r.status}, not the whole file,` : "an empty file"} for ${new URL(url).pathname}, so nothing was written: pick again.`);
  return bytes;
};

// --- Writing a pick into the project ---
// A pick's files are all in hand (downloaded whole, converted) before the first is written, and they are written in one
// step that awaits nothing, under a lock in the project's paprika3d/ (`locked`), so two servers picking into one project
// take turns. Each name is checked first: the same bytes there are reused, anything else is refused, and so is a path
// that leaves the project (through a link, or by an id with ".." in it). A new file is made under a temporary name of
// this pick's own beside its name, only when that name is free, and linked to its name, which fails when the name is
// taken: a file made between the check and the write is kept too, and no reader sees half a file. CREDITS.md is opened
// and checked before the first file is made, and appended to after the last. A pick that fails part-way takes back the
// files it made, each only while its name still holds that very file (device and inode) with the bytes the pick put in
// it (a new CREDITS.md: none), and removes no other: a file another writer has since written to in place stays.
// shortcut: Node opens no file relative to a folder's handle, so a folder is checked by its real path before a file is
// made in it and again once that file is open, before a byte is written: a link swapped in between gets one empty file,
// removed again, and a process that swaps links faster than the checks is not stopped; a native openat when that matters.
type Out = { dest: string; bytes: Buffer };
type Id = { dev: bigint; ino: bigint };
/** A file this pick made, under the name it was made with; `bytes`, for one left under a name of the project's (a placed
    file, a new CREDITS.md), is what the pick put in it. */
type Made = Id & { path: string; bytes?: Uint8Array };
/** A folder files are made in: its real path, and which folder that was when it was checked. */
type Anchor = Id & { real: string };
const BIG = { bigint: true, throwIfNoEntry: false } as const;
const same = (a: Id, b?: Id) => !!b && a.dev === b.dev && a.ino === b.ino;

/** Refuses `path` when it, or the deepest folder on the way to it that exists, is not inside the project. */
function within(cwd: string, path: string): void {
  const root = realpathSync(cwd);
  for (let at = path; ; at = dirname(at)) {
    if (!lstatSync(at, { throwIfNoEntry: false })) continue; // not made yet: nothing to follow
    let rel = "..";
    try { rel = relative(root, realpathSync(at)); } catch { /* a link to nothing is not followed either */ }
    if (rel.split(sep)[0] !== ".." && !isAbsolute(rel)) return;
    throw new Error(`pick: ${relative(cwd, at)} is outside the project (${cwd}) or links out of it, so nothing is written there: replace the link with a real folder or file, then pick again.`);
  }
}

/** Whether `dest` already is this file, which a pick made again reuses; throws when it holds anything else. */
function holds(cwd: string, { dest, bytes }: Out): boolean {
  within(cwd, dest);
  if (!lstatSync(dest, { throwIfNoEntry: false })) return false;
  let same = false;
  try { same = readFileSync(dest).equals(bytes); } catch { /* a folder or a file that cannot be read is not this asset */ }
  if (same) return true;
  throw new Error(`pick: ${relative(cwd, dest)} already exists and holds something else, which pick never overwrites: move, rename or delete it, then pick again.`);
}

/** `dir`, inside the project and made when missing, as the folder a pick's files are made in. */
function anchor(cwd: string, dir: string): Anchor {
  within(cwd, dir);
  mkdirSync(dir, { recursive: true });
  within(cwd, dir); // again: made through a link put there since
  const real = realpathSync(dir), { dev, ino } = lstatSync(real, { bigint: true });
  return { real, dev, ino };
}
/** Whether the folder is still the one checked: not moved, and no link put on the way to it. */
const still = (a: Anchor) => { try { return same(a, lstatSync(a.real, BIG)) && realpathSync(a.real) === a.real; } catch { return false; } };

/** Removes a file this pick made, while its name still holds it: a file that took the name since is another writer's,
    and so is one written to in place since (the same file, no longer the `bytes` the pick put in it), which stays.
    shortcut: the look and the removal are two calls, Node has no unlink by handle; a native unlinkat when that matters.
    Exported for its test alone (enterprise-pack.test.ts), which no pick can stage: a pick's write gives way to nobody. */
export const unmake = (m: Made) => {
  try { if (same(m, lstatSync(m.path, BIG)) && (!m.bytes || readFileSync(m.path).equals(m.bytes))) unlinkSync(m.path); }
  catch { /* it stays: nothing is removed in its place */ }
};

/** A new file at `path`, in `a`, holding `bytes`: made only when the name is free, and written only once the folder is
    seen to be the one checked and the name to hold the file just made. When that fails, the file it made is removed. */
function create(cwd: string, a: Anchor, path: string, bytes: Uint8Array): Made {
  const fd = openSync(path, "wx");
  let made: Made | undefined, done = false;
  try {
    const { dev, ino } = fstatSync(fd, { bigint: true });
    made = { path, dev, ino };
    if (!still(a) || !same(made, lstatSync(path, BIG)))
      throw new Error(`pick: ${relative(realpathSync(cwd), a.real) || "the project folder"} was moved, or replaced by a link, while the pick was being written, so nothing is written there: pick again.`);
    writeFileSync(fd, bytes);
    done = true;
    return made;
  } finally { closeSync(fd); if (!done && made) unmake(made); }
}

// what link() answers on a volume with no hard links (exFAT, FAT). shortcut: Windows' own code for it is not among them, untested there; add it when a pick fails on such a drive
const NO_LINKS = new Set(["EPERM", "ENOTSUP", "EOPNOTSUPP", "ENOSYS"]);

/** Makes `o.dest`, whole, unless something took the name first: the file it made, or nothing when the same file was there. */
function place(cwd: string, a: Anchor, o: Out): Made | undefined {
  const to = join(a.real, basename(o.dest));
  const tmp = create(cwd, a, join(a.real, `.${basename(o.dest)}.${randomUUID()}.tmp`), o.bytes);
  try {
    linkSync(tmp.path, to);
    return { ...tmp, path: to, bytes: o.bytes }; // the same file, under its name
  } catch (e) {
    const code = (e as NodeJS.ErrnoException).code ?? "";
    if (code === "EEXIST") { if (holds(cwd, o)) return; throw e; } // made meanwhile: the same file is reused, another kept
    if (!NO_LINKS.has(code)) throw e;
    // shortcut: a volume with no hard links gets an exclusive write, which a crash can leave half done; rename-noreplace when that matters
    return { ...create(cwd, a, to, o.bytes), bytes: o.bytes };
  } finally { unmake(tmp); }
}

/** `dir`'s CREDITS.md open to read and append, made empty when missing: a plain file with one name, opened through no
    link, so a credit never lands in another file by a symlink or a hard link. */
function openCredits(cwd: string, dir: string): { fd: number; made?: Made } {
  const a = anchor(cwd, dir), path = join(a.real, "CREDITS.md");
  const flags = constants.O_RDWR | constants.O_APPEND | (constants.O_NOFOLLOW ?? 0); // Windows has no O_NOFOLLOW: the look below refuses a link there
  let fd: number | undefined, made: Made | undefined, why = "";
  try {
    try { fd = openSync(path, flags); }
    catch (e) {
      if ((e as NodeJS.ErrnoException).code !== "ENOENT") throw e;
      made = { ...create(cwd, a, path, new Uint8Array()), bytes: new Uint8Array() }; // taken back only while still empty
      fd = openSync(path, flags);
    }
    const s = fstatSync(fd, { bigint: true });
    if (s.isFile() && Number(s.nlink) === 1 && same(s, lstatSync(path, BIG)) && still(a)) return { fd, made };
  } catch (e) { why = `: ${reason(e)}`; }
  if (fd !== undefined) closeSync(fd);
  if (made) unmake(made);
  throw new Error(`pick: ${relative(cwd, join(dir, "CREDITS.md"))} is not a plain file of its own (a folder, a link, or a file with a second name${why}), so no credit is appended to it and nothing was written: move or replace it, then pick again.`);
}

/** Puts a pick's files in the project, then credits it once in `dir`'s CREDITS.md: a line appended, so what a person
    or an earlier pick wrote there stays as it is. Every name, and CREDITS.md, is checked before the first file is made,
    and a pick that fails after that takes back the files it made. One writer at a time, in any process: the step under
    the lock awaits nothing, so no download or conversion is ever waited for with the lock held. */
function save(cwd: string, dir: string, files: Out[], credit?: string): Promise<void> {
  const home = anchor(cwd, join(cwd, "paprika3d")).real; // the lock's folder is the project's own too, never one a link leads out to
  harnessDir(cwd); // its .gitignore, only once the folder is seen to be the project's: harnessDir() looks at no link to it
  return locked(join(home, "assets"), () => {
    if (credit) within(cwd, join(dir, "CREDITS.md"));
    const todo = files.filter(o => !holds(cwd, o)), made: Made[] = [], folders = new Map<string, Anchor>();
    const credits = credit ? openCredits(cwd, dir) : undefined;
    let done = false;
    try {
      for (const o of todo) {
        const d = dirname(o.dest), a = folders.get(d) ?? anchor(cwd, d);
        folders.set(d, a);
        const m = place(cwd, a, o);
        if (m) made.push(m);
      }
      if (credits) {
        const old = readFileSync(credits.fd, "utf8");
        if (!`${old}\n`.includes(credit!)) writeSync(credits.fd, (old && !old.endsWith("\n") ? "\n" : "") + credit);
      }
      done = true;
    } finally {
      if (credits) closeSync(credits.fd);
      if (!done) { for (const m of made.reverse()) unmake(m); if (credits?.made) unmake(credits.made); }
    }
  });
}

/** A GLB's bytes as a GLB without its textures. shrink reads and writes files, and reads its source again after it has
    given way, so it works on a copy of these bytes in a temporary folder of this pick's own, removed whether it
    succeeds or not: a pack's file replaced meanwhile is never converted in place of the one that was checked. */
async function untextured(model: Buffer): Promise<Buffer> {
  const tmp = mkdtempSync(join(tmpdir(), "paprika3d-pick-"));
  try {
    const src = join(tmp, "in.glb"), out = join(tmp, "out.glb");
    writeFileSync(src, model);
    await shrink(src, { textures: false, out });
    return readFileSync(out);
  } finally { rmSync(tmp, { recursive: true, force: true }); }
}
const qs = (o: Record<string, unknown>) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => [k, String(v)])).toString();

/** A CC BY hit's licence with its author ("CC-BY-4.0 by Ana"), from the record's `author` or its attribution text, so
    who made a model shows before a pick (public #328); CC0 needs no credit and stays bare. */
const licence = (m: Model) => {
  const by = /^CC0/i.test(m.license) ? "" : (m.author || /" by (.+?)(?: \(https?:| is licensed)/.exec(m.attribution ?? "")?.[1] || "").trim();
  return by ? `${m.license} by ${by}` : m.license;
};
const safeSourcePage = (rawUrl?: string) => {
  if (!rawUrl) return "";
  try {
    const url = new URL(rawUrl);
    if (url.protocol === "https:" && !url.username && !url.password) return `source: ${url.origin}${url.pathname}`;
  } catch {}
  return "";
};
const sourcePage = (m: Model) => (!/^CC[ -]BY\b/i.test(m.license) ? "" : safeSourcePage(m.source_url));
const line = (h: Hit) => h.kind === "model"
  ? [h.m.uid, h.m.name, h.m.style, `${h.m.tris} tris`, `${h.m.mb} MB`, h.m.real_height_m ? `about ${h.m.real_height_m} m tall` : "", [h.m.rigged ? "rigged" : "", h.m.animated ? "animated" : ""].filter(Boolean).join(", "), h.m.usd_url ? h.m.glb_url ? "also USD" : "USD only" : "", licence(h.m), h.m.thumb_url, sourcePage(h.m)]
  : h.kind === "texture"
  ? [h.m.tid, h.m.name, `maps: ${Object.keys(h.m.maps).join(", ")}`, h.m.size_m ? `tiles every ${h.m.size_m.join(" × ")} m` : "", h.m.license, h.m.preview_url]
  : [h.m.hid, h.m.name, h.m.tags.join(", "), h.m.license, h.m.preview_url];

const CELL = 160; // px: five hits make an 800 × 160 sheet, about 170 image tokens (width × height / 750)
/** Runs in the page: the thumbnails (base64, null for one not fetched) in one row of `cell` px cells, each numbered as
    its hit's line is, as a JPEG (base64). */
async function drawSheet(pics: (string | null)[], cell: number): Promise<string> {
  const c = document.createElement("canvas"), g = c.getContext("2d")!;
  c.width = cell * pics.length; c.height = cell;
  g.fillStyle = "#222"; g.fillRect(0, 0, c.width, c.height);
  for (let i = 0; i < pics.length; i++) {
    const x = i * cell, b64 = pics[i];
    const img = b64 ? await createImageBitmap(new Blob([Uint8Array.fromBase64?.(b64) ?? Uint8Array.from(atob(b64), ch => ch.charCodeAt(0))])).catch(() => null) : null; // as PNG_BLOB in look.ts
    if (img) { const k = Math.min((cell - 4) / img.width, (cell - 4) / img.height), w = img.width * k, h = img.height * k; g.drawImage(img, x + (cell - w) / 2, (cell - h) / 2, w, h); }
    else { g.fillStyle = "#999"; g.font = "13px sans-serif"; g.fillText("no picture", x + 48, cell / 2 + 4); }
    g.fillStyle = "rgba(0, 0, 0, 0.75)"; g.fillRect(x + 2, 2, 24, 22);
    g.fillStyle = "#fff"; g.font = "bold 16px sans-serif"; g.fillText(String(i + 1), x + 9, 19);
  }
  return c.toDataURL("image/jpeg", 0.8).split(",")[1]!;
}
/** The hits' thumbnails as one sheet, drawn in the shared Chrome's bare page from bytes fetched here (5 s each, in
    parallel), so the page needs no network; one that fails leaves its cell saying so, and none at all throws its reason. */
async function contactSheet(chrome: Promise<Browser>, urls: (string | undefined)[]): Promise<string> {
  const why: string[] = [];
  const thumb = (u?: string) => u ? get(u, {}, 5_000).then(r => r.arrayBuffer()).then(b => Buffer.from(b).toString("base64")).catch(e => (why.push(reason(e)), null)) : null;
  const [pics, page] = await Promise.all([Promise.all(urls.map(thumb)), utilPage(chrome)]);
  if (!pics.some(Boolean)) throw new Error(why[0] ?? "no hit has a thumbnail");
  return page.evaluate(drawSheet, pics, CELL);
}

/** One numbered line per hit, then how to pick, reject or page, and with `chrome` a contact sheet of the hits (JPEG, base64).
    Ids in q.not are reported as rejected (models only: the API logs no texture or HDRI search) and left out of a fresh
    search; q.more leaves out everything this query has shown. With `cwd`, the hits are kept in the project's asset-hits.json. */
/** The style words the library filters models by (asset_search's `style` enum). */
export const STYLES = ["stylized", "realistic", "low-poly", "sci-fi", "scanned", "toon", "voxel"] as const;

/** The model filters a project's LOOK.md `## Assets` line sets for every search (paprika-make's sheets.md, "The Assets
 *  line": `style: low-poly · maxTris 5000 · asked · sources: ...`): its style when the library knows the word, and its
 *  maxTris. "a mix", or no line, sets none. */
export function lookFilters(cwd: string): { style?: string; maxTris?: number } {
  const file = join(cwd, "LOOK.md");
  if (!existsSync(file)) return {};
  const line = readFileSync(file, "utf8").match(/^## Assets[ \t]*\n([^\n]*)/m)?.[1] ?? "";
  const style = line.match(/\bstyle:\s*([a-z-]+)/i)?.[1]?.toLowerCase(), tris = Number(line.match(/\bmaxTris:?\s*([\d,]+)/i)?.[1]?.replace(/,/g, ""));
  return { ...style && (STYLES as readonly string[]).includes(style) ? { style } : {}, ...tris > 0 ? { maxTris: tris } : {} };
}

export function proceduralSkillHint(text: string): string {
  const rules: [RegExp, string, string][] = [
    [/\b(tree|trees|oak|pine|willow|aspen|forest|grove|foliage|bush)\b/i, "ez-tree", "procedural multi-species trees with .glb export"],
    [/\b(building|buildings|apartment|tenement|facade|skyline|city|brownstone)\b/i, "procedural-buildings", "modular instanced multi-story buildings"],
    [/\b(dungeon|wfc|village|town|roguelike)\b/i, "procedural-worlds", "Delaunay/MST dungeons and WFC tile villages"],
    [/\b(spider|walker|creature|mech|ik\b|legs?)\b/i, "procedural-ik", "zero-rig analytic IK legs and procedural walkers"],
    [/\b(rock|rocks|boulder|cliff|basalt|stone\s*arch|cave|outcrop)\b/i, "procedural-rocks", "erosion rocks, cliffs and SDF arches with .glb export"],
    [/\b(lantern|crate|bridge|barrel|chair|table|signpost|furniture|prop|props)\b/i, "prop-craft", "parametric hard-surface props with canvas PBR maps"],
  ];
  for (const [re, skill, desc] of rules) {
    if (re.test(text)) return `Procedural skill available: paprika3d://skills/${skill}/SKILL.md (${desc}).`;
  }
  return "";
}

export async function search(q: Query, agent: string, cwd?: string, chrome?: () => Promise<Browser>): Promise<{ text: string; sheet?: string }> {
  const manifestPath = process.env.PAPRIKA3D_ASSET_MANIFEST?.trim();
  if (manifestPath) return searchLocalManifest(manifestPath, q, cwd, chrome);
  const kind = q.kind ?? "model", not = q.not ?? [];
  const hasStyleRef = Boolean(q.styleRef || q.styleRefImage);
  if (!q.query && !q.image && !hasStyleRef) throw new Error("query is needed: what you want, e.g. \"wooden barrel\"; or an image of it");
  if (kind === "sprite") throw new Error("sprite search requires a local asset pack manifest (PAPRIKA3D_ASSET_MANIFEST); the hosted library serves model, texture, and hdri");
  if (q.image && kind !== "model") throw new Error("image search is for models only: give textures and HDRIs a query");
  if (hasStyleRef && kind !== "model") throw new Error("styleRef is for models only: give textures and HDRIs a query");
  if (q.styleRef && q.image) throw new Error("use either image or styleRef, not both");
  if (q.styleRef && !q.query) throw new Error("styleRef with a model id needs query (what object you want in that style)");
  // Resolve unambiguous short UID prefix for styleRef from session/project history (matching pick)
  let resolvedStyleUid = q.styleRef;
  if (resolvedStyleUid) {
    const known = [...new Set([...seen.keys(), ...cwd ? Object.keys(projectHits(cwd)) : []])];
    if (!known.includes(resolvedStyleUid)) {
      const m = known.filter(k => k.startsWith(resolvedStyleUid!));
      if (m.length === 1) resolvedStyleUid = m[0];
    }
  }
  const styleKey = q.styleRefImage ? `img:${q.styleRefImage.hash}` : resolvedStyleUid ? `uid:${resolvedStyleUid}` : "";
  const weightKey = hasStyleRef && q.styleWeight !== undefined ? `@${q.styleWeight}` : "";
  const key = `${kind}:${q.query ?? ""}:${q.image ? createHash("sha1").update(q.image).digest("hex") : ""}:${styleKey}${weightKey}`;
  const to = q.save && cwd ? savePath(cwd, q.save) : undefined; // refused before anything is searched
  if (to && !chrome) throw new Error("save writes the contact sheet, and sheet: false leaves it out: drop one of them");
  for (const id of not) { const h = seen.get(id); if (h?.kind === "model" && h.sid) await report("/feedback", agent, { search_id: h.sid, uid: id, verdict: "rejected" }); }
  const skip = q.more ? [...new Set([...not, ...shown.get(key) ?? []])] : not;
  let hits: Hit[];
  // a model search takes LOOK.md's Assets filters for whatever the call leaves out, and says so (never reads Board: or uploads images)
  const look = kind === "model" && cwd ? lookFilters(cwd) : {}, style = q.style ?? look.style, maxTris = q.maxTris ?? look.maxTris;
  const fromLook = [q.style === undefined && look.style ? `style ${look.style}` : "", q.maxTris === undefined && look.maxTris ? `maxTris ${look.maxTris}` : ""].filter(Boolean);
  const filters = { type: q.type, style, max_tris: maxTris && Math.round(maxTris), animated: q.animated, rigged: q.rigged, format: q.format };
  if (q.image) {
    const r = await (await get(`${resolveAssetApi()}/similar?${qs({ q: q.query, k: Math.min(100, 5 + skip.length), ...filters })}`,
      { method: "POST", headers: { "x-agent-model": agent, "content-type": "image/jpeg" }, body: Buffer.from(q.image, "base64") })).json() as any;
    hits = (r.hits as Model[]).map(m => ({ kind: "model", sid: r.search_id, m }));
  } else if (q.styleRefImage) {
    const body = Buffer.from(q.styleRefImage.data);
    if (q.query) {
      const r = await (await get(`${resolveAssetApi()}/pick?${qs({ q: q.query, by: "style", weight: q.styleWeight, ...filters, exclude: skip.join(",") || undefined })}`,
        { method: "POST", headers: { "x-agent-model": agent, "content-type": q.styleRefImage.mime }, body })).json() as any;
      hits = ((r.candidates ?? r.hits) as Model[]).map(m => ({ kind: "model", sid: r.search_id, m }));
    } else {
      const r = await (await get(`${resolveAssetApi()}/similar?${qs({ by: "style", weight: q.styleWeight, k: Math.min(100, 5 + skip.length), ...filters })}`,
        { method: "POST", headers: { "x-agent-model": agent, "content-type": q.styleRefImage.mime }, body })).json() as any;
      hits = (r.hits as Model[]).map(m => ({ kind: "model", sid: r.search_id, m }));
    }
  } else if (kind === "model") {
    const r = await api(`/pick?${qs({ q: q.query, ...filters, style_ref: resolvedStyleUid, ref_by: resolvedStyleUid ? "style" : undefined, style_weight: resolvedStyleUid ? q.styleWeight : undefined, exclude: skip.join(",") || undefined })}`, agent);
    hits = (r.candidates as Model[]).map(m => ({ kind, sid: r.search_id, m }));
  } else {
    const r = await api(`/${kind === "texture" ? "textures" : "hdris"}/search?${qs({ q: q.query, k: 5 + skip.length })}`, agent);
    hits = (r.hits as (Texture & Hdri)[]).map(m => ({ kind, m }) as Hit);
  }
  hits = hits.filter(h => !skip.includes(idOf(h))).slice(0, 5);
  const lookLine = fromLook.length ? `Filtered by LOOK.md's Assets line: ${fromLook.join(", ")} (a call's own style or maxTris replaces it).` : "";
  if (!hits.length) {
    const procHint = kind === "model" && q.query ? proceduralSkillHint(q.query) : "";
    throw new Error(`No ${kind} matches ${q.query ? `"${q.query}"` : "the image"}${skip.length ? " beyond the ones shown" : ""}. Try other words or fewer filters.${lookLine ? ` ${lookLine}` : ""}${procHint ? ` ${procHint}` : ""}`);
  }
  for (const h of hits) seen.set(idOf(h), h);
  // a cache: a project folder it cannot be written to costs only a later session's short-id pick
  try { if (cwd) writeFileSync(join(harnessDir(cwd), HITS), JSON.stringify({ ...projectHits(cwd), ...Object.fromEntries(hits.map(h => [idOf(h), { kind: h.kind, sid: h.kind === "model" ? h.sid : undefined }])) })); } catch {}
  shown.set(key, [...shown.get(key) ?? [], ...hits.map(idOf)]);
  if (cwd && kind === "model") logSourcing(cwd, s => { s.searches.push({ at: new Date().toISOString(), kind, query: q.query, image: q.image ? true : undefined, hits: hits.length }); });
  const text = [...hits.map((h, i) => `${i + 1}. ${line(h).filter(Boolean).join(" · ")}`),
    `Pick one with { pick: "<id>" }${kind === "model" ? " (real size, or height: units tall)" : ""}, search again with not: [ids] to reject these, or add more: true for the next ones.`,
    ...lookLine ? [lookLine] : []].join("\n");
  if (!chrome) return { text };
  // in all eight 2026-10-24 scene loops the agents fetched the thumbnail URLs with curl and tiled them by hand (22 Bash blocks in 6 sessions), and picks made blind were removed later (13 of 23)
  let sheet: string;
  try { sheet = await contactSheet(chrome(), hits.map(h => h.kind === "model" ? h.m.thumb_url : h.m.preview_url)); }
  catch (e) { return { text: `${text}\nNo contact sheet: ${reason(e)}` }; } // the search stands without it
  if (!to) return { text, sheet };
  mkdirSync(dirname(to), { recursive: true });
  writeFileSync(to, Buffer.from(sheet, "base64"));
  return { text: `${text}\nSaved the contact sheet to ${relative(cwd!, to)}, numbered as the lines are.`, sheet };
}

/** A contact sheet's file: a .jpg under the project. */
function savePath(cwd: string, path: string): string {
  const to = resolve(cwd, path), rel = relative(cwd, to);
  if (!rel || rel.split(sep)[0] === ".." || resolve(rel) === rel) throw new Error(`save: ${path} is outside the project (${cwd}); give a path under it, e.g. refs/assets/barrel.jpg`);
  if (!/\.jpe?g$/i.test(to)) throw new Error("save: the contact sheet is a JPEG; give a .jpg path, e.g. refs/assets/barrel.jpg");
  return to;
}

const isVite = (cwd: string) => {
  try {
    const p = JSON.parse(readFileSync(join(cwd, "package.json"), "utf8"));
    return !!(p.dependencies?.vite ?? p.devDependencies?.vite);
  } catch { return false; } // no or unreadable package.json: a plain page
};

// names the snippets themselves use, and JS keywords a model could be called
const TAKEN = new Set(["scene", "camera", "renderer", "controls", "clock", "light", "player", "world", "floor", "ground", "loader", "gltf", "box", "instanced", "v", "n", "mixer", "pmrem", "sky", "loadMap", "class", "new", "delete", "switch", "case", "default", "function", "return", "var", "let", "const", "if", "else", "for", "while", "do", "in", "of", "import", "export"]);

/** A camelCase identifier for a model name: "character-a" -> characterA. */
const varName = (name: string) => {
  const v = name.split(/[^A-Za-z0-9]+/).filter(Boolean).map((w, i) => i ? w[0]!.toUpperCase() + w.slice(1) : w.toLowerCase()).join("");
  return /^[a-z]/.test(v) && !TAKEN.has(v) ? v : `asset${v.charAt(0).toUpperCase()}${v.slice(1)}`;
};
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "asset";
const num = (x: number) => +x.toPrecision(4);
// texture maps by the material slot they fill; displacement moves vertices, so it needs a dense mesh and is left out
const SLOTS: Record<string, string> = { basecolor: "map", normal: "normalMap", roughness: "roughnessMap", metalness: "metalnessMap", ao: "aoMap", opacity: "alphaMap" };

/** Downloads a hit (by its id, or the start of the one id this session or the project's searches showed that starts so;
    from this session's searches, else looked up by id) into the project's assets/ (public/assets/ with vite) and returns
    where it went and a paste-ready loading snippet. A model's pick is reported to its search and the model credited
    once in CREDITS.md beside it. height scales a model to that many units tall, else to real size. */
export async function pick(id: string, kind: Kind, cwd: string, agent: string, height?: number, textures?: boolean, format?: "glb" | "usd", snippet?: "r3f"): Promise<string> {
  const manifestPath = process.env.PAPRIKA3D_ASSET_MANIFEST?.trim();
  if (manifestPath) return pickLocalManifest(manifestPath, id, cwd, height, textures, format);
  if (kind === "sprite") throw new Error("sprite pick requires a local asset pack manifest (PAPRIKA3D_ASSET_MANIFEST)");
  const file = projectHits(cwd), all = [...new Set([...seen.keys(), ...Object.keys(file)])], ids = all.includes(id) ? [id] : all.filter(k => k.startsWith(id));
  if (ids.length > 1) throw new Error(`pick: "${id}" matches ${ids.slice(0, 5).join(", ")}${ids.length > 5 ? ` and ${ids.length - 5} more` : ""}: give the whole id`);
  const full = ids[0] ?? id, was: Shown = ids.length ? seen.get(full) ?? file[full]! : { kind };
  const isShortPrefix = !ids.length && (full.length < 16 || /^[0-9a-f]{4,31}$/i.test(full));
  // a Sketchfab uid the library lacks got the API's bare 404 {"detail":"unknown uid"} (#122),
  // while an unmatched short prefix needs to say no shown hit in this project starts with it
  const h: Hit = seen.get(full) ?? { ...was, m: await api(`/${was.kind === "model" ? "asset" : was.kind === "texture" ? "textures" : "hdris"}/${encodeURIComponent(full)}`, agent).catch(e => {
    throw String(e?.message).startsWith("asset library answered 404") ? new Error(isShortPrefix
      ? `pick: no shown hit in this project starts with "${full}". Search by what it is (\`query\`) and pick from the hits, or give the full id.`
      : `pick: ${full} is not in the library. ${was.kind === "model"
        ? "Its models are a filtered subset of Objaverse's 2022 Sketchfab snapshot, so a model published later, or one the filter left out, has no id here"
        : `No ${was.kind === "texture" ? "texture" : "HDRI sky"} has that id`}: search by what it is (\`query\`) and pick from the hits.`) : e;
  }) } as Hit;
  const vite = isVite(cwd), dir = join(cwd, vite ? "public" : "", "assets"), base = vite ? "three/examples/jsm" : "three/addons";
  const url = (file: string) => relative(dir, file).split("\\").join("/"); // as the page loads it: assets/ at its root
  const saved: string[] = [], code: (string | null)[] = [];
  let where = "", heavy: string | null = null;
  if (snippet === "r3f" && (h.kind !== "model" || format === "usd" || !h.m.glb_url))
    throw new Error('pick: snippet: "r3f" requires a GLB model');
  if (h.kind === "model") {
    const m = h.m, usd = format === "usd" || !m.glb_url, src = usd ? m.usd_url : m.glb_url;
    if (!src) throw new Error(`pick: ${m.uid} has no USD file; pick it without format for its GLB`);
    if (usd && textures === false) throw new Error("pick: textures: false rewrites a GLB; give format: \"glb\" or leave textures out");
    // without its textures it has a name of its own, so the textured file a page already loads stays as it is
    const file = join(dir, `${slug(m.name)}-${m.uid.slice(0, 6)}${textures === false ? "-no-textures" : ""}${usd ? src.match(/\.usd[acz]?$/i)?.[0] ?? ".usdz" : ".glb"}`), v = varName(m.name);
    const got = await fetched(src);
    await save(cwd, dir, [{ dest: file, bytes: textures === false ? await untextured(got) : got }], `- ${m.name}: ${m.attribution}\n`);
    if (textures === false) where = `${relative(cwd, file)} without its textures`;
    saved.push(file);
    try { heavy = heavyPick(cwd, file, readModel(file)); } catch { /* a file model_audit cannot read: no size line */ }
    if (h.sid) await report(`/pick/${h.sid}`, agent, { uid: m.uid });
    const tall = m.bbox?.[1];
    // USDLoader (three r183+) gives a group holding its clips; GLTFLoader a result whose scene and animations are apart
    const root = usd ? "usd" : "gltf.scene", loaded = JSON.stringify(`assets/${url(file)}`);
    if (snippet === "r3f") {
      const component = v[0]!.toUpperCase() + v.slice(1) + "Model";
      const scale = height && tall ? `${height} / ${num(tall)}` : String(m.scale_to_real || 1);
      code.push(
        'import { useMemo } from "react";',
        'import { useLoader } from "@react-three/fiber";',
        'import { Box3, Vector3 } from "three";',
        `import { GLTFLoader } from "${base}/loaders/GLTFLoader.js";`,
        `import { MeshoptDecoder } from "${base}/libs/meshopt_decoder.module.js";`,
        `import { clone } from "${base}/utils/SkeletonUtils.js";`,
        "",
        `export function ${component}() {`,
        `  const { scene, animations } = useLoader(GLTFLoader, ${JSON.stringify(`${vite ? "/" : ""}assets/${url(file)}`)}, loader => loader.setMeshoptDecoder(MeshoptDecoder));`,
        "  const { object, offset } = useMemo(() => {",
        "    const copy = clone(scene);",
        "    const box = new Box3().setFromObject(copy);",
        "    const offset = new Vector3(-(box.min.x + box.max.x) / 2, -box.min.y, -(box.min.z + box.max.z) / 2);",
        "    return { object: copy, offset };",
        "  }, [scene]);",
        `  return <group scale={${scale}} animations={animations} dispose={null}>`,
        "    <group position={offset}><primitive object={object} /></group>",
        "  </group>;",
        "}",
        `// Render <${component} /> inside a Canvas (wrapped in Suspense if needed).`);
    } else code.push(
      ...usd ? [`import { USDLoader } from "${base}/loaders/USDLoader.js";`]
        : [`import { GLTFLoader } from "${base}/loaders/GLTFLoader.js";`, `import { MeshoptDecoder } from "${base}/libs/meshopt_decoder.module.js";`,
          `import { mergeGeometries as mergeInstances } from "${base}/utils/BufferGeometryUtils.js"; // its own name, beside the page's mergeGeometries`],
      "",
      `const ${v} = new THREE.Group();`,
      "{ // a block, so a second pick's snippet pastes beside this one",
      ...usd ? [`  const usd = await new USDLoader().loadAsync(${loaded});`]
        : ["  const loader = new GLTFLoader();", "  loader.setMeshoptDecoder(MeshoptDecoder);", `  const gltf = await loader.loadAsync(${loaded});`,
          "  // quantized (and normalized) vertex data to floats, GPU instances baked into one mesh, and a skinned mesh's pose",
          "  // in userData.posed, so geometry.applyMatrix4() and mergeGeometries() keep the shape and take every part",
          "  const instanced = [], v = new THREE.Vector3(), n = new THREE.Vector3();",
          "  gltf.scene.updateMatrixWorld(true);",
          "  gltf.scene.traverse(o => {",
          "    for (const [k, a] of Object.entries(o.geometry?.attributes ?? {})) if (a.isInstancedBufferAttribute) o.geometry.deleteAttribute(k);",
          "      else if (k !== \"skinIndex\" && (a.isInterleavedBufferAttribute || !(a.array instanceof Float32Array)))",
          "        o.geometry.setAttribute(k, new THREE.BufferAttribute(Float32Array.from({ length: a.count * a.itemSize }, (_, i) => a.getComponent(i / a.itemSize | 0, i % a.itemSize)), a.itemSize));",
          "    if (o.isInstancedMesh) instanced.push(o);",
          "    if (o.isSkinnedMesh) { // its skin places its vertices: merge or instance (o.userData.posed ?? o.geometry), never its bare geometry",
          "      const g = o.userData.posed = o.geometry.clone(), p = g.attributes.position, nl = g.attributes.normal;",
          "      for (let i = 0; i < p.count; i++) {",
          "        const at = o.applyBoneTransform(i, v.fromBufferAttribute(p, i).clone());",
          "        if (nl) nl.setXYZ(i, ...o.applyBoneTransform(i, v.add(n.fromBufferAttribute(nl, i))).sub(at).normalize().toArray());",
          "        p.setXYZ(i, at.x, at.y, at.z);",
          "      }",
          "      g.deleteAttribute(\"skinIndex\"); g.deleteAttribute(\"skinWeight\");",
          "    }",
          "  });",
          "  for (const o of instanced) { // EXT_mesh_gpu_instancing",
          "    const m = new THREE.Matrix4(), g = mergeInstances(Array.from({ length: o.count }, (_, i) => o.geometry.clone().applyMatrix4((o.getMatrixAt(i, m), m))));",
          "    const mesh = Object.assign(new THREE.Mesh(g, o.material), { name: o.name, castShadow: o.castShadow, receiveShadow: o.receiveShadow });",
          "    o.matrix.decompose(mesh.position, mesh.quaternion, mesh.scale);",
          "    o.parent.add(mesh); o.removeFromParent();",
          "  }"],
      `  const box = new THREE.Box3().setFromObject(${root});`,
      `  ${root}.position.set(-(box.min.x + box.max.x) / 2, -box.min.y, -(box.min.z + box.max.z) / 2); // origin to floor centre`,
      `  ${v}.add(${root});`,
      m.animated ? `  ${v}.animations = ${usd ? "usd" : "gltf"}.animations;` : null,
      "}",
      height && tall ? `${v}.scale.setScalar(${height} / ${num(tall)}); // ${height} units tall`
        : m.scale_to_real ? `${v}.scale.setScalar(${m.scale_to_real}); // real size${m.real_height_m ? `, about ${m.real_height_m} m tall` : ""}` : null,
      `scene.add(${v});`,
      ...m.animated ? [`const ${v}Mixer = new THREE.AnimationMixer(${v});`,
        `${v}Mixer.clipAction(${v}.animations[0]).play(); // ${v}Mixer.update(dt) each frame; ${v}.animations holds every clip by name`] : []);
  } else if (h.kind === "texture") {
    const m = h.m, folder = join(dir, "textures", m.tid), maps = Object.keys(m.maps).filter(k => SLOTS[k] && m.maps[k]!["1k"]);
    const out: Out[] = [];
    for (const k of maps) out.push({ dest: join(folder, k + (m.maps[k]!["1k"]!.match(/\.\w+$/)?.[0] ?? ".webp")), bytes: await fetched(m.maps[k]!["1k"]!) });
    await save(cwd, dir, out);
    saved.push(...out.map(o => o.dest));
    where = `${relative(cwd, folder)}/: ${maps.join(", ")}`;
    const [w, d] = m.size_m ?? [1, 1];
    code.push(
      `const ${varName(m.name)} = (() => {`,
      `  const loadMap = (file, srgb) => {`,
      `    const t = new THREE.TextureLoader().load(${JSON.stringify(`assets/${url(folder)}/`)} + file);`,
      `    t.wrapS = t.wrapT = THREE.RepeatWrapping;`,
      `    t.repeat.set(10 / ${num(w!)}, 10 / ${num(d!)}); // a 10 × 10 m surface with 0-1 UVs; with UVs in metres, 1 / ${num(w!)}`,
      `    if (srgb) t.colorSpace = THREE.SRGBColorSpace; // colour map only`,
      `    return t;`,
      `  };`,
      `  return new THREE.MeshStandardMaterial({`,
      ...saved.map((f, i) => `    ${SLOTS[maps[i]!]}: loadMap(${JSON.stringify(url(f).split("/").pop())}${maps[i] === "basecolor" ? ", true" : ""}),`),
      maps.includes("metalness") ? "    metalness: 1, // the map sets it" : null,
      maps.includes("opacity") ? "    alphaTest: 0.5," : null,
      "  });",
      "})();");
  } else {
    const m = h.m, src = m.urls["1k"] ?? Object.values(m.urls)[0]!, ext = src.match(/\.(\w+)$/)?.[1] ?? "hdr", file = join(dir, "hdri", `${m.hid}.${ext}`);
    await save(cwd, dir, [{ dest: file, bytes: await fetched(src) }]);
    saved.push(file);
    // HDRLoader replaced RGBELoader in three r180; an older install in the project has only RGBELoader
    const loaders = join(cwd, "node_modules", "three", "examples", "jsm", "loaders");
    const L = ext === "exr" ? "EXRLoader" : !existsSync(join(loaders, "HDRLoader.js")) && existsSync(join(loaders, "RGBELoader.js")) ? "RGBELoader" : "HDRLoader";
    code.push(
      `import { ${L} } from "${base}/loaders/${L}.js";`,
      "",
      "{",
      "  const pmrem = new THREE.PMREMGenerator(renderer);",
      `  const sky = await new ${L}().loadAsync(${JSON.stringify(`assets/${url(file)}`)});`,
      "  scene.environment = pmrem.fromEquirectangular(sky).texture;",
      "  sky.mapping = THREE.EquirectangularReflectionMapping;",
      "  scene.background = sky; // the sky as backdrop; leave this line out to keep your own",
      "  pmrem.dispose();",
      "}");
  }
  return [
    ...full === id ? [] : [`Picked ${full}, the one shown id that starts with "${id}".`],
    `Saved ${where || relative(cwd, saved[0]!)} (${h.m.name}, ${h.m.license})${h.kind === "model" ? `; credited in ${relative(cwd, join(dir, "CREDITS.md"))}` : ""}`,
    ...(vite || h.kind === "texture" ? [] : ["If the import map has no `three/addons/`, map it to three's `examples/jsm/` folder."]),
    ...heavy ? [heavy] : [],
    snippet === "r3f" ? "```jsx" : "```js", ...code.filter(l => l !== null), "```",
  ].join("\n");
}

// --- In-process local asset pack manifest reader (PAPRIKA3D_ASSET_MANIFEST) ---
// Strictly self-contained (node: APIs only, zero network requests, zero private-module imports).

interface LocalSpriteAtlas {
  width: number;
  height: number;
  frameWidth?: number;
  frameHeight?: number;
  frames?: number | { name?: string; x: number; y: number; w: number; h: number }[];
  animations?: Record<string, unknown>;
  atlasFile?: string;
}

interface LocalManifestSlot {
  slotId: string;
  kind: Kind;
  file: string;
  sha256: string;
  name: string;
  tags?: string[];
  style?: string;
  dimensions?: { width: number; height: number; depth?: number };
  realHeightM?: number | null;
  bbox?: number[];
  tris?: number;
  mb: number;
  animated?: boolean;
  rigged?: boolean;
  spriteAtlas?: LocalSpriteAtlas;
  textureMaps?: Record<string, string>;
  previewFile?: string;
  provenance?: { source?: string; provider?: string; license?: string; author?: string; source_url?: string; sourceUrl?: string; attribution?: string };
}

interface LocalManifest {
  v: number;
  packId: string;
  version: string;
  artDirection?: { style?: string; maxTris?: number };
  license?: { name?: string; holder?: string; attribution?: string };
  slots: LocalManifestSlot[];
}

const SHA256_RE = /^[0-9a-f]{64}$/i;
const localShown = new Map<string, string[]>();

function loadLocalManifest(rawPath: string): { manifest: LocalManifest; packDirReal: string } {
  let manifestFile = resolve(rawPath);
  if (!existsSync(manifestFile)) throw new Error(`local asset manifest not found: ${manifestFile}`);
  if (statSync(manifestFile).isDirectory()) manifestFile = join(manifestFile, "pack.json");
  if (!existsSync(manifestFile)) throw new Error(`local asset manifest not found: ${manifestFile}`);
  let parsed: unknown;
  try { parsed = JSON.parse(readFileSync(manifestFile, "utf8")); }
  catch (e) { throw new Error(`local asset manifest is not valid JSON (${manifestFile}): ${reason(e)}`); }
  const m = parsed as Partial<LocalManifest>;
  if (!m || typeof m !== "object" || m.v !== 1 || !Array.isArray(m.slots)) {
    throw new Error(`local asset manifest ${manifestFile} must be a v1 pack.json with a slots array`);
  }
  return { manifest: m as LocalManifest, packDirReal: realpathSync(dirname(manifestFile)) };
}

/** Verifies a manifest relative path stays strictly inside `packDirReal` after `realpathSync`. */
function resolveLocalPackFile(packDirReal: string, relFile: string): string {
  if (typeof relFile !== "string" || !relFile || relFile.includes("\\") || relFile.includes("\0") || isAbsolute(relFile) || relFile.startsWith("/")) {
    throw new Error(`local asset manifest: unsafe asset path "${relFile}"`);
  }
  const parts = relFile.split("/");
  if (parts.some(p => p === "" || p === "." || p === "..")) {
    throw new Error(`local asset manifest: unsafe asset path "${relFile}"`);
  }
  const candidate = resolve(packDirReal, relFile);
  if (!existsSync(candidate)) throw new Error(`local asset manifest: file missing "${relFile}"`);
  const realTarget = realpathSync(candidate);
  const rel = relative(packDirReal, realTarget);
  if (!rel || rel.startsWith("..") || isAbsolute(rel)) {
    throw new Error(`local asset manifest: path "${relFile}" escapes pack directory`);
  }
  return realTarget;
}

/** A pack file's bytes, read once and checked against `expectedSha256`: a pick writes or converts these bytes and never
    reads the file again, so one replaced after the check is not taken for the file the manifest names. */
function localPackBytes(packDirReal: string, relFile: string, expectedSha256?: string): Buffer {
  const file = resolveLocalPackFile(packDirReal, relFile);
  if (expectedSha256 && !SHA256_RE.test(expectedSha256)) {
    throw new Error(`local asset manifest: invalid sha256 "${expectedSha256}" for "${relFile}"`);
  }
  const bytes = readFileSync(file);
  if (expectedSha256) {
    const actual = createHash("sha256").update(bytes).digest("hex");
    if (actual !== expectedSha256.toLowerCase()) {
      throw new Error(`local asset manifest: SHA-256 mismatch for "${relFile}" (expected ${expectedSha256}, got ${actual})`);
    }
  }
  return bytes;
}

const tokenizeLocal = (text: string) => text.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);

function matchLocalSlotPattern(slotId: string, pattern: string): boolean {
  const norm = pattern.trim().toLowerCase(), id = slotId.toLowerCase();
  if (!norm || id === norm) return true;
  if (norm.includes("*")) {
    const escaped = norm.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*");
    return new RegExp(`^${escaped}$`).test(id);
  }
  return id.startsWith(norm + ".");
}

function excludedLocalSlot(slot: LocalManifestSlot, skip: string[]): boolean {
  const shortId = slot.sha256.slice(0, 16).toLowerCase();
  for (const raw of skip) {
    const item = raw.trim().toLowerCase();
    if (!item) continue;
    if (slot.slotId.toLowerCase() === item || shortId === item || slot.sha256.toLowerCase() === item) return true;
    if (item.length >= 6 && /^[0-9a-f]+$/.test(item) && slot.sha256.toLowerCase().startsWith(item)) return true;
  }
  return false;
}

function scoreLocalSlot(slot: LocalManifestSlot, manifest: LocalManifest, query: string): number {
  const qNorm = query.trim().toLowerCase();
  if (!qNorm) return 1;
  const tokens = tokenizeLocal(qNorm);
  if (!tokens.length) return 1;
  const slotLower = slot.slotId.toLowerCase();
  const slotParts = slotLower.split(/[._-]+/);
  const nameLower = slot.name.toLowerCase();
  const nameTokens = tokenizeLocal(nameLower);
  const tagsLower = (slot.tags ?? []).map(t => t.toLowerCase());
  const styleLower = (slot.style ?? manifest.artDirection?.style ?? "").toLowerCase();
  const providerLower = (slot.provenance?.provider ?? "").toLowerCase();
  let score = 0;
  if (slotLower === qNorm) score += 100;
  if (nameLower === qNorm) score += 80;
  if (nameLower.includes(qNorm)) score += 20;
  if (slotLower.includes(qNorm)) score += 20;
  let matched = 0;
  for (const tok of tokens) {
    let ts = 0;
    if (slotParts.includes(tok)) ts += 30;
    else if (slotLower.includes(tok)) ts += 12;
    if (nameTokens.includes(tok)) ts += 25;
    else if (nameLower.includes(tok)) ts += 10;
    if (tagsLower.includes(tok)) ts += 22;
    else if (tagsLower.some(t => t.includes(tok))) ts += 8;
    if (styleLower && styleLower === tok) ts += 6;
    if (slot.kind === tok) ts += 6;
    if (providerLower && providerLower.includes(tok)) ts += 4;
    if (ts > 0) { matched++; score += ts; }
  }
  if (matched === tokens.length && tokens.length > 1) score += 15;
  return score;
}

function localAttribution(slot: LocalManifestSlot, manifest: LocalManifest): string {
  if (slot.provenance?.attribution) return slot.provenance.attribution;
  if (manifest.license?.attribution) return manifest.license.attribution;
  const lic = slot.provenance?.license ?? manifest.license?.name ?? "Private";
  const by = slot.provenance?.author ?? slot.provenance?.provider ?? manifest.license?.holder ?? manifest.packId;
  return `"${slot.name}" by ${by} (${lic})`;
}

function localHitLine(slot: LocalManifestSlot, manifest: LocalManifest): string {
  const shortId = slot.sha256.slice(0, 16);
  const licName = slot.provenance?.license ?? manifest.license?.name ?? "Private";
  const lic = licence({ license: licName, author: slot.provenance?.author, attribution: slot.provenance?.attribution ?? "" } as Model);
  const rawSourceUrl = slot.provenance?.source_url ?? slot.provenance?.sourceUrl;
  const srcPage = /^CC0/i.test(licName) ? "" : safeSourcePage(rawSourceUrl);
  const style = slot.style ?? manifest.artDirection?.style;
  if (slot.kind === "model") {
    const flags = [slot.rigged ? "rigged" : "", slot.animated ? "animated" : ""].filter(Boolean).join(", ");
    return [slot.slotId, shortId, slot.name, style, `${slot.tris ?? 0} tris`, `${slot.mb} MB`,
      slot.realHeightM ? `about ${slot.realHeightM} m tall` : "", flags, lic, srcPage].filter(Boolean).join(" · ");
  }
  if (slot.kind === "sprite") {
    const a = slot.spriteAtlas;
    const w = a?.width ?? slot.dimensions?.width ?? 0, h = a?.height ?? slot.dimensions?.height ?? 0;
    const frameInfo = a?.frameWidth && a?.frameHeight ? `frame ${a.frameWidth}x${a.frameHeight}` : "";
    const frameCount = typeof a?.frames === "number" ? `${a.frames} frames` : Array.isArray(a?.frames) ? `${a.frames.length} frames` : "";
    return [slot.slotId, shortId, slot.name, w && h ? `${w}x${h}px` : "", frameInfo, frameCount, `${slot.mb} MB`, lic, srcPage].filter(Boolean).join(" · ");
  }
  if (slot.kind === "texture") {
    const maps = Object.keys(slot.textureMaps ?? { basecolor: slot.file }).join(", ");
    const sz = slot.dimensions ? `tiles every ${slot.dimensions.width} × ${slot.dimensions.height} m` : "";
    return [slot.slotId, shortId, slot.name, `maps: ${maps}`, sz, lic, srcPage].filter(Boolean).join(" · ");
  }
  return [slot.slotId, shortId, slot.name, (slot.tags ?? []).join(", "), lic, srcPage].filter(Boolean).join(" · ");
}

async function localContactSheet(chrome: Promise<Browser>, packDirReal: string, slots: LocalManifestSlot[]): Promise<string | undefined> {
  const pics: (string | null)[] = slots.map(slot => {
    const candidate = slot.previewFile ?? (slot.kind === "sprite" || slot.kind === "texture" ? slot.file : undefined);
    if (!candidate) return null;
    try {
      const realFile = resolveLocalPackFile(packDirReal, candidate);
      if (!/\.(png|jpe?g|webp|gif)$/i.test(realFile)) return null;
      return readFileSync(realFile).toString("base64");
    } catch { return null; }
  });
  if (!pics.some(Boolean)) return undefined;
  const page = await utilPage(chrome);
  return page.evaluate(drawSheet, pics, CELL);
}

async function searchLocalManifest(manifestPath: string, q: Query, cwd?: string, chrome?: () => Promise<Browser>): Promise<{ text: string; sheet?: string }> {
  const { manifest, packDirReal } = loadLocalManifest(manifestPath);
  if (!q.query && !q.slot && !q.image) throw new Error("query or slot is needed when searching a local asset manifest");
  const to = q.save && cwd ? savePath(cwd, q.save) : undefined;
  if (to && !chrome) throw new Error("save writes the contact sheet, and sheet: false leaves it out: drop one of them");
  const wantKind = q.kind ?? (q.slot ? undefined : "model");
  const not = q.not ?? [];
  const key = `local:${manifest.packId}:${wantKind ?? "any"}:${q.slot ?? ""}:${q.query ?? ""}`;
  const skip = q.more ? [...new Set([...not, ...localShown.get(key) ?? []])] : not;
  const look = wantKind === "model" && cwd ? lookFilters(cwd) : {};
  const style = q.style ?? look.style, maxTris = q.maxTris ?? look.maxTris;
  const fromLook = [q.style === undefined && look.style ? `style ${look.style}` : "", q.maxTris === undefined && look.maxTris ? `maxTris ${look.maxTris}` : ""].filter(Boolean);

  const scored: { slot: LocalManifestSlot; score: number }[] = [];
  for (const slot of manifest.slots) {
    if (wantKind && slot.kind !== wantKind) continue;
    if (q.slot && !matchLocalSlotPattern(slot.slotId, q.slot)) continue;
    if (style && slot.kind === "model") {
      const slotStyle = (slot.style ?? manifest.artDirection?.style ?? "").toLowerCase();
      if (slotStyle !== style.toLowerCase()) continue;
    }
    if (maxTris !== undefined && slot.kind === "model" && (slot.tris ?? 0) > maxTris) continue;
    if (q.animated !== undefined && Boolean(slot.animated) !== q.animated) continue;
    if (q.rigged !== undefined && Boolean(slot.rigged) !== q.rigged) continue;
    if (skip.length && excludedLocalSlot(slot, skip)) continue;
    const score = scoreLocalSlot(slot, manifest, q.query ?? "");
    if (q.query && q.query.trim() && score <= 0) continue;
    scored.push({ slot, score });
  }
  scored.sort((a, b) => b.score - a.score || a.slot.slotId.localeCompare(b.slot.slotId));
  const hits = scored.slice(0, 5).map(x => x.slot);
  const lookLine = fromLook.length ? `Filtered by LOOK.md's Assets line: ${fromLook.join(", ")} (a call's own style or maxTris replaces it).` : "";
  if (!hits.length) {
    throw new Error(`No ${wantKind ?? "asset"} matches ${q.query ? `"${q.query}"` : q.slot ? `slot "${q.slot}"` : "the filter"} in local pack "${manifest.packId}@${manifest.version}"${skip.length ? " beyond the ones shown" : ""}. Try other words or fewer filters.${lookLine ? ` ${lookLine}` : ""}`);
  }
  localShown.set(key, [...localShown.get(key) ?? [], ...hits.map(s => s.slotId)]);
  try {
    if (cwd) {
      writeFileSync(join(harnessDir(cwd), HITS), JSON.stringify({
        ...projectHits(cwd),
        ...Object.fromEntries(hits.flatMap(s => [[s.slotId, { kind: s.kind }], [s.sha256.slice(0, 16), { kind: s.kind }]])),
      }));
    }
  } catch {}
  if (cwd && (wantKind === "model" || hits.some(h => h.kind === "model"))) {
    logSourcing(cwd, s => { s.searches.push({ at: new Date().toISOString(), kind: wantKind ?? "model", query: q.query ?? q.slot, hits: hits.length }); });
  }
  const text = [
    ...hits.map((slot, i) => `${i + 1}. ${localHitLine(slot, manifest)}`),
    `Pick one with { pick: "<slotId or id>" }${wantKind === "model" ? " (real size, or height: units tall)" : ""}, search again with not: [ids] to reject these, or add more: true for the next ones. (local pack ${manifest.packId}@${manifest.version})`,
    ...lookLine ? [lookLine] : [],
  ].join("\n");
  if (!chrome) return { text };
  let sheet: string | undefined;
  try { sheet = await localContactSheet(chrome(), packDirReal, hits); }
  catch (e) { return { text: `${text}\nNo contact sheet: ${reason(e)}` }; }
  if (!sheet) return { text };
  if (!to) return { text, sheet };
  mkdirSync(dirname(to), { recursive: true });
  writeFileSync(to, Buffer.from(sheet, "base64"));
  return { text: `${text}\nSaved the contact sheet to ${relative(cwd!, to)}, numbered as the lines are.`, sheet };
}

function findLocalManifestSlot(manifest: LocalManifest, rawId: string): LocalManifestSlot {
  const key = rawId.trim();
  if (!key) throw new Error("pick: asset id or slotId is required");
  const lower = key.toLowerCase();
  const exactSlot = manifest.slots.find(s => s.slotId === key || s.slotId.toLowerCase() === lower);
  if (exactSlot) return exactSlot;
  const exactSha = manifest.slots.find(s => s.sha256.toLowerCase() === lower);
  if (exactSha) return exactSha;
  if (lower.length >= 6 && /^[0-9a-f]+$/.test(lower)) {
    const matches = manifest.slots.filter(s => s.sha256.toLowerCase().startsWith(lower));
    if (matches.length === 1) return matches[0]!;
    if (matches.length > 1) throw new Error(`pick: "${key}" matches ${matches.map(s => s.slotId).join(", ")}; provide the full slotId or a longer hash prefix`);
  }
  const slotPrefix = manifest.slots.filter(s => s.slotId.toLowerCase().startsWith(lower));
  if (slotPrefix.length === 1) return slotPrefix[0]!;
  if (slotPrefix.length > 1) throw new Error(`pick: "${key}" matches ${slotPrefix.map(s => s.slotId).join(", ")}; give the whole slotId`);
  const byName = manifest.slots.filter(s => s.name.toLowerCase() === lower);
  if (byName.length === 1) return byName[0]!;
  if (byName.length > 1) throw new Error(`pick: name "${key}" matches ${byName.map(s => s.slotId).join(", ")}; give the slotId`);
  throw new Error(`pick: "${key}" is not in local asset pack "${manifest.packId}@${manifest.version}"; search first to list available slots`);
}

async function pickLocalManifest(manifestPath: string, id: string, cwd: string, height?: number, textures?: boolean, format?: "glb" | "usd"): Promise<string> {
  const { manifest, packDirReal } = loadLocalManifest(manifestPath);
  const slot = findLocalManifestSlot(manifest, id);
  const src = localPackBytes(packDirReal, slot.file, slot.sha256); // read once: the bytes checked are the bytes saved
  const vite = isVite(cwd), dir = join(cwd, vite ? "public" : "", "assets"), base = vite ? "three/examples/jsm" : "three/addons";
  const url = (file: string) => relative(dir, file).split("\\").join("/");
  const lic = slot.provenance?.license ?? manifest.license?.name ?? "Private";
  const credit = `- ${slot.name} (${slot.slotId}): ${localAttribution(slot, manifest)}\n`;
  const saved: string[] = [], code: (string | null)[] = [];
  let where = "", heavy: string | null = null;

  if (slot.kind === "model") {
    const ext = extname(slot.file).toLowerCase() || ".glb";
    const usd = format === "usd" || /^\.usd[acz]?$/.test(ext);
    if (format === "usd" && !/^\.usd[acz]?$/.test(ext)) throw new Error(`pick: ${slot.slotId} has no USD file in local pack "${manifest.packId}"`);
    if (usd && textures === false) throw new Error("pick: textures: false rewrites a GLB; give format: \"glb\" or leave textures out");
    // without its textures it is a GLB with a name of its own, as the hosted library's pick is
    const dest = join(dir, `${slug(slot.name)}-${slot.sha256.slice(0, 6)}${textures === false ? "-no-textures.glb" : ext}`);
    await save(cwd, dir, [{ dest, bytes: textures === false ? await untextured(src) : src }], credit);
    if (textures === false) where = `${relative(cwd, dest)} without its textures`;
    saved.push(dest);
    try { heavy = heavyPick(cwd, dest, readModel(dest)); } catch {}
    const v = varName(slot.name), tall = slot.bbox?.[1], root = usd ? "usd" : "gltf.scene", loaded = JSON.stringify(`assets/${url(dest)}`);
    const scaleToReal = slot.realHeightM && tall && tall > 0 ? +(slot.realHeightM / tall).toPrecision(4) : null;
    code.push(
      ...usd ? [`import { USDLoader } from "${base}/loaders/USDLoader.js";`]
        : [`import { GLTFLoader } from "${base}/loaders/GLTFLoader.js";`, `import { MeshoptDecoder } from "${base}/libs/meshopt_decoder.module.js";`],
      "",
      `const ${v} = new THREE.Group();`,
      "{",
      ...usd ? [`  const usd = await new USDLoader().loadAsync(${loaded});`]
        : ["  const loader = new GLTFLoader();", "  loader.setMeshoptDecoder(MeshoptDecoder);", `  const gltf = await loader.loadAsync(${loaded});`],
      `  const box = new THREE.Box3().setFromObject(${root});`,
      `  ${root}.position.set(-(box.min.x + box.max.x) / 2, -box.min.y, -(box.min.z + box.max.z) / 2); // origin to floor centre`,
      `  ${v}.add(${root});`,
      slot.animated ? `  ${v}.animations = ${usd ? "usd" : "gltf"}.animations;` : null,
      "}",
      height && tall ? `${v}.scale.setScalar(${height} / ${num(tall)}); // ${height} units tall`
        : scaleToReal ? `${v}.scale.setScalar(${scaleToReal}); // real size${slot.realHeightM ? `, about ${slot.realHeightM} m tall` : ""}` : null,
      `scene.add(${v});`,
    );
  } else if (slot.kind === "sprite") {
    const ext = extname(slot.file).toLowerCase() || ".png";
    const stem = `${slug(slot.name)}-${slot.sha256.slice(0, 6)}`;
    const dest = join(dir, "sprites", `${stem}${ext}`);
    const out: Out[] = [{ dest, bytes: src }];
    let atlasRel: string | undefined;
    if (slot.spriteAtlas?.atlasFile) {
      const atlasDest = join(dir, "sprites", `${stem}.atlas.json`);
      out.push({ dest: atlasDest, bytes: localPackBytes(packDirReal, slot.spriteAtlas.atlasFile) });
      atlasRel = `assets/${url(atlasDest)}`;
    }
    await save(cwd, dir, out, credit);
    saved.push(...out.map(o => o.dest));
    const v = varName(slot.name), spriteUrl = JSON.stringify(`assets/${url(dest)}`);
    const atlas = slot.spriteAtlas;
    const cols = atlas?.width && atlas?.frameWidth ? Math.max(1, Math.floor(atlas.width / atlas.frameWidth)) : 1;
    const rows = atlas?.height && atlas?.frameHeight ? Math.max(1, Math.floor(atlas.height / atlas.frameHeight)) : 1;
    where = atlasRel ? `${relative(cwd, dest)} + ${relative(cwd, saved[1]!)}` : relative(cwd, dest);
    code.push(
      `const ${v}Texture = await new THREE.TextureLoader().loadAsync(${spriteUrl});`,
      `${v}Texture.colorSpace = THREE.SRGBColorSpace;`,
      `${v}Texture.magFilter = THREE.NearestFilter;`,
      cols > 1 || rows > 1 ? `${v}Texture.repeat.set(1 / ${cols}, 1 / ${rows}); // ${cols}x${rows} sprite sheet` : null,
      atlasRel ? `const ${v}Atlas = await (await window.fetch(${JSON.stringify(atlasRel)})).json();` : null,
      `const ${v}Sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: ${v}Texture, transparent: true }));`,
      `scene.add(${v}Sprite);`,
    );
  } else if (slot.kind === "texture") {
    const folder = join(dir, "textures", slug(slot.slotId));
    const rawMaps = slot.textureMaps ?? { basecolor: slot.file };
    const maps = Object.keys(rawMaps).filter(k => SLOTS[k]);
    const out: Out[] = [];
    for (const k of maps) {
      const relMap = rawMaps[k]!;
      out.push({ dest: join(folder, `${k}${extname(relMap) || ".png"}`), bytes: relMap === slot.file ? src : localPackBytes(packDirReal, relMap) });
    }
    await save(cwd, dir, out, credit);
    saved.push(...out.map(o => o.dest));
    where = `${relative(cwd, folder)}/: ${maps.join(", ")}`;
    const w = slot.dimensions?.width ?? 1, d = slot.dimensions?.height ?? 1;
    code.push(
      `const ${varName(slot.name)} = (() => {`,
      `  const loadMap = (file, srgb) => {`,
      `    const t = new THREE.TextureLoader().load(${JSON.stringify(`assets/${url(folder)}/`)} + file);`,
      `    t.wrapS = t.wrapT = THREE.RepeatWrapping;`,
      `    t.repeat.set(10 / ${num(w)}, 10 / ${num(d)});`,
      `    if (srgb) t.colorSpace = THREE.SRGBColorSpace;`,
      `    return t;`,
      `  };`,
      `  return new THREE.MeshStandardMaterial({`,
      ...saved.map((f, i) => `    ${SLOTS[maps[i]!]}: loadMap(${JSON.stringify(url(f).split("/").pop())}${maps[i] === "basecolor" ? ", true" : ""}),`),
      maps.includes("metalness") ? "    metalness: 1," : null,
      maps.includes("opacity") ? "    alphaTest: 0.5," : null,
      "  });",
      "})();",
    );
  } else {
    const ext = extname(slot.file).replace(/^\./, "") || "hdr";
    const dest = join(dir, "hdri", `${slug(slot.slotId)}-${slot.sha256.slice(0, 6)}.${ext}`);
    await save(cwd, dir, [{ dest, bytes: src }], credit);
    saved.push(dest);
    const loaders = join(cwd, "node_modules", "three", "examples", "jsm", "loaders");
    const L = ext === "exr" ? "EXRLoader" : !existsSync(join(loaders, "HDRLoader.js")) && existsSync(join(loaders, "RGBELoader.js")) ? "RGBELoader" : "HDRLoader";
    code.push(
      `import { ${L} } from "${base}/loaders/${L}.js";`,
      "",
      "{",
      "  const pmrem = new THREE.PMREMGenerator(renderer);",
      `  const sky = await new ${L}().loadAsync(${JSON.stringify(`assets/${url(dest)}`)});`,
      "  scene.environment = pmrem.fromEquirectangular(sky).texture;",
      "  sky.mapping = THREE.EquirectangularReflectionMapping;",
      "  scene.background = sky;",
      "  pmrem.dispose();",
      "}",
    );
  }
  return [
    ...slot.slotId === id ? [] : [`Picked ${slot.slotId} (${slot.sha256.slice(0, 16)}) from local pack ${manifest.packId}@${manifest.version}.`],
    `Saved ${where || relative(cwd, saved[0]!)} (${slot.name}, ${lic}); credited in ${relative(cwd, join(dir, "CREDITS.md"))}`,
    ...(vite || slot.kind === "texture" || slot.kind === "sprite" ? [] : ["If the import map has no `three/addons/`, map it to three's `examples/jsm/` folder."]),
    ...heavy ? [heavy] : [],
    "```js", ...code.filter(l => l !== null), "```",
  ].join("\n");
}
