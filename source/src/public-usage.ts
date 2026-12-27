// v1 bit positions are a wire contract. No user-provided names or values belong here.
export const tools = ["open", "look", "interact", "observe", "eval", "feel", "test", "perf",
  "model_audit", "model_run", "model_look", "unity_export", "reference", "asset_search", "sheet", "publish", "more_tools"] as const;
export const clients = ["claude", "codex", "cursor", "antigravity", "opencode", "other"] as const;
export function family(name: string) {
  const app = name.split("/", 1)[0]!.toLowerCase();
  if (app === "claude-code" || app === "claude code") return "claude";
  if (app === "codex-mcp-client" || app === "codex") return "codex";
  if (app === "antigravity-client" || app === "antigravity") return "antigravity";
  if (app === "cursor" || app === "cursor-vscode") return "cursor";
  return app === "opencode" ? app : "other";
}

export const basic = [
  "image", "textOnly", "three", "r3f", "webgpu", "imageRequest",
  "openError", "openRecovered", "openRepeated",
  "lookError", "lookRecovered", "lookRepeated",
  "refused", "noPage", "timeout", "browser", "cancelled", "otherError",
  "evalThrow", "openLoad", "noGame", "navigated", "slotFull",
  "pageMissing", "codeError", "fileMissing", "serverFailed", "noScene", "hostBusy",
] as const;
/** Why an `openLoad` failed, set beside it: 43 failed opens on the Studio had seven causes, and "open load" named none. */
export const openWhy = ["pageMissing", "codeError", "fileMissing", "serverFailed", "noScene", "hostBusy"] as const;
export type OpenWhy = typeof openWhy[number];
export type Basic = typeof basic[number];
export const details = [
  "listed", "lookAfterOpen", "saveRequested", "saved", "visual", "record", "playWithLook",
  "testPassed", "testFailed", "testIncomplete", "testEmpty", "optimize", "overBudget", "hitch",
  "assetPicked", "multiView", "compare", "openError", "openRecovered", "openRepeated",
  "lookError", "lookRecovered", "lookRepeated", "refused", "noPage", "timeout", "browser", "cancelled", "otherError", "testAfterSave",
] as const;
export type Detail = typeof details[number];
export function bit(names: readonly string[], name: string) {
  const i = names.indexOf(name);
  return i < 0 ? 0 : 1 << i;
}
export const toolBit = (name: string) => bit(tools, name);
export const basicBit = (name: Basic) => bit(basic, name);
export const detailBit = (name: Detail) => bit(details, name);
export const masks = { tried: tools, ok: tools, errors: tools, slow: tools, verySlow: tools, basic, details };
export type Flags = Record<keyof typeof masks, number>;
export const MAX_DAILY_CALLS = 10_000;
export const emptyCounts = () => Array<number>(tools.length).fill(0);
export const empty = (): Flags => ({ tried: 0, ok: 0, errors: 0, slow: 0, verySlow: 0, basic: 0, details: 0 });
export type Summary = Omit<Flags, "details"> & { details?: number; counts?: number[]; v: 1; day: string; token: string; first: boolean;
  client: typeof clients[number]; release: string };
export const version = /^\d{1,4}\.\d{1,4}\.\d{1,5}$/;
export const dateUTC = () => new Date().toISOString().slice(0, 10);
const fields = new Set(["v", "day", "token", "first", "client", "release", "counts", ...Object.keys(masks)]);

export function validSummary(raw: unknown, today: string): raw is Summary {
  if (!raw || typeof raw !== "object" || Array.isArray(raw) || Object.keys(raw).some(k => !fields.has(k))) return false;
  const r = raw as Summary;
  if (r.v !== 1 || r.day !== today || typeof r.token !== "string" || !/^[0-9a-f]{32}$/.test(r.token) ||
    typeof r.first !== "boolean" || !clients.includes(r.client) || typeof r.release !== "string" || !version.test(r.release)) return false;
  for (const [key, names] of Object.entries(masks)) {
    if (key === "details" && !Object.hasOwn(r, key)) continue;
    const n = r[key as keyof Flags];
    if (n === undefined || !Number.isInteger(n) || n < 0 || n >= 2 ** names.length) return false;
  }
  const d = r.details ?? 0;
  if (!r.tried && (r.first || d !== detailBit("listed"))) return false;
  if (Object.hasOwn(r, "counts")) {
    if (!Array.isArray(r.counts) || r.counts.length !== tools.length) return false;
    let any = false;
    for (let i = 0; i < tools.length; i++) {
      const c = r.counts[i];
      if (typeof c !== "number" || !Number.isInteger(c) || c < 0 || c > MAX_DAILY_CALLS) return false;
      if (c > 0) {
        if (!(r.tried & (1 << i))) return false;
        any = true;
      }
    }
    if (!any) return false;
  }
  if (((r.ok | r.errors) & ~r.tried) || (r.verySlow & ~r.slow) || (r.slow & ~(r.ok | r.errors))) return false;
  const hasBasic = (...flags: Basic[]) => flags.some(f => r.basic & basicBit(f));
  const picture = basicBit("imageRequest"), result = basicBit("image") | basicBit("textOnly");
  const page = basicBit("three") | basicBit("r3f") | basicBit("webgpu");
  if ((r.basic & result) && (!(r.ok & toolBit("look")) || !(r.basic & picture)) ||
      (r.basic & page) && !(r.ok & toolBit("open")) ||
      (r.basic & picture) && !(r.tried & toolBit("look"))) return false;
  if (hasBasic("refused", "noPage", "timeout", "browser", "cancelled", "otherError", "evalThrow", "openLoad", "noGame", "navigated", "slotFull") && !r.errors) return false;
  if (hasBasic("evalThrow") && !(r.errors & toolBit("eval"))) return false;
  if (hasBasic("openLoad") && !(r.errors & toolBit("open"))) return false;
  if (hasBasic(...openWhy) && !hasBasic("openLoad")) return false;
  for (const t of ["open", "look"] as const) {
    if (hasBasic(`${t}Error`) && !(r.errors & toolBit(t))) return false;
    if (hasBasic(`${t}Recovered`, `${t}Repeated`) && !hasBasic(`${t}Error`)) return false;
    if (hasBasic(`${t}Recovered`) && !(r.ok & toolBit(t))) return false;
  }
  if (!d) return true;
  const has = (...flags: Detail[]) => flags.some(f => d & detailBit(f));
  if (has("saveRequested", "saved", "visual", "record", "playWithLook") && !(r.tried & toolBit("interact"))) return false;
  if (has("saved") && !has("saveRequested")) return false;
  if (has("testAfterSave") && (!has("saved") || !(r.tried & toolBit("test")))) return false;
  if (has("testPassed", "testFailed", "testIncomplete", "testEmpty") && !(r.tried & toolBit("test"))) return false;
  if (has("overBudget", "hitch", "optimize") && !(r.tried & toolBit("perf"))) return false;
  if (has("assetPicked") && !(r.tried & toolBit("asset_search"))) return false;
  if (has("multiView", "compare", "lookAfterOpen") && !(r.tried & toolBit("look"))) return false;
  if (has("lookAfterOpen") && !(r.ok & toolBit("open"))) return false;
  if (has("refused", "noPage", "timeout", "browser", "cancelled", "otherError") && !r.errors) return false;
  for (const t of ["open", "look"] as const) {
    if (has(`${t}Error`) && !(r.errors & toolBit(t))) return false;
    if (has(`${t}Recovered`, `${t}Repeated`) && !has(`${t}Error`)) return false;
    if (has(`${t}Recovered`) && !(r.ok & toolBit(t))) return false;
  }
  return true;
}
