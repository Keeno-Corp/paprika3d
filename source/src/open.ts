// What `open` says about the page around the scene: the dev server's errors, a canvas with no size, and the text a
// crawler reads. A Next.js or Vite page black for a server-side reason (window is not defined in SSR) or an unsized
// parent showed no error in the page and nothing in a look.
import { isAbsolute, relative } from "node:path";
import { BUDGETS } from "./budgets.ts";
import { uniq, type Game } from "./browser.ts";

/** One-line factual pointer to `model_audit` when `open` fetched a `.glb`/`.gltf` larger than the binary MiB site budget.
 *  Inspects all raw successful loads before display truncation and skips failed or unknown-size responses. */
export function oversizedModelHint(
  loads: readonly { name: string; status: number; bytes?: number | null }[],
  opts: { hidden?: boolean; compact?: boolean } = {},
): string {
  if (opts.hidden) return "";
  const limitBytes = BUDGETS.site.assetMB * 2 ** 20;
  const big = loads
    .filter(l => l.status > 0 && l.status < 400 && /\.gl(b|tf)(\?|$)/i.test(l.name) && typeof l.bytes === "number" && Number.isFinite(l.bytes) && l.bytes > limitBytes)
    .sort((a, b) => b.bytes! - a.bytes!);
  if (!big.length) return "";
  const shown = big.slice(0, 5).map(l => `${l.name} (${(l.bytes! / 2 ** 20).toFixed(2)} MB)`).join(", ");
  const extra = big.length > 5 ? ` and ${big.length - 5} more` : "";
  return `\nOversized model over the ${BUDGETS.site.assetMB} MB site budget: ${shown}${extra}. Run \`model_audit\` to inspect and shrink it${opts.compact ? ' (load it with `more_tools` group "models" if unlisted)' : ""}.`;
}

/** The version a geo.js or fx.js names in its first line (`// @paprika3d/game-fx 0.4.3-dev.80, written by…`). */
export const bundleVersion = (text: string) => text.match(/^\/\/ @paprika3d\/game-\w+ (\d+\.\d+\.\d+(?:-[\w.]+)?),/)?.[1];

/** Whether bundle version `a` is newer than `b`. A dev build X.Y.Z-dev.N is cut after release X.Y.Z (publish.yml adds
    the run number to package.json's version), so it is newer than that release and older than the next. */
export function newerBundle(a: string | undefined, b: string | undefined): boolean {
  const key = (v: string) => { const [, x, y, z, n] = v.match(/^(\d+)\.(\d+)\.(\d+)(?:-\D*(\d+))?/) ?? []; return [x, y, z, n ?? -1].map(Number); };
  if (!a || !b) return false;
  const [ka, kb] = [key(a), key(b)];
  for (let i = 0; i < 4; i++) if (ka[i] !== kb[i]) return ka[i]! > kb[i]!;
  return false;
}

const FRAME = /^\s+at (?:.*\()?(.+?):(\d+):\d+\)?$/;

/** "Dev server: …" for each distinct line matching error or warn the dev command printed after its URL (at most 5), with
    the file and line of the stack frame under it. */
export function serverText(log: string[], cwd: string): string[] {
  const found = log.flatMap((l, i) => {
    if (FRAME.test(l) || !/error|warn/i.test(l)) return [];
    const at = log[i + 1]?.match(FRAME);
    let file = at?.[1]!.replace(/^(webpack-internal:\/\/\/(\([^)]*\)\/)?|file:\/\/)/, "").replace(/^\.\//, "");
    if (file && isAbsolute(file) && !relative(cwd, file).startsWith("..")) file = relative(cwd, file);
    return [`Dev server: ${l.trim().replace(/^[^\x00-\x7f]+\s*/, "").slice(0, 300)}${at ? ` (${file}:${at[2]})` : ""}`];
  });
  return uniq(found, 5);
}

// The canvas's empty side and the outermost empty element above it, and the page's headings and words.
const PAGE = `(() => {
  const c = __harness.canvas(), name = (e) => e.tagName.toLowerCase() + (e.id ? "#" + e.id : e.classList[0] ? "." + e.classList[0] : "");
  let empty = null;
  if (c?.isConnected) {
    const b = c.getBoundingClientRect(), k = !b.height ? "height" : !b.width ? "width" : null;
    if (k) { let p = null; for (let e = c.parentElement; e && !e.getBoundingClientRect()[k]; e = e.parentElement) p = e; empty = [k, p && name(p)]; }
  }
  const q = (s) => document.querySelectorAll(s).length;
  return { empty, h1: q("h1"), h2: q("h2"), words: (document.body?.innerText ?? "").split(/\\s+/).filter(Boolean).length };
})()`;

/** The Dev server lines, a "Canvas: 0 px tall on the page" line when the canvas has no height or width, and the page text line. */
export async function openText(game: Game, cwd: string): Promise<string[]> {
  const p = await game.queue(() => game.page.evaluate(PAGE)).catch(() => null) as
    { empty: [string, string | null] | null; h1: number; h2: number; words: number } | null;
  const lines = serverText(game.serverLog, cwd);
  if (p?.empty) {
    const [k, parent] = p.empty;
    lines.push(`Canvas: 0 px ${k === "height" ? "tall" : "wide"} on the page (${parent ? `${parent} has no ${k}` : `its own CSS ${k} is 0`}), so the scene does not show.`);
  }
  if (p) lines.push(`Page text outside the canvas: ${p.words ? `${p.h1} h1, ${p.h2} h2, ${p.words} words` : "none"}`);
  return lines;
}
