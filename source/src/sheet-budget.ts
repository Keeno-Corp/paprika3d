import { randomUUID } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, renameSync, rmdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import type { Env } from "./credentials.ts";

const USD_SCALE = 1_000_000;
type Entry = {
  id: string;
  operation: string;
  reservedMicrousd: number;
  actualMicrousd: number | null;
  state: "reserved" | "succeeded" | "failed";
};

export function assetCap(raw: string | undefined): number | undefined {
  if (raw === undefined) return;
  const cap = Number(raw);
  if (!raw.trim() || !Number.isFinite(cap) || cap < 0 || !Number.isSafeInteger(Math.floor(cap * USD_SCALE)))
    throw new Error("PAPRIKA3D_MAX_ASSET_USD must be a finite non-negative dollar amount");
  return cap;
}

const LOCK_WAIT_MS = 2_000;
const LOCK_SLEEP = new Int32Array(new SharedArrayBuffer(4));

function updateLedger(path: string, update: (entries: Entry[]) => void, waitMs = LOCK_WAIT_MS): void {
  mkdirSync(dirname(path), { recursive: true });
  const lock = path + ".lock";
  const deadline = Date.now() + waitMs;
  for (;;) {
    try {
      mkdirSync(lock);
      break;
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== "EEXIST") throw err;
      const remaining = deadline - Date.now();
      if (remaining <= 0) {
        throw new Error("sheet: asset spend ledger is locked; no new spend was authorized");
      }
      Atomics.wait(LOCK_SLEEP, 0, 0, Math.min(20, remaining));
    }
  }
  try {
    const entries: Entry[] = existsSync(path) ? JSON.parse(readFileSync(path, "utf8")) : [];
    if (!Array.isArray(entries) || entries.some(e => !e || !Number.isSafeInteger(e.reservedMicrousd) || e.reservedMicrousd < 0 ||
      (e.actualMicrousd !== null && (!Number.isSafeInteger(e.actualMicrousd) || e.actualMicrousd < 0))))
      throw new Error("sheet: invalid asset spend ledger");
    update(entries);
    const next = lock + "/next";
    writeFileSync(next, JSON.stringify(entries, null, 2) + "\n", { mode: 0o600 });
    renameSync(next, path);
  } finally {
    if (!existsSync(lock + "/next")) rmdirSync(lock);
  }
}

export function reserveAssetSpend(
  env: Env, path: string, operation: string, fixedPriceUsd: number | undefined,
): ((state: "succeeded" | "failed") => void) | undefined {
  const cap = assetCap(env.PAPRIKA3D_MAX_ASSET_USD);
  if (cap === undefined) return;
  const rates: unknown = env.PAPRIKA3D_ASSET_PRICE_USD === undefined ? {} : JSON.parse(env.PAPRIKA3D_ASSET_PRICE_USD);
  if (!rates || typeof rates !== "object" || Array.isArray(rates)) throw new Error("PAPRIKA3D_ASSET_PRICE_USD must be a JSON object");
  const rate = Object.hasOwn(rates, operation) ? (rates as Record<string, unknown>)[operation] : fixedPriceUsd;
  const reservedMicrousd = typeof rate === "number" ? Math.ceil(rate * USD_SCALE) : NaN;
  if (!Number.isSafeInteger(reservedMicrousd) || reservedMicrousd < 0 || typeof rate !== "number" || rate < 0)
    throw new Error(`sheet: asset price is unknown for ${operation}; blocked by the asset spend cap`);
  const id = randomUUID();
  updateLedger(path, entries => {
    const spent = entries.reduce((sum, e) => sum + Math.max(e.actualMicrousd ?? 0, e.reservedMicrousd), 0);
    if (spent + reservedMicrousd > Math.floor(cap * USD_SCALE))
      throw new Error(`sheet: asset spend cap of $${cap} would be exceeded`);
    entries.push({ id, operation, reservedMicrousd, actualMicrousd: null, state: "reserved" });
  });
  return state => updateLedger(path, entries => {
    const entry = entries.find(e => e.id === id);
    if (!entry) throw new Error("sheet: asset spend reservation is missing");
    entry.state = state;
  });
}
