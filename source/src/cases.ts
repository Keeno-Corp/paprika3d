import { createHash, randomUUID } from "node:crypto";
import { closeSync, lstatSync, mkdirSync, openSync, readFileSync, readSync, realpathSync } from "node:fs";
import { join, resolve, sep } from "node:path";
import { harnessHome, locked } from "./state.ts";
import { sourceFiles } from "./fingerprint.ts";
import type { Keypoint, ResolvedViewport } from "./contract.ts";
import type { KeypointResult } from "./check.ts";

export const hash = (value: unknown) => createHash("sha256").update(JSON.stringify(value)).digest("hex");
export const newId = () => randomUUID().replaceAll("-", "");
export const day = 86_400_000;
export type Case = {
  v: 1;
  id: string;
  build: string;
  checks: string;
  revision?: string;
  page: string;
  seed?: number;
  engine: "chromium" | "firefox";
  viewport: ResolvedViewport;
  clock: "fixed";
  original: Keypoint;
  reduced: Keypoint;
  failure: string;
  runs: Attempt[];
  stop: string;
};
export type Attempt = {
  v: 1;
  outcome: KeypointResult["outcome"] | "timeout" | "invalid";
  failure?: string;
  indices?: number[];
  paths?: string[];
  elapsed: number;
  observations?: Record<string, unknown>[];
};
export type Comparison = { v: 1; id: string; base: string; candidate: string; verdict: string; before: Attempt[]; after: Attempt[] };
export function failureKey(k: Keypoint, r: KeypointResult) {
  if (r.outcome !== "outcome_mismatch" || r.mismatch === "unobserved" || r.visual === "unavailable") return;
  const failed = r.failedExpect?.map((i) => k.expect[i]) ?? [];
  if (!failed.length && r.visual !== "failed") return;
  return hash([r.outcome, r.mismatch, failed, r.visual === "failed" && k.expectVisual]);
}

// Include asset bytes, independent of checkout mtimes.
export function buildId(root: string) {
  const h = createHash("sha256"),
    buffer = Buffer.alloc(65536);
  root = realpathSync(root);
  const add = (name: string) => {
    if (name === ".git") return; // A linked worktree stores Git metadata in a file.
    const path = join(root, name);
    if (realpathSync(path) !== path) throw Error("linked case source");
    const fd = openSync(path, "r"),
      file = createHash("sha256");
    try {
      for (let n; (n = readSync(fd, buffer)) > 0; ) file.update(buffer.subarray(0, n));
    } finally {
      closeSync(fd);
    }
    h.update(name + "\0").update(file.digest());
  };
  sourceFiles(root, add);
  for (const file of ["game-runtime.json", "public/game-runtime.json"]) if (lstatSync(join(root,file),{throwIfNoEntry:false})?.isFile()) add(file);
  return h.digest("hex");
}

type Bucket = "cases" | "comparisons" | "inbox" | "bindings" | "design" | "defaults" | "queue" | "scenarios" | "leases" | "policy";
type Row<T> = { id: string; expires: number; value: T };
function fileFor(cwd: string, bucket: Bucket) {
  const root = realpathSync(cwd),
    home = resolve(harnessHome());
  if (!/^[a-z]+$/.test(bucket)) throw Error("invalid bucket");
  if (home === root || home.startsWith(root + sep)) throw Error("private home inside project");
  mkdirSync(home, { recursive: true, mode: 0o700 });
  const base = realpathSync(home);
  if (base === root || base.startsWith(root + sep) || lstatSync(home).isSymbolicLink()) throw Error("unsafe private home");
  const project = hash(bucket === "defaults" || bucket === "leases" ? "global" : root);
  const folder = join(base, "private-" + project);
  mkdirSync(folder, { recursive: true, mode: 0o700 });
  if (realpathSync(folder) !== folder || (process.platform !== "win32" && lstatSync(folder).mode & 63)) throw Error("unsafe private folder");
  return { project, path: join(folder, bucket + ".json") };
}
const cap = 8 * 1024 * 1024;
export function records<T>(cwd: string, bucket: Bucket) {
  const { project, path } = fileFor(cwd, bucket);
  const change = <R>(fn: (rows: Row<T>[]) => R) =>
    locked(path, (held) => {
      let rows: Row<T>[] = [];
      const info = lstatSync(path, { throwIfNoEntry: false });
      if (info) {
        if (!info.isFile() || info.nlink !== 1 || info.size > cap) throw Error("unsafe private data");
        const data = JSON.parse(readFileSync(path, "utf8"));
        if (data.v !== 1 || data.project !== project || data.bucket !== bucket || !Array.isArray(data.rows)) throw Error("wrong private data");
        rows = data.rows;
      }
      const now = Date.now(),
        live = rows.filter((x) => x.expires > now);
      const previous = JSON.stringify(rows);
      const result = fn(live);
      if (
        live.length > 4096 ||
        new Set(live.map((x) => x.id)).size !== live.length ||
        live.some(
          (x) =>
            !/^[a-zA-Z0-9_-]{1,96}$/.test(x.id) ||
            !Number.isSafeInteger(x.expires) ||
            x.value === undefined ||
            Buffer.byteLength(JSON.stringify(x)) > 512 * 1024,
        )
      )
        throw Error("invalid or oversized private record");
      if (previous !== JSON.stringify(live)) {
        const data = JSON.stringify({ v: 1, project, bucket, rows: live });
        if (Buffer.byteLength(data) > cap) throw Error("private store full");
        held.stage(path, data)();
      }
      return result;
    });
  return {
    change,
    list: () => change((rows) => rows.map((x) => x.value)),
    get: (id: string) => change((rows) => rows.find((x) => x.id === id)?.value),
    put: (id: string, value: T, expires = Date.now() + 30 * day) =>
      change((rows) => {
        const old = rows.find((x) => x.id === id);
        if (old) Object.assign(old, { value, expires });
        else rows.push({ id, value, expires });
      }),
    forget: (id: string) =>
      change((rows) => {
        const i = rows.findIndex((x) => x.id === id);
        if (i >= 0) rows.splice(i, 1);
        return i >= 0;
      }),
  };
}
