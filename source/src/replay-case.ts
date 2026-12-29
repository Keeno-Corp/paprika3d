import { existsSync, mkdtempSync, realpathSync, rmSync, statSync } from "node:fs";
import { join, resolve, sep } from "node:path";
import { tmpdir } from "node:os";
import { openGame } from "./browser.ts";
import { check } from "./check.ts";
import { contractViewport, loadChecks, pageOf, replayOpen, validateContract, type Contract, type Keypoint } from "./contract.ts";
import { failureKey, type Attempt } from "./cases.ts";

export function localFile(root: string, file: string) {
  root = realpathSync(root);
  const path = resolve(root, file);
  if (!path.startsWith(root + sep) || realpathSync(path) !== path || !statSync(path).isFile()) throw Error("expected project file");
  return path;
}
export function pageFile(cwd: string, page: string) {
  if (!/^\/(?!\/)/.test(page) || /[\\#\s]|%2[ef]|%5c/i.test(page) || pageOf("http://localhost" + page) !== page)
    throw Error("unsafe or noncanonical page");
  const [path] = page.split("?");
  const file = decodeURIComponent(path.slice(1)) + (path.endsWith("/") ? "index.html" : "");
  if (!/^[\w./ -]+\.html?$/.test(file)) throw Error("local HTML required");
  localFile(cwd, file);
  return file + page.slice(path.length);
}
export function trustedCheck(cwd: string, id: string, fixture?: string) {
  const found = [];
  for (const file of fixture ? [fixture] : ["game-tests.json", "game-contract.json"]) {
    if (!fixture && !existsSync(join(cwd, file))) continue;
    if (
      !/^[\w./-]+\.json$/.test(file) ||
      file.startsWith("/") ||
      file.split("/").some((part) => !part || part === "." || part === "..") ||
      statSync(localFile(cwd, file)).size > 2_000_000
    )
      throw Error("invalid fixture");
    const { contract, checks } = loadChecks(cwd, { file });
    for (const k of contract.keypoints) if (k.id === id) found.push({ k, checks, contract });
  }
  if (found.length !== 1) throw Error("expected exactly one matching trusted check");
  const { k, contract, checks } = found[0];
  return { k, page: k.page ?? "/", viewport: replayOpen({ keypoints: [k] }) ?? contractViewport(contract), checks: checks.digest };
}
export type Play = ReturnType<typeof trustedCheck> & { seed?: number; engine?: "firefox" | "chromium" };
export function validatePlay(cwd: string, p: Play) {
  const { k, page, viewport: v } = p;
  const contract: Contract = { v: k.replay ? 2 : 1, keypoints: [k], prompt: "", schema: {}, issued: "" };
  if (
    validateContract(contract, { tests: true }).length ||
    (k.page && k.page !== page) ||
    (!k.expect.length && !k.expectVisual) ||
    k.actions.length > 256 ||
    k.actions.some((a) => "state" in a || "clock" in a || "eval" in a) ||
    ![v.width, v.height, v.deviceScaleFactor].every((x) => x > 0 && x <= 4096) ||
    v.deviceScaleFactor > 4 ||
    !Number.isSafeInteger(p.seed ?? 1)
  )
    throw Error("unsupported play");
  return { contract, url: pageFile(cwd, page) };
}
export async function replay(cwd: string, p: Play, signal?: AbortSignal): Promise<Attempt> {
  const start = Date.now(),
    elapsed = () => Date.now() - start;
  const timeout = AbortSignal.timeout(15000),
    stop = signal ? AbortSignal.any([signal, timeout]) : timeout;
  const dir = mkdtempSync(join(tmpdir(), "replay-"));
  try {
    stop.throwIfAborted();
    const { contract, url } = validatePlay(cwd, p);
    const { device, ...viewport } = p.viewport;
    const game = await openGame({ cwd, url, engine: p.engine ?? "chromium", viewport, device, config: { seed: p.seed ?? 1 } });
    const halt = () => {
      void game.stop().catch(() => {});
    };
    try {
      stop.throwIfAborted();
      stop.addEventListener("abort", halt, { once: true });
      if (pageOf(game.homeUrl) !== p.page || pageOf(game.page.url()) !== p.page) throw Error("wrong page");
      const [r] = (await check(game, contract, { cwd, tests: true, runsDir: dir, signal: stop, restart: false })).outcomes;
      stop.throwIfAborted();
      if (!r || r.mismatch === "unobserved") throw Error("missing observation");
      return {
        v: 1,
        outcome: r.outcome,
        elapsed: elapsed(),
        failure: failureKey(p.k, r),
        indices: r.failedExpect,
        paths: r.failedExpect?.map((i) => p.k.expect[i].path),
      };
    } finally {
      stop.removeEventListener("abort", halt);
      await game.close();
    }
  } catch {
    return { v: 1, outcome: stop.aborted ? "timeout" : "invalid", elapsed: elapsed() };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
