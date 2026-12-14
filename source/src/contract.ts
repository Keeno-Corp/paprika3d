// The game contract: what the user's prompt promises, as keypoints the harness can check (precondition through
// setState, a bounded list of inputs, predicates over observe()). A fresh subagent writes it from the prompt; the harness
// validates and saves it as `<project>/game-contract.json` and keeps its hash in `$PAPRIKA3D_HOME/issued.json`,
// outside the project, so a contract the coding agent edits by hand is refused at load. The agent is never told the hash.
// The same format holds the agent's own saved checks, `<project>/game-tests.json` (`interact` `save`): no prompt or schema,
// any step play() takes, and `interact`'s shorthand for expected values turned into predicates.
import { existsSync, lstatSync, mkdirSync, readFileSync, realpathSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import { harnessDir, harnessHome, locked, type Checks, type GameEntry, type State } from "./state.ts";
import { digest } from "./fingerprint.ts";
import { dirname, isAbsolute, join } from "node:path";
import { createHash } from "node:crypto";
import type { Visual } from "./look.ts";

/** One check over observe(): `path` is dotted (`head.x`, `body.length`, `body.0.x`). */
export interface Predicate { path: string; op: Op; value?: unknown }
/** A saved check's objects that must show (`interact` `expectVisual`), by exact name: each in at least one pixel of the
    drawing buffer, and with `minCoverage` in at least that share of it (0 to 1, the share itself allowed). */
export type ExpectVisual = Record<string, { visible: true; minCoverage?: number }>;
/** What a saved visual check was played on, kept with it so a replay is on the same: the page's viewport
    ([width, height, pixel ratio]) and device, the drawing buffer, the camera's kind and the frame its count was taken at
    (look.ts's VisualView), and whether a software renderer drew it. The GPU's name is not kept: another machine's is no
    reason by itself to refuse a replay. */
export interface Replay { viewport: [number, number, number]; device?: "phone"; buffer: [number, number]; camera: "perspective" | "orthographic"; frame: number; software: boolean }
/** A Hoare-style triple: set `state`, run `actions` (`interact` steps), step `frames` (default 60), then every `expect` must hold. */
/** `page`: a saved check's page (`pageOf`), so it reruns only there; a check saved before it was recorded runs on any page. */
export interface Keypoint { id: string; title: string; state: Record<string, unknown>; actions: Record<string, unknown>[]; frames?: number; expect: Predicate[]; page?: string;
  /** the backend a WebGPURenderer page drew with when the check was saved (`drawnOn`), so a failure on the other one says so */ drawn?: Drawn;
  /** game-tests.json version 2 only, the two together: with them `expect` may be empty */ expectVisual?: ExpectVisual; replay?: Replay }
export type Drawn = "webgpu" | "webgl2";
/** Which backend a WebGPURenderer page draws with, from `info.renderer` (DESCRIBE in browser.ts); undefined for a WebGLRenderer page. */
export const drawnOn = (info: Record<string, any> | undefined): Drawn | undefined => { const r = String(info?.renderer ?? ""); return /on WebGPU$/.test(r) ? "webgpu" : /WebGL 2 backend/.test(r) ? "webgl2" : undefined; };
/** The whole game-contract.json. `schema` mirrors observe(): leaves are type strings, arrays hold one item shape.
    `v` is 2 only for a game-tests.json that holds, or has held, a saved visual check. */
export interface Contract { v: 1 | 2; prompt: string; issued: string; schema: Record<string, unknown>; keypoints: Keypoint[]; budget?: Record<string, unknown>; device?: "phone"; viewport?: [number, number, number] }

/** Resolved viewport dimensions and optional device preset for a contract. */
export interface ResolvedViewport { width: number; height: number; deviceScaleFactor: number; device?: "phone" }

/** Predicate operators; `exists` takes no value, the rest compare with `value` (`==`/`!=` compare deeply, `in` holds when any of its list is `==`). */
export const OPS = ["==", "!=", "<", "<=", ">", ">=", "in", "exists"] as const;
export type Op = (typeof OPS)[number];

const FILE = "game-contract.json";
export const MAX_FRAMES = 600; // bounded: ten seconds at 60 fps per keypoint
export const MAX_ACTION_FRAMES = MAX_FRAMES; // aggregate cap across a keypoint's actions (wait + per-action frames)
/** Safe keypoint ID for contracts (used directly in `kp-<id>.png` filenames; forbids path separators, spaces, and `..`). */
export const SAFE_KEYPOINT_ID = /^[a-z0-9][a-z0-9._-]{0,63}$/i;
/** The page size every game runs at, in CSS pixels; mouse and touch actions use it. */
export const VIEWPORT = { width: 1280, height: 800 };
/** `look` `viewports` presets: [width, height, device pixel ratio]. */
export const VIEWPORTS: Record<string, [number, number, number]> = { phone: [390, 844, 3], tablet: [820, 1180, 2], laptop: [1440, 900, 2], desktop: [1920, 1080, 1] };

/** Resolves a contract's viewport and optional device preset: explicit `viewport`, else `VIEWPORTS.phone` when `device === "phone"`, else default `VIEWPORT`. */
export function contractViewport(c: Pick<Contract, "device" | "viewport"> = {}): ResolvedViewport {
  if (c.viewport) {
    const [width, height, deviceScaleFactor] = c.viewport;
    return { width, height, deviceScaleFactor, ...(c.device ? { device: c.device } : {}) };
  }
  if (c.device === "phone") {
    const [width, height, deviceScaleFactor] = VIEWPORTS.phone!;
    return { width, height, deviceScaleFactor, device: "phone" };
  }
  return { width: VIEWPORT.width, height: VIEWPORT.height, deviceScaleFactor: 1 };
}
const ACTION_KINDS = ["key", "mouse", "touch", "wait", "action"];
// a saved check replays an `interact` call, so it takes every step play() does
const TEST_KINDS = [...ACTION_KINDS, "state", "until", "wheel", "scroll", "resize", "pad"];
const TESTS_FILE = "game-tests.json";
const HAND_EDITED = `${FILE} was changed by hand; run \`contract\` again with the user's prompt`;

const issuedFile = () => join(harnessHome(), "issued.json");
const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
const isCount = (x: unknown) => Number.isInteger(x) && (x as number) >= 0;
const isPositiveNumber = (x: unknown) => typeof x === "number" && Number.isFinite(x) && x > 0;
const isSafeKeypointId = (id: string, tests: boolean): boolean => {
  if (id.includes("..")) return false;
  if (!tests) return SAFE_KEYPOINT_ID.test(id);
  // saved checks (`game-tests.json`) may use readable phrases with spaces, while still forbidding path separators/traversal and control chars
  return id.length <= 128 && id.trim().length > 0 && !id.startsWith(".") && !/[\\/\x00-\x1f\x7f]/.test(id);
};

/** Whether a dotted path resolves in the schema: object keys, then on arrays an index or `length`. */
function inSchema(node: unknown, parts: string[]): boolean {
  if (!parts.length) return true;
  const [p, ...rest] = parts;
  if (Array.isArray(node)) return p === "length" ? !rest.length : /^\d+$/.test(p) && inSchema(node[0], rest);
  return isObj(node) && Object.hasOwn(node, p) && inSchema(node[p], rest);
}

/** Every problem with an `expectVisual` map, by its entry's place and never by its name: an object's name stays in the
    project, and a failed reply's first line goes to telemetry. A map from a call holds a name once; a file's text is
    read for one written twice before it is parsed (`repeatedVisualKey`). */
export function expectVisualErrors(e: unknown): string[] {
  if (!isObj(e) || !Object.keys(e).length || Object.keys(e).length > 32) return ["expectVisual must name 1 to 32 objects, as { badge: { visible: true } }"];
  return Object.entries(e).flatMap(([name, want], i): string[] => {
    const at = `expectVisual entry ${i + 1}`;
    if (!name || name.length > 256 || name !== name.trim() || /[\x00-\x1f\x7f]/.test(name)) return [`${at}: its name must be the object's own name, at most 256 characters with no space around it`];
    if (!isObj(want) || want.visible !== true || Object.keys(want).some(key => key !== "visible" && key !== "minCoverage")) return [`${at} must be { visible: true } or { visible: true, minCoverage }`];
    return want.minCoverage === undefined || typeof want.minCoverage === "number" && want.minCoverage > 0 && want.minCoverage <= 1 ? [] : [`${at}: minCoverage must be over 0 and at most 1, a share of the drawing buffer`];
  });
}
/** A saved file's text as JSON. One that does not parse is refused in fixed words, with the place as a number alone
    where the parser gives one: the parser's own message quotes the text around the fault (Node's does), an object's
    name with it, and a failed reply's first line is kept by telemetry. */
function parseJson(text: string): unknown {
  try { return JSON.parse(text); }
  catch (e) { const at = / in JSON at position (\d+)/.exec(String((e as Error)?.message))?.[1]; throw new Error(`a syntax error${at ? ` at position ${at}` : ""}`); }
}
/** Whether a JSON text that parses holds `expectVisual` twice in one object, or any key twice inside an `expectVisual`
    value: read from the text, since JSON.parse keeps only the last of a repeated key, so a weaker entry written after a
    stronger one ran in its place and the next save dropped the stronger for good. Strings are taken whole first, so a
    brace or a quoted word inside one is never structure, and keys are compared decoded ("badge" is badge). A key
    repeated anywhere else (a state's) is read as before. `interact` reads its own request's text the same way
    (server.ts checkArgs). */
export function repeatedVisualKey(text: string): boolean {
  const tokens = text.match(/"(?:[^"\\]|\\.)*"|[{}\[\]:,]/g) ?? [], open: { keys: Set<string> | null; visual: boolean }[] = [];
  let next = false; // the value that follows is an expectVisual key's
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i]!, top = open.at(-1);
    if (t === "{" || t === "[") { open.push({ keys: t === "{" ? new Set() : null, visual: next || !!top?.visual }); next = false; }
    else if (t === "}" || t === "]") { open.pop(); next = false; }
    else if (t === ",") next = false;
    else if (t !== ":" && tokens[i + 1] === ":" && top?.keys) {
      const key = JSON.parse(t) as string;
      if ((top.visual || key === "expectVisual") && top.keys.has(key)) return true;
      top.keys.add(key);
      next = key === "expectVisual";
    }
  }
  return false;
}
const REPEATED = "holds expectVisual, or a key inside one, twice in one object, where JSON keeps only the last: keep one of each";
const REPLAY_KEYS = ["viewport", "device", "buffer", "camera", "frame", "software"];
const isReplay = (r: unknown): r is Replay => isObj(r) && Object.keys(r).every(key => REPLAY_KEYS.includes(key))
  && Array.isArray(r.viewport) && r.viewport.length === 3 && r.viewport.every(isPositiveNumber) && (r.device === undefined || r.device === "phone")
  && Array.isArray(r.buffer) && r.buffer.length === 2 && r.buffer.every(n => isCount(n) && n > 0)
  && (r.camera === "perspective" || r.camera === "orthographic") && isCount(r.frame) && typeof r.software === "boolean";

/** Every problem with a contract, each naming its keypoint; empty when it is valid. `tests`: the agent's saved checks,
    which need no prompt or schema and take every `interact` step, and in version 2 `expectVisual` with its `replay`. */
export function validateContract(c: unknown, { tests = false } = {}): string[] {
  if (!isObj(c)) return ["the contract must be a JSON object"];
  const errs: string[] = [], kinds = tests ? TEST_KINDS : ACTION_KINDS, v2 = tests && c.v === 2;
  if (c.v !== 1 && !v2) errs.push(tests ? "v must be 1 or 2" : "v must be 1");
  if (!tests && (typeof c.prompt !== "string" || !c.prompt.trim())) errs.push("prompt must be the user's prompt");
  // optional here: contracts are written without it and saveContract stamps it
  if (c.issued !== undefined && typeof c.issued !== "string") errs.push("issued must be an ISO time");
  if (c.budget !== undefined && !isObj(c.budget)) errs.push("budget must be an object");
  if (c.device !== undefined && c.device !== "phone") errs.push('device must be "phone"');
  if (c.viewport !== undefined && (!Array.isArray(c.viewport) || c.viewport.length !== 3 || !c.viewport.every(isPositiveNumber))) errs.push("viewport must be [width, height, dpr] of positive numbers");
  const schema = c.schema;
  if (!tests && (!isObj(schema) || !Object.keys(schema).length)) errs.push("schema must describe the keys observe() returns");
  if (!Array.isArray(c.keypoints) || !c.keypoints.length) return [...errs, "keypoints must be a non-empty list"];
  const ids = new Set<string>();
  c.keypoints.forEach((k: unknown, i: number) => {
    const at = isObj(k) && typeof k.id === "string" && k.id ? `keypoint "${k.id}"` : `keypoint ${i + 1}`;
    if (!isObj(k)) return errs.push(`${at} must be an object`);
    if (typeof k.id !== "string" || !k.id) errs.push(`${at}: id must be a non-empty string`);
    else if (!isSafeKeypointId(k.id, tests)) errs.push(`${at}: id "${k.id}" is not a safe keypoint id (use letters, digits, ".", "_", "-", no "..", starting with a letter or digit)`);
    else if (ids.has(k.id)) errs.push(`${at}: id is used twice`);
    else ids.add(k.id);
    if (typeof k.title !== "string" || !k.title) errs.push(`${at}: title must be a non-empty string`);
    if (!isObj(k.state)) errs.push(`${at}: state must be an object for setState`);
    else if (!tests) for (const key of Object.keys(k.state)) if (!inSchema(schema, [key])) errs.push(`${at}: state key "${key}" is not in schema`);
    if (!Array.isArray(k.actions)) errs.push(`${at}: actions must be a list (may be empty)`);
    else {
      let actionFrames = 0;
      k.actions.forEach((a: unknown, j: number) => {
        // as play() picks a kind: a step with `action` is an action, its other fields act()'s args whatever their names
        const kind = !isObj(a) ? [] : "action" in a ? ["action"] : kinds.filter(n => n in a);
        if (kind.length !== 1) errs.push(`${at}: action ${j + 1} ${show(a)} needs exactly one of ${kinds.join(", ")}${kind.length ? `; it has ${kind.join(" and ")}` : ""}`);
        else if (kind[0] === "wait") {
          const w = (a as Record<string, unknown>).wait;
          if (!isCount(w)) errs.push(`${at}: action ${j + 1} wait must be a frame count`);
          else actionFrames += w as number;
        } else if (kind[0] === "until") {
          const act = a as Record<string, unknown>;
          if (!isObj(act.until)) errs.push(`${at}: action ${j + 1} until must be an object`);
          if (act.max !== undefined && !isCount(act.max)) errs.push(`${at}: action ${j + 1} max must be a frame count`);
        } else {
          const act = a as Record<string, unknown>;
          if (kind[0] === "state" && !isObj(act.state)) errs.push(`${at}: action ${j + 1} state must be an object`);
          if ("frames" in act && act.frames !== undefined) {
            if (!isCount(act.frames)) errs.push(`${at}: action ${j + 1} frames must be a frame count`);
            else actionFrames += act.frames as number;
          } else {
            actionFrames += 1;
          }
        }
      });
      if (actionFrames > MAX_ACTION_FRAMES) errs.push(`${at}: actions total ${actionFrames} frames (max ${MAX_ACTION_FRAMES})`);
    }
    if (k.frames !== undefined && (!isCount(k.frames) || (k.frames as number) > MAX_FRAMES)) errs.push(`${at}: frames must be 0..${MAX_FRAMES}`);
    // refused, never read as nothing: a version 1 reader that skipped the field passed a check of the picture on the state alone
    const visual = k.expectVisual !== undefined || k.replay !== undefined;
    if (visual && !v2) errs.push(`${at}: expectVisual is for game-tests.json with v 2${tests ? "; `interact` with `save` writes it" : ", never a contract"}`);
    else if (visual) {
      errs.push(...expectVisualErrors(k.expectVisual).map(e => `${at}: ${e}`));
      if (!isReplay(k.replay)) errs.push(`${at}: replay must be what \`interact\` wrote when it saved the check (viewport, device, buffer, camera, frame, software); save the check again`);
    }
    if (!Array.isArray(k.expect) || !k.expect.length && !(v2 && visual)) return errs.push(`${at}: expect needs at least one predicate`);
    for (const p of k.expect) {
      if (!isObj(p) || typeof p.path !== "string") { errs.push(`${at}: each predicate needs a path`); continue; }
      if (!tests && !inSchema(schema, p.path.split("."))) errs.push(`${at}: expect path "${p.path}" is not in schema`);
      if (!OPS.includes(p.op as Op)) errs.push(`${at}: "${p.path}" op must be one of ${OPS.join(" ")}`);
      else if (p.op !== "exists" && !("value" in p)) errs.push(`${at}: "${p.path}" ${p.op} needs a value`);
      else if (p.op === "in" && !Array.isArray(p.value)) errs.push(`${at}: "${p.path}" in needs a list of values`);
    }
  });
  return errs;
}

/** JSON with object keys sorted at every level, so the hash ignores formatting and key order. */
const canonical = (x: unknown): string =>
  Array.isArray(x) ? `[${x.map(canonical).join(",")}]`
  : isObj(x) ? `{${Object.keys(x).sort().map(k => `${JSON.stringify(k)}:${canonical(x[k])}`).join(",")}}`
  : JSON.stringify(x);
const hashOf = (c: unknown) => createHash("sha256").update(canonical(c)).digest("hex");

/** One project's issued contract in issued.json. `pending`: a save under way, recorded before the project's file is
    replaced, so a save cut short leaves that file loadable as the contract it was (`hash`; null when the project held
    no valid contract) or the one it was becoming, and as nothing else. The next save that finds either settles it (`settle`). */
interface Issued { project: string; hash: string | null; issued: string | null; pending?: { hash: string; issued: string } }
const isTime = (x: unknown): x is string => typeof x === "string" && !Number.isNaN(Date.parse(x));
/** A contract's hash as `hashOf` gives it, with the time it was issued. */
const isPair = (x: Record<string, unknown>) => typeof x.hash === "string" && /^[0-9a-f]{64}$/.test(x.hash) && isTime(x.issued);
// a pending entry holds its pair and nothing else: one naming a project of its own (written by hand) settled as that
// project's record, and the record of the project it stood for was gone
const isIssued = (r: unknown): r is Issued => isObj(r) && typeof r.project === "string" && !!r.project
  && (r.pending === undefined ? isPair(r) : isObj(r.pending) && isPair(r.pending) && Object.keys(r.pending).every(k => k === "hash" || k === "issued") && (isPair(r) || r.hash === null && r.issued === null));
/** The records of issued.json: none when there is no file yet. A file that is not a list of records, one a project, each
    with a real hash and time, is an error and is left as it is: read as empty, every contract loaded as one never issued
    (a hand edit passed) and the next save wrote over the other projects' records. */
function readIssued(): Issued[] {
  let text: string;
  try { text = readFileSync(issuedFile(), "utf8"); }
  catch (e) { if ((e as NodeJS.ErrnoException).code === "ENOENT") return []; throw e; }
  let r: unknown = null;
  try { r = JSON.parse(text); } catch {}
  if (!Array.isArray(r) || !r.every(isIssued) || new Set(r.map(x => x.project)).size !== r.length) throw new Error(`${issuedFile()} is not a list of issued contracts, so no contract can be issued or checked against it; it was left as it is: fix it or move it aside`);
  return r;
}
/** What a project's game-contract.json holds and its hash, or null when it is not a plain file of JSON in that very
    folder (gone, a link, a pipe, a folder since moved): a path out of issued.json is read only as the file a save wrote. */
function onDisk(project: string): { c: unknown; hash: string } | null {
  try {
    const path = join(project, FILE);
    if (realpathSync(project) !== project || !lstatSync(path).isFile()) return null;
    const c: unknown = JSON.parse(readFileSync(path, "utf8"));
    return { c, hash: hashOf(c) };
  } catch { return null; }
}
/** A record whose save was cut short, by what its project's file holds now: the new contract when the save got as far
    as replacing the file, the one before it when the file still holds that. Any other file (edited by hand, gone, not
    readable just now) settles nothing and the record stays pending: dropped, that file loaded as a contract never issued. */
function settle(r: Issued): Issued {
  if (!r.pending) return r;
  const now = onDisk(r.project)?.hash;
  return now === r.pending.hash ? { project: r.project, hash: r.pending.hash, issued: r.pending.issued } : now !== undefined && now === r.hash ? { project: r.project, hash: r.hash, issued: r.issued } : r;
}

/** Validates, stamps `issued`, writes `<cwd>/game-contract.json` and records its hash outside the project, both by
    rename under issued.json's lock (state.ts `locked`), which every project's save shares. */
export async function saveContract(cwd: string, contract: Omit<Contract, "issued"> & { issued?: string }): Promise<Contract> {
  // validate and hash exactly what loadContract will read back (JSON drops undefined keys)
  const c: Contract = JSON.parse(JSON.stringify({ ...contract, issued: new Date().toISOString() }));
  const errs = validateContract(c);
  if (errs.length) throw new Error(`game contract is not valid:\n${errs.join("\n")}`);
  const project = realpathSync(cwd), registry = issuedFile(), next = { hash: hashOf(c), issued: c.issued };
  mkdirSync(dirname(registry), { recursive: true });
  return locked(registry, (held) => {
    const records = readIssued().map(settle);
    let was: Pick<Issued, "hash" | "issued"> | undefined = records.find(r => r.project === project);
    // a valid contract here with no record (hand-written, CI's, another home's) is the one before this save: cut short,
    // the save leaves it loadable as it is. Its time is this save's when it carries none
    if (!was) { const had = onDisk(project); if (had && !validateContract(had.c).length) was = { hash: had.hash, issued: (t => isTime(t) ? t : c.issued)((had.c as Contract).issued) }; }
    const record = (r: Issued) => held.stage(registry, JSON.stringify([...records.filter(x => x.project !== project), r], null, 2) + "\n")();
    // the new bytes are staged (in paprika3d/, which no fingerprint reads) and the save recorded as pending before either file is replaced
    const replace = held.stage(join(project, FILE), JSON.stringify(c, null, 2) + "\n", join(harnessDir(project), `${FILE}.${held.token}.tmp`));
    record({ project, hash: was?.hash ?? null, issued: was?.issued ?? null, pending: next });
    replace();
    record({ project, ...next });
    return c;
  });
}

/** Reads `<cwd>/game-contract.json` (or `file`, such as the agent's own game-tests.json); refuses the contract when it
    differs from what was issued here, unless `ci` (no record on CI). Another file has no issued record to check.
    Reads only: a save cut short is settled by the next save, and until then the file loads as either contract of that save. */
export function loadContract(cwd: string, opts: { ci?: boolean; file?: string } = {}): Contract {
  return loadChecks(cwd, opts).contract;
}

/** `loadContract`, with the file's name and the digest of the bytes it read (one read), which bind a check's result
    to the checks it ran (state.ts `Checks`). */
export function loadChecks(cwd: string, opts: { ci?: boolean; file?: string } = {}): { contract: Contract; checks: Checks } {
  const project = realpathSync(cwd), file = opts.file ?? FILE;
  const path = join(project, file);
  if (!existsSync(path)) throw new Error(file === FILE ? `no ${FILE} in ${project}; run \`contract\` with the user's prompt` : `no ${file} in ${project}`);
  const bytes = readFileSync(path), text = bytes.toString("utf8");
  let c: unknown;
  try { c = parseJson(text); } catch (e) { throw new Error(`${file} is not JSON: ${(e as Error).message}`); }
  if (file !== FILE && repeatedVisualKey(text)) throw new Error(`${file} ${REPEATED}`);
  const rec = opts.ci || file !== FILE ? undefined : readIssued().find(r => r.project === project);
  if (rec) { const hash = hashOf(c); if (hash !== rec.hash && hash !== rec.pending?.hash) throw new Error(HAND_EDITED); }
  const errs = validateContract(c, { tests: file !== FILE });
  if (errs.length) throw new Error(`${file} is not valid:\n${errs.join("\n")}`);
  return { contract: c as Contract, checks: { file, digest: digest(bytes) } };
}

/** `loadChecks` for a run that the checks guard (`perf` with optimize): null when the file is not there, so nothing
    guards the run, and the load's error when it is there and cannot be read, so the run stops before it changes
    anything. Read as no checks, a file the reader refused left the optimizer to run unguarded (0.4.2 and 0.4.7 did). */
export function checksIfPresent(cwd: string, opts: { ci?: boolean; file?: string } = {}): ReturnType<typeof loadChecks> | null {
  return existsSync(join(realpathSync(cwd), opts.file ?? FILE)) ? loadChecks(cwd, opts) : null;
}

/** A saved visual check's verdict over measureVisual's answer for `Object.keys(want)` (look.ts): each object in at least
    one pixel, and in at least its `minCoverage` of the buffer's area by the unrounded share (the share itself passes).
    `unavailable`: there is no count (measureVisual's word), the play's last frame ran without drawing (`stale`: the
    count is of the scene, and the canvas still shows the frame before), or with `saved` the play ended on another
    buffer, camera or frame than the saved one (`replay`), so nothing is said of the objects and the check cannot pass. */
export function visualVerdict(want: ExpectVisual, seen: Visual, saved?: Replay): { ok: boolean; unavailable?: string; detail: string } {
  if ("unavailable" in seen) return { ok: false, unavailable: seen.unavailable, detail: `no evidence of the picture (${seen.unavailable})` };
  const v = seen.view, at = (b: readonly number[], camera: string, frame: number) => `a ${b.join(" × ")} px buffer, ${camera} camera, frame ${frame}`;
  if (v.skipped) return { ok: false, unavailable: "stale", detail: "no evidence of the picture (stale): the play's last frame was not drawn" };
  if (saved && (v.buffer[0] !== saved.buffer[0] || v.buffer[1] !== saved.buffer[1] || v.camera !== saved.camera || v.frame !== saved.frame))
    return { ok: false, unavailable: "replay", detail: `no evidence of the picture (replay): saved on ${at(saved.buffer, saved.camera, saved.frame)}, and this play ended on ${at(v.buffer, v.camera, v.frame)}` };
  const wrong = Object.entries(want).flatMap(([name, w], i) => {
    const px = seen.pixels[i] ?? 0;
    return px > 0 && (w.minCoverage === undefined || px / seen.area >= w.minCoverage) ? [] : [px > 0 ? `${name} shows in ${px} of ${seen.area} px, expected a share of at least ${w.minCoverage}` : `${name} shows in no pixel`];
  });
  return { ok: !wrong.length, detail: wrong.join("; ") };
}

/** Why the open page is not the one a visual check was saved on, or "": its viewport (as a reload leaves it), pixel
    ratio and device, and whether a GPU or a software renderer draws it. `software` null: the page's renderer is named
    as neither (an empty or masked string), which is no GPU: read as one, it matched every check saved on a GPU. */
export function replayRefusal(saved: Replay, now: { width: number; height: number; deviceScaleFactor?: number; isMobile?: boolean } | null, software: boolean | null): string {
  const at = (w: number, h: number, d: number, phone: boolean) => `${w} × ${h} at pixel ratio ${d}${phone ? " on a phone" : ""}`;
  const [w, h, d] = saved.viewport, phone = saved.device === "phone";
  if (!now || now.width !== w || now.height !== h || (now.deviceScaleFactor ?? 1) !== d || !!now.isMobile !== phone)
    return `saved at ${at(w, h, d, phone)} and the page is ${now ? at(now.width, now.height, now.deviceScaleFactor ?? 1, !!now.isMobile) : "of no known size"}: \`open\` it with that size, dpr and device, or save the check again`;
  if (software === null) return `saved on a ${saved.software ? "software renderer" : "GPU"} and the page's renderer is named as neither a GPU nor a software renderer, so nothing says it draws the same: open it where WebGL names its renderer`;
  return saved.software === software ? "" : `saved on a ${saved.software ? "software renderer" : "GPU"} and the page draws on a ${software ? "software renderer" : "GPU"}, whose pixels may differ: save the check again here`;
}

/** The page the first saved visual check of `c` replays on, for a caller that opens its own (the CLI with no server);
    undefined with none. `c` is the checks of the page to open (`onPage`): another page's first check opened a Chrome
    that refused this page's. check() refuses a visual check saved on another, so none runs on a default. */
export const replayOpen = (c: Pick<Contract, "keypoints">): ResolvedViewport | undefined => (r => r && contractViewport(r))(c.keypoints.find(k => k.replay)?.replay);

/** Builds, by full commit id, pinned as reading game-tests.json version 2. None yet: a build goes here only once
    test/feedback/visual-compatibility.test.ts and visual-replay.test.ts's browser cases have passed on it on a GPU.
    v0.4.2 (b0232017bd0e) and v0.4.7 (140cdb47bc85) read a version 1 file's visual fields as nothing, and optimize after
    refusing version 2. */
export const VISUAL_BUILDS: readonly string[] = [];
/** Refuse jobs that depend on saved visual checks before scheduling them on an unverified build. */
export function visualBuildRefusal(build: unknown, pinned: readonly string[] = VISUAL_BUILDS): string {
  const id = typeof build === "string" && /^[0-9a-f]{40}$/.test(build) ? build : null;
  return id && pinned.includes(id) ? "" : `saved visual checks are disabled for ${id ? `build ${id.slice(0, 12)}` : "a build with no full commit id"}: it is not pinned as reading game-tests.json version 2`;
}

/** Strictly loads and validates an external contract from an absolute path outside `cwd`. Never joins to `cwd` and never falls back to relaxed saved-test validation. */
export function loadExternalContract(absPath: string): Contract {
  if (typeof absPath !== "string" || !absPath.trim() || !isAbsolute(absPath)) {
    throw new Error(`external contract path must be an absolute path: ${JSON.stringify(absPath)}`);
  }
  if (!existsSync(absPath)) throw new Error(`external contract not found: ${absPath}`);
  let raw: string;
  try { raw = readFileSync(absPath, "utf8"); }
  catch (e) { throw new Error(`external contract ${absPath} could not be read: ${(e as Error).message}`); }
  let c: unknown;
  try { c = JSON.parse(raw); }
  catch (e) { throw new Error(`external contract ${absPath} is not valid JSON: ${(e as Error).message}`); }
  const errs = validateContract(c, { tests: false });
  if (errs.length) throw new Error(`external contract ${absPath} is not valid:\n${errs.join("\n")}`);
  return c as Contract;
}

/** `interact`'s shorthand for one expected value: a number, string or boolean is ==, [min, max] a range, any other list
    one of its values, [] an empty list, null exists. Two numbers are always a range. */
export type Expected = number | string | boolean | null | [min: number, max: number] | (number | string | boolean | null)[];

/** The predicates a shorthand object (`expect`, `until`) stands for; throws on a value the shorthand cannot hold. */
export function predicates(e: unknown, field = "expect"): Predicate[] {
  if (!isObj(e) || !Object.keys(e).length) throw new Error(`${field} must be an object of dotted paths into observe() and their values, as { score: 1, "player.x": [2.9, 3.1] }`);
  return Object.entries(e).flatMap(([path, v]): Predicate[] => {
    if (v === null) return [{ path, op: "exists" }];
    if (Array.isArray(v) && v.length === 2 && v.every(n => typeof n === "number")) return [{ path, op: ">=", value: v[0] }, { path, op: "<=", value: v[1] }];
    if (Array.isArray(v) && v.length) return [{ path, op: "in", value: v }];
    if (Array.isArray(v)) return [{ path, op: "==", value: [] }]; // a list with nothing in it has no "one of": the list itself is empty
    if (["number", "string", "boolean"].includes(typeof v)) return [{ path, op: "==", value: v }];
    throw new Error(`${field} "${path}": use a number, string or boolean (equal), [min, max] (a range; two numbers are always a range), a list of other values (one of them; [null] is null), [] (an empty list) or null (exists)`);
  });
}

/** The value at a dotted path (`head.x`, `body.length`, `body.0.x`), or undefined. */
export const pathValue = (o: unknown, path: string) => path.split(".").reduce<any>((v, k) => v?.[k], o);
// a value in a reply line, clipped: a list-valued key (a snake's body, a board) printed whole could fill the reply
export const show = (v: unknown) => { const s = v === undefined ? "nothing" : JSON.stringify(v) ?? String(v); return s.length > 200 ? `${s.slice(0, 200)}…` : s; };

/** Whether the predicate holds for the value at its path; numbers are equal within 1e-6, as setState's are. Missing (`undefined`) values never satisfy any operator, including `!=`. */
export function holds(p: Predicate, got: unknown): boolean {
  if (got === undefined) return false;
  if (p.op === "exists") return true;
  const v = p.value as any, g = got as any;
  const eq = (x: unknown) => typeof g === "number" && typeof x === "number" ? Math.abs(g - x) < 1e-6 : isDeepStrictEqual(got, x);
  return p.op === "in" ? Array.isArray(v) && v.some(eq)
    : p.op === "==" ? eq(v)
    : p.op === "!=" ? !eq(v)
    : p.op === "<" ? g < v : p.op === "<=" ? g <= v : p.op === ">" ? g > v : g >= v;
}

const SYM: Record<string, string> = { "!=": "not", "<": "<", "<=": "≤", ">": ">", ">=": "≥" };
/** Each path's verdict over `state`: the value seen, whether every predicate on it holds, and what was expected, as
    `2 to 3` for a range (`want`) and `== true` or `exists` as a condition (`cond`). */
export function verdicts(preds: Predicate[], state: unknown) {
  const by = new Map<string, Predicate[]>();
  for (const p of preds) by.set(p.path, [...by.get(p.path) ?? [], p]);
  return [...by].map(([path, ps]) => {
    const got = pathValue(state, path), lo = ps.find(p => p.op === ">="), hi = ps.find(p => p.op === "<=");
    const want = ps.length === 2 && lo && hi ? `${show(lo.value)} to ${show(hi.value)}`
      : ps.map(p => p.op === "exists" ? "to exist" : p.op === "==" ? show(p.value) : p.op === "in" ? `one of ${(p.value as unknown[]).map(show).join(", ")}` : `${SYM[p.op]} ${show(p.value)}`).join(" and ");
    const cond = want === "to exist" ? "exists" : ps.length === 1 && ps[0]!.op === "==" ? `== ${want}` : want;
    return { path, ok: ps.every(p => holds(p, got)), got, want, cond };
  });
}

/** Writes one `interact` call as a keypoint of `<cwd>/game-tests.json` (made when missing), replacing one of the same id,
    and returns how many checks the file holds. Its leading { state } steps become the keypoint's state (their frames a
    wait after it) and the rest its actions, so it replays the call from a fresh reload. */
/** The page a check is saved on: the open URL's path and query, so a fresh port or a dev server's restart is the same
    page and a check saved on `?webgl` is not one of the default page (public #334). */
export function pageOf(url: string): string {
  const u = new URL(url), path = u.pathname.replace(/\/index\.html$/, "/");
  return (["127.0.0.1", "localhost"].includes(u.hostname) ? path : u.origin + path) + u.search;
}

const pathOf = (page: string) => /^https?:/.test(page) ? new URL(page).pathname : page.replace(/\?.*$/, "");
const queryOf = (page: string) => { const i = page.indexOf("?"); return i < 0 ? "" : page.slice(i); };

/** The checks saved on `page`'s path or on no page in particular, and how many were saved on each other page: the same
    path is the same page wherever the project is served, so a check saved locally reruns on its deployment.
    A check saved with a query runs only where the same query is open; one saved with none (or before the query was
    kept) runs on the path whatever the query. */
export function onPage(c: Contract, page: string): { contract: Contract; elsewhere: Record<string, number> } {
  const elsewhere: Record<string, number> = {}, here = (k: Keypoint) => !k.page || pathOf(k.page) === pathOf(page) && (!queryOf(k.page) || queryOf(k.page) === queryOf(page));
  for (const k of c.keypoints) if (!here(k)) elsewhere[k.page!] = (elsewhere[k.page!] ?? 0) + 1;
  const keypoints = c.keypoints.filter(here);
  return { contract: { ...c, keypoints }, elsewhere };
}

/** One line for the checks `onPage` left out, or "". */
export function elsewhereLine(elsewhere: Record<string, number>, page: string): string {
  const at = Object.entries(elsewhere);
  if (!at.length) return "";
  const n = at.reduce((t, [, c]) => t + c, 0);
  return `${n === 1 ? "1 check was" : `${n} checks were`} saved on ${at.map(([p]) => p).join(", ")}, not the open page (${page}), so ${n === 1 ? "it was" : "they were"} not run; open ${at.length === 1 ? "that page" : "each page"} to rerun ${n === 1 ? "it" : "them"}.`;
}

/** A { state } step: one with `state` and no `action`, whose own `state` is an arg for act(). */
export const isSetup = (s: unknown): boolean => isObj(s) && "state" in s && !("action" in s);
/** How many leading { state } steps a list has: the setup before its actions (save, feel). */
export const leadCount = (steps: Record<string, unknown>[]) => (i => i < 0 ? steps.length : i)(steps.findIndex(s => !isSetup(s)));
/** The state a saved check's leading { state } steps set, merged: what its replay sets and confirms in observe(). */
export const leadState = (steps: Record<string, unknown>[]): Record<string, unknown> => Object.assign({}, ...steps.slice(0, leadCount(steps)).map(s => s.state));
/** A saved check's play with its setup set once: the leading { state } steps as one state (`leadState`) and their frames
    as one wait before the rest. saveTest writes it and `interact`'s save plays it (act's `realized`), so a replay runs
    what the save ran: played step by step after the merged state, a state that restarts an animation was set twice at
    the save and once at the replay. */
export function savedPlay(steps: Record<string, unknown>[]): { state: Record<string, unknown>; actions: Record<string, unknown>[] } {
  const n = leadCount(steps), lead = steps.slice(0, n);
  if (lead.some(s => !isObj(s.state))) throw new Error("state step needs an object for window.__game.setState, as { state: { player: { x: 2, z: 0 } } }");
  const wait = lead.reduce((t, s) => t + Number(s.frames ?? 1), 0);
  return { state: leadState(steps), actions: [...wait ? [{ wait }] : [], ...steps.slice(n)] };
}

/** Every game `open` recorded in a project's state.json, by name, the newest first; a state.json from before `games`
    has the main game's top-level fields only. The after-edit hook and `paprika3d check` choose the game to check from
    this one list: read from the top-level fields alone, a game opened under a name was never checked. */
export const recordedGames = (s: Pick<State, "url" | "command" | "server" | "games">): (GameEntry & { name: string })[] =>
  Object.entries({ ...s.url || s.command || s.server ? { main: { url: s.url, command: s.command, server: s.server } as GameEntry } : {}, ...s.games })
    .map(([name, g]) => ({ name, ...g })).sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""));

/** The recorded games a `paprika3d check` is of (`mine`: those its `--url` and `--command` name, every one when it names
    neither) and the page it opens when no server answers, both chosen once, before any server is asked: the newest of
    them as `open` recorded it, its url and command together. A url beside a command is the path and query on the
    command's server (browser.ts openGame), so a check named by the command alone opened the server's root: a check
    saved on ?level=2 was left out there and the run ended as a success of nothing, where a connected server ran it.
    `mine` is that one page's games alone (its url and command, and its page where both recorded one), so the servers
    asked and the page opened are one game: asked of every game recorded, a newer game's dead server passed the check
    to an older, unrelated game's, which ran none of its checks and exited 0. `--url` alone is a page of its own, never
    one recorded beside a command: taken for one, it started a command read from state.json that no --command named.
    `exact`: the url and command are one game's as `open` recorded it, a missing one included (the after-edit hook's
    choice, and what it names to the command line), so nothing is read from another game: a command named alone took
    the url of a newer game on the same command, another session's page. */
export function checkTarget(s: Pick<State, "url" | "command" | "server" | "games">, url?: string, command?: string, exact = false): { mine: (GameEntry & { name: string })[]; target: { url?: string; command?: string } } {
  const named = recordedGames(s).filter(g => exact ? (g.url ?? undefined) === url && (g.command ?? undefined) === command : (!url || url === g.url) && (command ? command === g.command : !url || !g.command)), from = named.find(g => g.url || g.command);
  const target = exact ? { url, command } : { url: url ?? from?.url ?? undefined, command: command ?? from?.command ?? undefined };
  return { mine: named.filter(g => (g.url ?? undefined) === target.url && (g.command ?? undefined) === target.command && (!g.page || !from?.page || g.page === from.page)), target };
}

/** The check saved as `id` in `<cwd>/game-tests.json`, or null: what a caller passes to saveTest as `seen`. */
export function savedCheck(cwd: string, id: string): Keypoint | null {
  try { return (JSON.parse(readFileSync(join(cwd, TESTS_FILE), "utf8")).keypoints as Keypoint[]).find(k => k?.id === id) ?? null; } catch { return null; }
}

/** The read, the merge and the replacement by rename all run under the project's lock (state.ts `locked`, kept in
    paprika3d/ with the temp file, where no fingerprint reads them), so two saves at once keep both checks. `seen`: the
    check of this id as the caller found it before its play (`savedCheck`); a save whose check another call has saved,
    changed or removed since is refused, never written over it. Left out, the save replaces whatever is there.
    `visual`: the objects that must show and what the play ran on; it makes the whole file version 2, which a reader of
    version 1 refuses whole, and no later save takes the file back to 1. Without it a version 1 file stays as it was. */
export async function saveTest(cwd: string, id: string, steps: Record<string, unknown>[], expect: Predicate[], page?: string, drawn?: Drawn, seen?: Keypoint | null, visual?: { expect: ExpectVisual; replay: Replay }): Promise<number> {
  const path = join(cwd, TESTS_FILE);
  return locked(join(harnessDir(cwd), TESTS_FILE), (held) => {
    let c: Record<string, any> = { v: 1, keypoints: [] };
    // a file that is not JSON is the agent's own: refused, never written over
    const text = existsSync(path) ? readFileSync(path, "utf8") : null;
    if (text !== null) {
      try { c = parseJson(text) as Record<string, any>; } catch (e) { throw new Error(`${TESTS_FILE} is not JSON (${(e as Error).message}); fix it before saving another check`); }
      if (repeatedVisualKey(text)) throw new Error(`${TESTS_FILE} ${REPEATED}; fix it before saving another check`);
    }
    // what the file holds is checked before any of it is replaced, the check of this id too: one that is no check is the agent's to fix
    const had: Keypoint[] = c?.keypoints === undefined ? [] : c.keypoints;
    if (!c || typeof c !== "object" || Array.isArray(c) || !Array.isArray(had)) throw new Error(`${TESTS_FILE} is not an object with a keypoints list; fix it before saving another check`);
    // its version too, with or without checks: an empty list of a version this build does not read was written over as 2
    const invalid = had.length ? validateContract(c, { tests: true }) : c.v !== 1 && c.v !== 2 ? ["v must be 1 or 2"] : [];
    if (invalid.length) throw new Error(`${TESTS_FILE} is not valid, so no check was saved over it; fix it before saving another check:\n${invalid.join("\n")}`);
    const k: Keypoint = { id, title: id, ...savedPlay(steps), frames: 0, expect, ...page && { page }, ...drawn && { drawn }, ...visual && { expectVisual: visual.expect, replay: visual.replay } };
    const now = had.find(x => x.id === id) ?? null;
    if (seen !== undefined && !isDeepStrictEqual(now, seen)) throw new Error(`check "${id}" in ${TESTS_FILE} was ${now ? seen ? "changed" : "saved" : "removed"} by another call while this one played, so this save did not write over it; play it again to replace it`);
    c.keypoints = [...had.filter(x => x.id !== id), k];
    if (visual) c.v = 2;
    const errs = validateContract(c, { tests: true });
    if (errs.length) throw new Error(`${TESTS_FILE} would not be valid, so the check was not saved:\n${errs.join("\n")}`);
    held.stage(path, JSON.stringify(c, null, 2) + "\n")();
    return c.keypoints.length;
  });
}

const EXAMPLE = {
  v: 1, prompt: "Snake on a 20x20 grid that moves one cell per frame, with two portals.",
  schema: { frame: "number: frames since load", score: "number: food eaten", alive: "boolean",
    head: { x: "number: column 0..19", y: "number: row 0..19, up is +y" }, body: [{ x: "number", y: "number" }],
    food: { x: "number", y: "number" }, portals: [{ x: "number", y: "number" }], dir: "string: up | down | left | right" },
  keypoints: [
    { id: "eat-grows", title: "eating food grows the snake by one", frames: 1, actions: [],
      state: { alive: true, score: 0, dir: "right", head: { x: 3, y: 3 }, body: [{ x: 2, y: 3 }, { x: 1, y: 3 }], food: { x: 4, y: 3 } },
      expect: [{ path: "score", op: "==", value: 1 }, { path: "body.length", op: "==", value: 3 }] },
    { id: "turn-up", title: "ArrowUp turns the snake up", frames: 2, actions: [{ key: "ArrowUp" }],
      state: { alive: true, dir: "right", head: { x: 3, y: 3 }, body: [{ x: 2, y: 3 }, { x: 1, y: 3 }], food: { x: 10, y: 10 } },
      expect: [{ path: "dir", op: "==", value: "up" }, { path: "head.y", op: "==", value: 6 }] },
  ],
};

/** What the contract-writing subagent is given: the format, the rules and an example, around the user's prompt. */
export function contractInstructions(prompt: string, opts: Pick<Contract, "device" | "viewport"> = {}): string {
  const vp = contractViewport(opts);
  const vpDesc = vp.device === "phone"
    ? `${vp.width}x${vp.height} CSS pixels (portrait phone, dpr ${vp.deviceScaleFactor})`
    : opts.viewport
      ? `${vp.width}x${vp.height} CSS pixels (dpr ${vp.deviceScaleFactor})`
      : `${vp.width}x${vp.height} CSS pixels`;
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
  expect: { path: string; op: ${OPS.map(o => `"${o}"`).join(" | ")}; value?: any }[];   // at least one; path is dotted (head.x, body.length, body.0.x)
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
