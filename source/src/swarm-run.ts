// The record of one live swarm, so a viewer (Paprika Studio's Swarms screen) can find, follow and steer it wherever it
// was started: <paprika3d home>/swarms/<id>/run.json. The rest is in the run's output folder: `heartbeat`,
// `control.json` (what the person asks for while it runs) and `applied.json` (what the swarm did with it, from
// swarm/src/swarm_coordinator/run_control.py).
import { randomBytes } from "node:crypto";
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { basename, dirname, join, resolve } from "node:path";
import { harnessHome, locked } from "./state.ts";

export interface SwarmRunRecord {
  v: 1;
  id: string;
  /** The game's folder: it holds BRIEF.md. */
  projectDir: string;
  outDir: string;
  /** What the person asked for, cut short: the run's title. */
  request: string;
  agent: string;
  model: string | null;
  workers: number;
  limits: { minutes: number | null; maxWaves: number | null; targetScore: number | null; maxUsd: number | null };
  /** Whether the agent reports its cost. Without it no dollar cap can hold. */
  metered: boolean;
  startedAt: string;
  finishedAt: string | null;
  status: "running" | "succeeded" | "failed" | "stopped";
  message: string | null;
}

export const MAX_REQUEST_CHARS = 4000;
const BEAT_MS = 5000;
const LIVE_MS = 4 * BEAT_MS;

export const swarmsDir = () => join(harnessHome(), "swarms");
export const newRunId = (project: string) =>
  `${project.replace(/[^A-Za-z0-9_-]+/g, "-").slice(0, 60) || "swarm"}-${new Date().toISOString().replace(/\D/g, "").slice(0, 14)}-${randomBytes(2).toString("hex")}`;

/** `path` with every link in the part that exists resolved, so one folder has one name. */
export function realish(path: string): string {
  const full = resolve(path);
  if (existsSync(full)) return realpathSync(full);
  return dirname(full) === full ? full : join(realish(dirname(full)), basename(full));
}

function writeJson(path: string, data: unknown): void {
  const tmp = join(dirname(path), `.${basename(path)}.${process.pid}.tmp`);
  writeFileSync(tmp, JSON.stringify(data, null, 2) + "\n", { mode: 0o600 });
  renameSync(tmp, path);
}

function readJson(path: string): Record<string, unknown> | null {
  try {
    const data = JSON.parse(readFileSync(path, "utf8")) as unknown;
    return data && typeof data === "object" && !Array.isArray(data) ? data as Record<string, unknown> : null;
  } catch { return null; }
}

const beat = (outDir: string) => writeFileSync(join(outDir, "heartbeat"), new Date().toISOString() + "\n");

function isLive(record: Record<string, unknown> | null): boolean {
  if (record?.status !== "running" || typeof record.outDir !== "string") return false;
  try { return Date.now() - statSync(join(record.outDir, "heartbeat")).mtimeMs < LIVE_MS; } catch { return false; }
}

/** A reused output folder still holds the last swarm's waves, which a viewer would take for this one's. */
function clearLastRun(outDir: string): void {
  if (!existsSync(join(outDir, "applied.json"))) return;
  rmSync(join(outDir, "applied.json"));
  for (const [dir, ours] of [["checkpoints", /^wave-\d+-state\.json$/], ["live-workers", /\.json$/], ["screenshots", /^wave-\d+\.png$/]] as const) {
    if (!existsSync(join(outDir, dir))) continue;
    for (const name of readdirSync(join(outDir, dir))) if (ours.test(name)) rmSync(join(outDir, dir, name));
  }
}

/**
 * Takes the project for this run, or throws when a live swarm has it: two would share its branches and worktrees. Both
 * the check and the record are made under one lock, before anything in the project is touched.
 */
export async function startRun(record: SwarmRunRecord, request?: string): Promise<SwarmRun> {
  const home = swarmsDir(), dir = join(home, record.id);
  mkdirSync(home, { recursive: true });
  await locked(join(home, "start"), () => {
    for (const name of readdirSync(home)) {
      const other = readJson(join(home, name, "run.json"));
      if (other?.projectDir === record.projectDir && isLive(other)) {
        throw new Error(`paprika3d swarm: a swarm is already running in "${record.projectDir}" (${String(other.id)}, since ${String(other.startedAt)}). Stop it or wait for it to end.`);
      }
    }
    mkdirSync(dir, { recursive: true });
    mkdirSync(record.outDir, { recursive: true });
    clearLastRun(record.outDir);
    writeJson(join(record.outDir, "control.json"), {
      v: 1, stop: false, limits: {}, messages: request ? [{ id: "start", at: record.startedAt, text: request }] : [],
    });
    beat(record.outDir);
    writeJson(join(dir, "run.json"), record);
  });
  return new SwarmRun(dir, record);
}

export class SwarmRun {
  constructor(private readonly dir: string, private readonly record: SwarmRunRecord) {}

  /** Keeps the heartbeat, and calls `stop` once when the person asks for it. Returns what ends the watch. */
  watch(stop: () => void): () => void {
    let ticks = 0, asked = false;
    const timer = setInterval(() => {
      try { if (++ticks % (BEAT_MS / 1000) === 0) beat(this.record.outDir); } catch {}
      if (!asked && readJson(join(this.record.outDir, "control.json"))?.stop === true) { asked = true; stop(); }
    }, 1000);
    return () => clearInterval(timer);
  }

  finish(status: "succeeded" | "failed" | "stopped", message: string | null): void {
    writeJson(join(this.dir, "run.json"), { ...this.record, status, message, finishedAt: new Date().toISOString() });
  }

  /** The swarm refused to start: nothing ran, so there is nothing to show. */
  discard(): void {
    rmSync(join(this.dir, "run.json"), { force: true });
    if (this.record.outDir === this.dir) rmSync(this.dir, { recursive: true, force: true });
  }
}
