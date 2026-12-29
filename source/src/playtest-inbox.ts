import { readFileSync } from "node:fs";
import { digest } from "./fingerprint.ts";
import { apiBase, build, isVite, inboxPage, scrub, slugFor } from "./publish.ts";
import { day, hash, records, buildId } from "./cases.ts";
import { isEnterprise } from "./enterprise.ts";

type Pin = { kind: "pin"; slug: string; version: number; build: string; manifest: string; origin: string };
export type Report = {
  kind: "report";
  slug: string;
  id: string;
  at: number;
  version: number;
  note: string;
  device: string;
  signature: string;
  origin: string;
};
type Entry = Pin | Report | { kind: "water"; at: number };
export const inbox = (cwd: string) => records<Entry>(cwd, "inbox");
export const origin = () => hash(apiBase());
export async function artifact(cwd: string) {
  if (isVite(cwd)) return;
  const files = (await build(cwd)).files;
  return Object.fromEntries(
    [...files].map(([name, path]) => {
      const bytes = readFileSync(path);
      return [name, { hash: digest(bytes), size: bytes.byteLength }];
    }),
  );
}
export function manifestId(manifest: Record<string, unknown>) {
  return hash(Object.entries(manifest).sort(([a], [b]) => a.localeCompare(b)));
}
export async function pin(cwd: string, slug: string, version: number, manifest: Record<string, unknown>, initial: string) {
  const current = await artifact(cwd);
  if (!current || manifestId(current) !== manifestId(manifest) || initial !== buildId(cwd)) throw Error("unmatched artifact");
  if (isEnterprise()) throw Error("disabled");
  await inbox(cwd).put(hash([origin(), slug, version]), {
    kind: "pin",
    slug,
    version,
    build: initial,
    manifest: manifestId(manifest),
    origin: origin(),
  });
}
export async function sync(cwd: string, slug: string, page = inboxPage) {
  if (isEnterprise()) throw Error("disabled");
  const db = inbox(cwd),
    key = hash(["water", origin(), slug]),
    old = await db.get(key);
  const since = old?.kind === "water" ? old.at : 0;
  const params = new URLSearchParams();
  if (since) params.set("since", new Date(since - 1).toISOString());
  let last = since,
    count = 0;
  const seen = new Set<string>();
  for (let i = 0; i < 50; i++) {
    const { feedback, next } = await page(cwd, slug, params).catch(() => page(cwd, slug, params));
    if (!Array.isArray(feedback) || feedback.length > 100) throw Error("invalid feedback page");
    await db.change((rows) => {
      const known = new Set(rows.map((r) => r.id));
      for (const f of feedback) {
        const at = Date.parse(f.at);
        if (
          f.slug !== slug ||
          !/^[A-Za-z0-9]{16}$/.test(f.id) ||
          !Number.isSafeInteger(f.version) ||
          f.version < 1 ||
          !Number.isFinite(at) ||
          at > Date.now() + 60000
        )
          throw Error("invalid report");
        last = Math.max(last, at);
        const id = hash([origin(), slug, f.id]),
          expires = Math.min(at + 90 * day, Date.now() + 30 * day);
        if (known.has(id) || expires <= Date.now()) continue;
        const device = /phone|android|mobile/i.test(String(f.device?.ua)) ? "mobile" : "unknown";
        const note = scrub(String(f.note ?? "").slice(0, 2000)).replace(
          /\b(?:https?:\/\/|\S+@|(?:key|token|secret|password)[=:])\S+/gi,
          "[hidden]",
        );
        const signature = hash([
          f.version,
          device,
          Array.isArray(f.errors) ? f.errors.slice(0, 5).map((s: unknown) => String(s).slice(0, 256).replace(/\d+/g, "#")) : [],
          note.toLowerCase().replace(/\d+/g, "#"),
        ]);
        rows.push({ id, expires, value: { kind: "report", slug, id, at, version: f.version, note, device, signature, origin: origin() } });
        known.add(id);
        count++;
      }
    });
    if (next === undefined && feedback.length === 100) return { status: "possible gap", count };
    if (next == null) {
      await db.change((rows) => {
        const r = rows.find((x) => x.id === key);
        if (r && r.value.kind === "water") r.value.at = Math.max(r.value.at, last);
        if (!r) rows.push({ id: key, expires: Date.now() + 30 * day, value: { kind: "water", at: last } });
      });
      return { status: "synced", count };
    }
    if (typeof next !== "string" || next.length > 64 || seen.has(next)) throw Error("invalid cursor");
    seen.add(next);
    params.set("before", next);
  }
  return { status: "incomplete", count };
}
export async function feedbackCommand(cwd: string, action: string, value: (key: string) => string | undefined) {
  const { slug, kept } = slugFor(cwd);
  if (action === "delete") return { status: (await inbox(cwd).forget(value("--id") ?? "")) ? "deleted" : "missing" };
  if (action === "inspect") {
    const r = await inbox(cwd).get(value("--id") ?? "");
    return r?.kind === "report" ? { status: "private", untrustedNote: r.note } : { status: "missing" };
  }
  if (!kept) throw Error("no locally bound playtest");
  if (action === "bind")
    return (await import("./playtest-triage.ts")).bind(
      cwd,
      slug,
      value("--id") ?? "",
      value("--check") ?? "",
      value("--severity") === "blocker",
    );
  if (action === "triage") return (await import("./playtest-triage.ts")).triage(cwd, slug);
  if (action === "retest") return (await import("./playtest-triage.ts")).retest(cwd, value("--id") ?? "", value("--result"));
  if (action === "sync") return sync(cwd, slug);
  throw Error("unsupported feedback action");
}
