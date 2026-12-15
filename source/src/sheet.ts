// `sheet`: the picture sheets of paprika-make's brief (skills/paprika-make/sheets.md). `check` names the image and 3D providers this machine has a key for and where each was found, never
// a value: the plugin option (PAPRIKA3D_IMAGE_PROVIDER / _KEY, from userConfig) first, then every provider's
// usual variables. Without a provider, it composes a free sheet in the shared Chrome's canvas (LOOK.png: the tagged
// reference crops, labelled, the sampled palette, a line of notes; or a numbered sheet of web candidates). With a provider,
// one adapter makes a look board or a turnaround picture, or starts a 3D model job, from the PROVIDERS table: an entry
// says its auth, its body (JSON from a template, or multipart), how refs are encoded, where the result is and how to poll.
// Tripo needs an upload first (`pre`, still a table entry), so adding a provider is one entry. A failure is one line and
// never a wait past the timeout; no key reaches a reply, a log or the .json written beside each picture.
import { existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { briefText } from "./brief.ts";
import { dirname, extname, join, relative, resolve, sep } from "node:path";
import type { Browser } from "puppeteer-core";
import { reference, utilPage } from "./reference.ts";
import { MODELS } from "./library.ts";
import { assertOutboundAllowed, EnterprisePolicyError, guardedFetch, isEnterprise } from "./enterprise.ts";
import { absent, envKey, missingKey, type Env } from "./credentials.ts";
import { enterpriseSheetProviders } from "./cloud-sheets.ts";
import { reserveAssetSpend } from "./sheet-budget.ts";

export type Kind = "board" | "turnaround" | "concept" | "texture" | "model";
type Auth = { header: string; prefix?: string };
/** How a reference picture goes in: a data: URL string, Gemini's inlineData part, or a multipart file. */
type Enc = "dataurl" | "inline" | "file";
type Step = { url: string; body: "json" | "multipart"; template: Record<string, unknown>; refs?: Enc };
export interface Endpoint extends Step {
  model: string;
  /** a call made first, whose reply's `id` path fills "$pre" in the template (an uploaded file) */
  pre?: Step & { id: string };
  upload?: { url: string; id: string; maxBytes: number };
  optionalRefs?: boolean;
  textOnly?: boolean;
  fixedModel?: boolean;
  seedMax?: number;
  /** where the picture or model is: a URL to download, or base64; `a|b` tries a, then b */
  result: { path: string | ((reply: unknown) => unknown); as: "url" | "base64" };
  /** {path} in url and fetch is read from the poll reply, else the first reply */
  poll?: { url: string; status: string; done: string[]; failed?: string[]; fetch?: string };
  price?: number; about?: boolean; time: string; note?: string;
  /** more files in the final reply, each saved beside the result as <name>-<key>.glb (a rig's walk and run clips) */
  clips?: Record<string, string>;
}
export interface Provider { name: string; title: string; env: string[]; auth: Auth; board?: Endpoint; textImage?: Endpoint; turnaround?: Endpoint; model?: Endpoint;
  /** a skeleton bound to a generated humanoid model, from the model's URL (or its bytes as a data: URL) */
  rig?: Endpoint; why?: string; why3d?: string; sign?: (url: URL, body: string, timeout: number) => Promise<Record<string, string>> }

const bearer: Auth = { header: "Authorization", prefix: "Bearer " };
const scenario = {
  url: "https://api.cloud.scenario.com/v1/generate/custom/{model}",
  body: "json" as const,
  upload: { url: "https://api.cloud.scenario.com/v1/assets", id: "asset.id", maxBytes: 4_000_000 },
  poll: { url: "https://api.cloud.scenario.com/v1/jobs/{job.jobId}", status: "job.status",
    done: ["success"], failed: ["failure", "canceled"], fetch: "https://api.cloud.scenario.com/v1/assets/{job.metadata.assetIds.0}" },
  result: { path: "asset.url", as: "url" as const },
  note: "Scenario credits; check your plan",
};
const falPoll = { url: "{status_url}", status: "status", done: ["COMPLETED"], failed: ["FAILED", "ERROR", "CANCELED", "CANCELLED"], fetch: "{response_url}" };
const openaiImage = { model: "gpt-image-2", result: { path: "data.0.b64_json", as: "base64" as const },
  note: "OpenAI API pricing varies by size and quality", time: "up to 90 s" };
export const PROVIDERS: Provider[] = [
  { name: "fal", title: "fal", env: ["FAL_KEY", "FAL_API_KEY"], auth: { header: "Authorization", prefix: "Key " }, why: "nano-banana edit keeps a reference's character and palette, no waiting",
    board: { url: "https://fal.run/{model}", body: "json", model: "fal-ai/nano-banana/edit", refs: "dataurl", template: { prompt: "$prompt", image_urls: "$refs", seed: "$seed" }, result: { path: "images.0.url", as: "url" }, price: 0.04, time: "seconds" },
    textImage: { url: "https://queue.fal.run/{model}", body: "json", model: "fal-ai/nano-banana", template: { prompt: "$prompt", seed: "$seed" },
      poll: falPoll, result: { path: "images.0.url", as: "url" }, price: 0.039, time: "seconds" },
    model: { url: "https://queue.fal.run/{model}", body: "json", model: "fal-ai/trellis", refs: "dataurl", template: { image_url: "$ref", seed: "$seed" },
      poll: falPoll, result: { path: "model_mesh.url", as: "url" }, price: 0.02, time: "1 to 4 min" } },
  { name: "gemini", title: "Gemini", env: ["GEMINI_API_KEY", "GOOGLE_API_KEY"], auth: { header: "x-goog-api-key" }, why: "keeps a reference's subject, no waiting",
    board: { url: "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", body: "json", model: "gemini-nano-banana-3", refs: "inline", optionalRefs: true,
      template: { contents: [{ parts: [{ text: "$prompt" }, "...$refs"] }], generationConfig: { responseModalities: ["IMAGE"] } },
      result: { path: geminiImage, as: "base64" }, note: "Gemini API pricing varies by image size and model", time: "up to 90 s" } },
  { name: "openai", title: "OpenAI", env: ["OPENAI_API_KEY"], auth: bearer, why: "gpt-image edits keep a reference's subject",
    board: { ...openaiImage, url: "https://api.openai.com/v1/images/edits", body: "multipart", refs: "file",
      template: { model: "$model", prompt: "$prompt", "image[]": "$refs", size: "1536x1024" } },
    textImage: { ...openaiImage, url: "https://api.openai.com/v1/images/generations", body: "json",
      template: { model: "$model", prompt: "$prompt", size: "1536x1024" } } },
  // 3D only
  { name: "meshy", title: "Meshy", env: ["MESHY_API_KEY"], auth: bearer, why3d: "good topology and textures for a hero",
    model: { url: "https://api.meshy.ai/openapi/v1/image-to-3d", body: "json", model: "meshy-image-to-3d", refs: "dataurl", template: { image_url: "$ref" },
      poll: { url: "https://api.meshy.ai/openapi/v1/image-to-3d/{result}", status: "status", done: ["SUCCEEDED"], failed: ["FAILED", "CANCELED"] }, result: { path: "model_urls.glb", as: "url" }, price: 0.4, about: true, time: "2 to 5 min" },
    // docs.meshy.ai/en/api/rigging-and-animation (2026-11-12): textured humanoids under 380,000 triangles facing +Z; the
    // reply has the rigged GLB and walking and running clips on the same skeleton; the docs' example task used 5 credits
    rig: { url: "https://api.meshy.ai/openapi/v1/rigging", body: "json", model: "meshy-rigging", template: { model_url: "$url", height_meters: "$height" },
      poll: { url: "https://api.meshy.ai/openapi/v1/rigging/{result}", status: "status", done: ["SUCCEEDED"], failed: ["FAILED", "CANCELED"] }, result: { path: "result.rigged_character_glb_url", as: "url" },
      clips: { walk: "result.basic_animations.walking_glb_url", run: "result.basic_animations.running_glb_url" }, price: 0.1, about: true, time: "1 to 2 min", note: "about 5 Meshy credits" } },
  { name: "tripo", title: "Tripo", env: ["TRIPO_API_KEY"], auth: bearer, why3d: "good topology for a hero",
    model: { url: "https://api.tripo3d.ai/v2/openapi/task", body: "json", model: "tripo-image-to-model", template: { type: "image_to_model", file: { type: "$ext", file_token: "$pre" } },
      pre: { url: "https://api.tripo3d.ai/v2/openapi/upload", body: "multipart", refs: "file", template: { file: "$ref" }, id: "data.image_token" },
      poll: { url: "https://api.tripo3d.ai/v2/openapi/task/{data.task_id}", status: "data.status", done: ["success"], failed: ["failed", "cancelled", "banned", "expired"] },
      result: { path: "data.output.pbr_model|data.output.model", as: "url" }, price: 0.3, about: true, time: "1 to 3 min" } },
  { name: "scenario", title: "Scenario", env: ["SCENARIO_API_KEY"], auth: { header: "Authorization", prefix: "Basic " }, why: "generates or edits from a reusable style reference",
    board: { ...scenario, model: "model_google-gemini-3-1-flash-lite-image", optionalRefs: true, template: { prompt: "$prompt", referenceImages: "$refs" }, time: "up to 90 s" },
    model: { ...scenario, model: "model_meshy-7-5-img23d", template: { image: ["$ref"], texturePrompt: "$prompt" }, time: "several minutes" } },
];
/** The hosts `p`'s key may go to: those its table entries name. A URL taken from a reply (fal's status_url and
    response_url) is signed only when it is https on one of them, so a reply can never send the key elsewhere. */
export function keyHosts(p: Provider): Set<string> {
  const hosts = new Set<string>();
  for (const e of [p.board, p.textImage, p.turnaround, p.model, p.rig])
    for (const u of [e?.url, e?.pre?.url, e?.upload?.url, e?.poll?.url, e?.poll?.fetch]) {
      const m = u && /^https:\/\/([^/{}:?#]+)\//i.exec(u);
      if (m) hosts.add(m[1]!.toLowerCase());
    }
  return hosts;
}

/** The fixed recommendation orders: for pictures, the models that take reference images and keep the subject, then price,
    then sync over polling; for a game model, the fast cheap one for props first, then the ones a hero wants. */
export const IMAGE_ORDER = ["fal", "gemini", "openai", "scenario"];
export const MODEL_ORDER = ["fal", "tripo", "meshy", "scenario"];
const byName = (n: string) => PROVIDERS.find(p => p.name === n);
/** What a provider is called for: a sheet's kind, or "rig" (a model job's `rig: true`). */
export type GenKind = Kind | "rig";
const endpoint = (p: Provider, k: GenKind, hasRefs = true) => k === "rig" ? p.rig : k === "model" ? p.model
  : !hasRefs && p.textImage ? p.textImage : k === "turnaround" ? p.turnaround ?? p.board : p.board;
const scenarioKey = (pair: string) => pair.match(/^([^:\s]+):([^:\s]+)$/)?.[0];

// ---- keys ---------------------------------------------------------------------------------------------------------

/** A value that is not there: unset, blank, the plugin option's placeholder left unexpanded (`${user_config.image_key}`), or
    `none`, image_provider's default (Claude Code needs a field with options to default to one of them). */
export { absent } from "./credentials.ts";
const imageOption = (env: Env, field: string) => envKey(env, `PAPRIKA3D_IMAGE_${field}`, `CLAUDE_PLUGIN_OPTION_IMAGE_${field}`)?.value;
const localSheetsOnly = (env: Env) => isEnterprise(env) && env.PAPRIKA3D_ENTERPRISE_ALLOW_SHEET === "local";
const LOCAL_SHEETS = "Picture sheets: local only. Paid generation is disabled by enterprise policy; free picture sheets are composed locally from approved references.";
export type Found = { provider: Provider; key: string; where: string; project?: string };
/** Every provider with a key, the plugin option's first. */
export function found(env: Env = process.env): Found[] {
  if (localSheetsOnly(env)) return [];
  const out: Found[] = [], optName = imageOption(env, "PROVIDER")?.toLowerCase(), optKey = imageOption(env, "KEY"), chosen = optName && byName(optName);
  const project = absent(env.SCENARIO_PROJECT_ID) ? undefined : env.SCENARIO_PROJECT_ID.trim();
  if (chosen && optKey && (chosen.name !== "scenario" || scenarioKey(optKey)))
    out.push({ provider: chosen, key: optKey, where: "plugin option", ...chosen.name === "scenario" && { project } });
  for (const p of PROVIDERS) {
    if (out.some(f => f.provider === p)) continue;
    const credential = envKey(env, ...p.env);
    if (!credential) continue;
    const { name, value: key } = credential;
    if (p.name === "scenario") {
      const pair = scenarioKey(key) ?? (!absent(env.SCENARIO_API_SECRET) && scenarioKey(`${key}:${env.SCENARIO_API_SECRET.trim()}`));
      if (pair) out.push({ provider: p, key: pair, where: scenarioKey(key) ? name : `${name} + SCENARIO_API_SECRET`, project });
    } else out.push({ provider: p, key, where: name });
  }
  if (process.env.PAPRIKA3D_CLOUD_CONNECTORS !== "0" && isEnterprise(env) && env.PAPRIKA3D_ENTERPRISE_ALLOW_SHEET === "1")
    out.push(...enterpriseSheetProviders(env, PROVIDERS));
  return out;
}
/** The provider to use for `kind`: the plugin option's when it has that kind, else the first found in the fixed order. */
export function recommend(all: Found[], kind: Kind, env: Env = process.env): Found | undefined {
  const opt = all.find(f => f.where === "plugin option" && endpoint(f.provider, kind));
  if (opt) return opt;
  const enterprise = all.find(f => !PROVIDERS.includes(f.provider) && endpoint(f.provider, kind));
  if (enterprise) return enterprise;
  return (kind === "model" ? MODEL_ORDER : IMAGE_ORDER).map(n => all.find(f => f.provider.name === n && endpoint(f.provider, kind))).find(Boolean);
}
const usd = (n: number) => { const t = +n.toFixed(3); return `$${t.toFixed(Math.round(t * 1000) % 10 ? 3 : 2)}`; };
const price = (e: Endpoint) => e.note ?? `${e.about ? "about " : ""}${usd(e.price!)}`;

export type Job = { name: string; kind: Exclude<Kind, "board">; provider: string; cwd: string; started: number; state: "running" | "done" | "failed"; file?: string; error?: string;
  /** a model job with `rig`: "rigging" once the model has landed, then the rigged GLB and its clips */
  step?: "rigging"; rigged?: string[] };
/** `check`'s reply: providers by name and where each key was found, the recommendation with its price, the sources line. */
/** The plugin option's key set with no provider it can be used with, as one line (the provider field degrades to free text
    before Claude Code 2.1.271, so a typo is easy), or "". Never the key, and the provider value only as empty or not. */
export function optionProblem(env: Env = process.env): string {
  const opt = (k: string) => imageOption(env, k);
  if (!opt("KEY")) return "";
  const name = opt("PROVIDER")?.toLowerCase(), p = name ? byName(name) : undefined;
  if (!name) return "The plugin's image_key is set but image_provider is empty: set it to the key's provider (/plugin configure paprika3d), or the key is not used.";
  if (!p) return `The plugin's image_key is set but image_provider is not a provider name: use one of ${IMAGE_ORDER.join(", ")} (/plugin configure paprika3d), or the key is not used.`;
  if (p.name === "scenario" && !scenarioKey(opt("KEY")!)) return "Scenario's plugin image_key needs API_KEY:API_SECRET.";
  return "";
}

/** The person's remembered answers, across projects: prefs.json in the folder publish keeps its login in
    (PAPRIKA3D_CONFIG_DIR, else $XDG_CONFIG_HOME/paprika3d, else ~/.config/paprika3d). Only a yes to picture sheets is kept. */
export const prefsFile = (env: Env = process.env) => join(env.PAPRIKA3D_CONFIG_DIR || join(env.XDG_CONFIG_HOME || join(homedir(), ".config"), "paprika3d"), "prefs.json");
export function prefs(env: Env = process.env): { picture_sheets?: "yes" } {
  try { const p = JSON.parse(readFileSync(prefsFile(env), "utf8")); return p && typeof p === "object" ? p : {}; } catch { return {}; }
}
function remember(env: Env, answer: "yes" | "ask"): string {
  const file = prefsFile(env), p: Record<string, unknown> = prefs(env);
  if (answer === "yes") p.picture_sheets = "yes"; else delete p.picture_sheets;
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, JSON.stringify(p, null, 2) + "\n");
  return answer === "yes" ? `Remembered in ${file}: this person wants picture sheets, so later projects skip the question (remember: "ask" forgets it).`
    : `Forgot the picture-sheet answer in ${file}: the next brief asks again.`;
}
export function checkText(env: Env = process.env, jobs: Job[] = []): string {
  const sources = `Sources on this machine: the library (${MODELS} free models, textures and skies, searched by your pictures), web search for free assets (with the session's web tools)`;
  const code = ", and building in code (model_run with Manifold, checked with model_look).";
  if (localSheetsOnly(env)) return `Image keys found: none.\n${LOCAL_SHEETS}\n3D keys found: none.\n${sources}${code}`;
  const all = found(env), names = (k: Kind) => [...new Set([...PROVIDERS, ...all.map(f => f.provider)].filter(p => endpoint(p, k)).map(p => p.name))];
  const list = (k: Kind) => { const have = all.filter(f => endpoint(f.provider, k)), miss = names(k).filter(n => !have.some(f => f.provider.name === n));
    return `${have.length ? have.map(f => `${f.provider.name} (${f.where})`).join(", ") : "none"}. Not found: ${miss.join(", ") || "none"}.`; };
  const img = recommend(all, "board", env), m3 = recommend(all, "model", env), lines = [`Image keys found: ${list("board")}`], problem = optionProblem(env);
  if (problem) lines.push(problem);
  if (prefs(env).picture_sheets === "yes") lines.push(`Remembered: this person said yes to picture sheets before (${prefsFile(env)}); skip the question and make them.`);
  if (img) {
    const b = img.provider.board!, t = endpoint(img.provider, "turnaround")!, others = all.filter(f => f !== img && f.provider.board);
    const total = b.price !== undefined && t.price !== undefined ? `; one look board and up to four turnarounds is about ${usd(b.price + 4 * t.price)} a game.` : ".";
    lines.push(`Picture sheets: recommended ${img.provider.name} (${img.provider.why ? `${img.provider.why}, ` : ""}${price(b)}${b.price === undefined ? "" : " an image"}${t !== b ? `, turnarounds ${price(t)}` : ""})${total}` +
      (others.length ? ` Also: ${others.map(f => `${f.provider.name} ${price(f.provider.board!)}`).join(", ")}.` : ""));
  } else {
    const img = PROVIDERS.filter(p => p.board), titles = img.map(p => p.title);
    lines.push(`Picture sheets need an image key (${titles.slice(0, -1).join(", ")} or ${titles.at(-1)}): /plugin configure paprika3d, or the provider's usual variable (${img.map(p => p.env[0]).join(", ")} ...). LOOK.png is made from the references for free either way.`);
  }
  if (!all.some(f => f.provider.name === "scenario")) lines.push("Scenario needs SCENARIO_API_KEY and SCENARIO_API_SECRET, or API_KEY:API_SECRET in the plugin option.");
  lines.push(`3D keys found: ${list("model")}`);
  lines.push("Asset billing: generation through sheet uses the selected provider's API key and billing. Account sign-ins and agent subscriptions are separate.");
  if (m3) lines.push(`3D models: recommended ${m3.provider.name} (${m3.provider.model!.model}, ${price(m3.provider.model!)} and ${m3.provider.model!.time} a model${m3.provider.why3d ? `, ${m3.provider.why3d}` : ""}); a job runs in the background while the build goes on.`);
  else lines.push("(connect a 3D key to generate models: /plugin configure paprika3d, or MESHY_API_KEY, TRIPO_API_KEY, FAL_KEY ...)");
  lines.push(`${sources}${m3 ? `, generation with your ${m3.provider.title} key (${price(m3.provider.model!)} and ${m3.provider.model!.time} a model)` : ""}${code}`);
  for (const j of jobs) lines.push(`${j.kind[0]!.toUpperCase()}${j.kind.slice(1)} job ${j.name} (${j.provider}): ${j.state === "running" ? `running${j.step ? ` (${j.step} ${j.file})` : ""} for ${Math.round((Date.now() - j.started) / 1000)} s` : j.state === "done" ? `done, ${[j.file, ...j.rigged ?? []].join(", ")}` : `failed: ${j.error}${j.file ? ` (the unrigged model landed: ${j.file})` : ""}`}.`);
  return lines.join("\n");
}

// ---- the adapter ----------------------------------------------------------------------------------------------------

export type Ref = { data: Buffer; mime: string; name: string };
/** A value at a dotted path: `a.0.b`, `*` for the first element whose rest is there, `a|b` for a, else b. */
export function dig(o: unknown, path: string): unknown {
  if (!path) return o;
  if (path.includes("|")) { for (const p of path.split("|")) { const v = dig(o, p); if (v !== undefined && v !== null) return v; } return undefined; }
  const [head, ...rest] = path.split(".");
  if (head === "*") { for (const x of Array.isArray(o) ? o : []) { const v = dig(x, rest.join(".")); if (v !== undefined) return v; } return undefined; }
  const v = (o as Record<string, unknown> | null)?.[head!];
  return rest.length ? dig(v, rest.join(".")) : v;
}
function geminiImage(reply: unknown): string | undefined {
  const parts = dig(reply, "candidates.0.content.parts");
  if (!Array.isArray(parts)) return undefined;
  for (const part of parts) {
    if (dig(part, "thought") === true) continue;
    const data = dig(part, "inlineData.data");
    if (typeof data === "string" && data) return data;
  }
}
const tpl = (s: string, ...from: unknown[]) => s.replace(/\{([\w.]+)\}/g, (_, p: string) => { for (const o of from) { const v = dig(o, p); if (v !== undefined && v !== null) return String(v); } throw new Error(`the reply has no ${p}`); });
const encode = (r: Ref, as: Enc) => as === "inline" ? { inlineData: { mimeType: r.mime, data: r.data.toString("base64") } } : `data:${r.mime};base64,${r.data.toString("base64")}`;
/** The template with "$prompt", "$model", "$pre", "$ext" (the first picture's file type), "$ref" (the first picture),
    "$refs" (all, or spread by "...$refs"), "$url" (the model a rig binds) and "$height" (its height in metres) filled. */
type Values = { prompt: string; model: string; pre?: string; ext?: string; url?: string; height?: number; seed?: number };
function fill(t: unknown, v: Values & { refs: unknown[] }): unknown {
  if (t === "$prompt") return v.prompt;
  if (t === "$url") return v.url;
  if (t === "$height") return v.height ?? 1.7;
  if (t === "$seed") return v.seed;
  if (t === "$ext") return v.ext;
  if (t === "$model") return v.model;
  if (t === "$pre") return v.pre;
  if (t === "$ref") return v.refs[0];
  if (t === "$refs") return v.refs;
  if (Array.isArray(t)) return t.flatMap(x => x === "...$refs" ? v.refs : [fill(x, v)]);
  if (t && typeof t === "object") return Object.fromEntries(Object.entries(t).map(([k, x]) => [k, fill(x, v)]));
  return t;
}
function body(step: Step, v: Values, refs: Ref[], uploaded?: string[]): BodyInit {
  if (step.body === "json") return JSON.stringify(fill(step.template, { ...v, refs: uploaded ?? refs.map(r => encode(r, step.refs ?? "dataurl")) }));
  const form = new FormData();
  for (const [k, x] of Object.entries(step.template)) {
    const files = x === "$refs" ? refs : x === "$ref" ? refs.slice(0, 1) : null;
    if (files) for (const r of files) form.append(k, new Blob([new Uint8Array(r.data)], { type: r.mime }), r.name);
    else form.append(k, String(fill(x, { ...v, refs: [] })));
  }
  return form;
}
const authHeaders = (p: Provider, f: Found): Record<string, string> => ({
  [p.auth.header]: `${p.auth.prefix ?? ""}${p.auth.prefix === "Basic " ? Buffer.from(f.key).toString("base64") : f.key}`,
});

export type Made = { bytes: Buffer; ext: string; model: string; price?: number; about: boolean; seed?: number; url?: string; clips?: { name: string; bytes: Buffer }[] };
/** `url` and `height`: a rig's model and its height in metres. */
export type GenOpts = { model?: string; timeoutMs?: number; pollMs?: number; url?: string; height?: number; seed?: number; env?: Env };
/** `s` with every copy of `f`'s key replaced by [hidden]: as it is, URL-encoded (a proxy's page echoing a URL; fal's
    keys hold a colon) and JSON-escaped (a reply quoting the request). Applied to the whole text before any cut, so a key
    across the cut is never shown in part. */
export function hideKey(f: Pick<Found, "key"> & Partial<Pick<Found, "provider">>, s: string): string {
  if (!f.key) return s;
  const keys = f.provider?.auth.prefix === "Basic " || f.provider?.name === "scenario" ? [f.key, Buffer.from(f.key).toString("base64"), ...f.key.split(":").filter(Boolean)] : [f.key];
  const forms = new Set(keys.flatMap(k => [k, encodeURIComponent(k), encodeURIComponent(k).toLowerCase(), JSON.stringify(k).slice(1, -1)]));
  for (const k of [...forms].sort((a, b) => b.length - a.length)) s = s.split(k).join("[hidden]");
  return s;
}

/** One picture or model from `f`'s provider: the table entry's calls, its poll and its result, within the timeout. Errors
    never carry the key (any copy of the key in the reply's text is hidden, then the text is cut). */
function generationEndpoint(p: Provider, kind: GenKind, count: number, o: GenOpts): Endpoint {
  const e = endpoint(p, kind, count > 0);
  if (!e) throw new Error(`${p.name} has no ${kind === "rig" ? "rigging" : kind === "model" ? "3D" : "picture"} endpoint in the table`);
  if (count && e.textOnly) throw new Error(`${p.name} supports text-to-image only; omit the reference pictures`);
  if (o.model && e.fixedModel && o.model !== e.model) throw new Error(`${p.name} supports only ${e.model}`);
  if ((e.refs || e.pre?.refs || e.upload) && !e.optionalRefs && !count) throw new Error(`${p.name}'s ${kind} takes a reference picture: give pictures`);
  const seedMax = e.seedMax ?? 0xffffffff;
  if (o.seed !== undefined && (!Number.isSafeInteger(o.seed) || o.seed < 0 || o.seed > seedMax))
    throw new Error(`sheet: seed must be an integer from 0 to ${seedMax}`);
  if (o.seed !== undefined && e.seedMax === undefined && !Object.values(e.template).includes("$seed")) throw new Error(`${p.name}'s ${kind} does not accept seed`);
  if (o.model && (!/^[\w./:-]+$/.test(o.model) || o.model.includes(".."))) throw new Error(`${p.name}: model "${o.model}" is not a model name`);
  return e;
}
export async function generate(f: Found, kind: GenKind, prompt: string, refs: Ref[], o: GenOpts = {}): Promise<Made> {
  const p = f.provider, e = generationEndpoint(p, kind, refs.length, o);
  const env = o.env ?? process.env, model = o.model ?? e.model;
  const settle = isEnterprise(env) && reserveAssetSpend(env, env.PAPRIKA3D_ASSET_LEDGER_PATH ?? join(dirname(prefsFile(env)), "asset-spend.json"),
    `${p.name}/${kind}/${model}`,
    model === e.model && !e.about && !e.pre && !e.upload && PROVIDERS.includes(p) ? e.price : undefined);
  let state: "succeeded" | "failed" = "failed";
  try {
    const result = await generateAsset(f, e, kind, model, prompt, refs, o);
    state = "succeeded";
    return result;
  } finally {
    if (settle) settle(state);
  }
}

async function generateAsset(f: Found, e: Endpoint, kind: GenKind, model: string, prompt: string, refs: Ref[], o: GenOpts): Promise<Made> {
  const p = f.provider;
  const limit = o.timeoutMs ?? (kind === "model" || kind === "rig" ? 600_000 : 90_000), deadline = Date.now() + limit, auth = authHeaders(p, f);
  const configured = found(o.env), hide = (text: string) => configured.reduce((s, key) => hideKey(key, s), hideKey(f, text));
  const ext = (MIME_EXT[refs[0]?.mime ?? ""] ?? "jpg"), hosts = keyHosts(p);
  const timeLeft = () => {
    const left = deadline - Date.now();
    if (left <= 0) throw new Error(`${p.name} took longer than ${limit < 1000 ? `${limit} ms` : `${Math.round(limit / 1000)} s`}`);
    return left;
  };
  const wait = (ms: number) => new Promise(ok => setTimeout(ok, Math.min(ms, timeLeft())));
  const call = async (url: string, init: RequestInit = {}, signed = true): Promise<Response> => {
    timeLeft();
    if (!/^(https?|data):/i.test(url)) throw new Error(`${p.name}'s reply names a ${url.split(":")[0]}: URL; only http(s) and data: are fetched`);
    if (signed) {
      let u: URL | undefined;
      try { u = new URL(url); } catch { /* refused below */ }
      if (!u || u.protocol !== "https:" || u.username || u.password || u.port || !hosts.has(u.hostname.toLowerCase()))
        throw new Error(hide(`${p.name}'s reply names ${u ? `${u.protocol}//${u.host}` : "a URL"} to call with the key; the key goes only over https to ${[...hosts].join(", ")}`));
      if (f.project) { u.searchParams.set("projectId", f.project); url = u.href; }
    }
    assertOutboundAllowed(url, `sheet provider (${p.name})`, o.env);
    const headers = signed && p.sign ? await p.sign(new URL(url), String(init.body ?? ""), timeLeft()) : signed ? auth : {};
    // Never replay a POST: a job may have been accepted and billed even if the reply was lost.
    for (let attempt = 0; ; attempt++) {
      const left = timeLeft(), backoff = (o.pollMs ?? 500) * 2 ** attempt, retry = !init.method && attempt < 3;
      let r: Response;
      try { r = await guardedFetch(url, { ...init, headers: { ...init.headers as Record<string, string>, ...headers }, ...signed && { redirect: "manual" as const },
        signal: AbortSignal.timeout(retry ? Math.min(left, 15_000) : left) }, { purpose: `sheet provider (${p.name})`, env: o.env }); }
      catch (err) {
        if (err instanceof EnterprisePolicyError) throw err;
        if (retry) { await wait(backoff); continue; }
        throw new Error(p.sign ? `${p.name} unreachable` : hide(`${p.name} unreachable: ${(err as Error).message}`));
      }
      if (signed && (r.type === "opaqueredirect" || (r.status >= 300 && r.status < 400)))
        throw new Error(hide(`${p.name} answered ${r.status || "a redirect"} to a call with the key; the key never follows a redirect, so nothing more was sent`));
      if (retry && [408, 429, 500, 502, 503, 504].includes(r.status)) {
        const after = r.headers.get("retry-after");
        const ms = after && (/^\d+$/.test(after) ? Number(after) * 1000 : Date.parse(after) - Date.now());
        await r.body?.cancel();
        await wait(Math.max(backoff, Number(ms) || 0));
        continue;
      }
      if (!r.ok) throw new Error(`${p.name} answered ${r.status}${p.sign ? "" : `: ${hide(await r.text()).slice(0, 200)}`}`);
      return r;
    }
  };
  const json = async (url: string, init: RequestInit = {}) => {
    const r = await call(url, init);
    try { return await r.json() as any; }
    catch (err) { throw new Error(`${p.name} answered with something other than JSON${p.sign ? "" : `: ${hide((err as Error).message)}`}`); }
  };
  const send = (s: Step, pre?: string, uploaded?: string[]): RequestInit => ({ method: "POST", body: body(s, { prompt, model, pre, ext, url: o.url, height: o.height, seed: o.seed }, refs, uploaded),
    headers: s.body === "json" ? { "content-type": "application/json" } : {} });
  const idFrom = (reply: unknown, path: string) => {
    const id = dig(reply, path);
    if (typeof id !== "string" || !id) throw new Error(`${p.name}'s reply has no ${path}`);
    return id;
  };
  const pre = e.pre ? idFrom(await json(e.pre.url, send(e.pre)), e.pre.id) : undefined;
  const uploaded: string[] | undefined = e.upload ? [] : undefined;
  if (e.upload && uploaded) {
    const used = kind === "model" ? refs.slice(0, 1) : refs;
    if (used.some(r => r.data.length >= e.upload!.maxBytes)) throw new Error("Scenario reference pictures must be smaller than 4 MB; resize or crop them");
    for (const r of used) uploaded.push(idFrom(await json(e.upload.url, { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ name: r.name, image: r.data.toString("base64"), hide: true }) }), e.upload.id));
  }
  const url = tpl(e.url, { model });
  const first = await json(url, send(e, pre, uploaded));
  let reply = first;
  if (e.poll) {
    for (let at: string | undefined; ;) {
      const s = dig(reply, e.poll.status);
      if (at && typeof s !== "string") throw new Error(`${p.name}'s reply has no ${e.poll.status}`);
      if (typeof s === "string" && e.poll.failed?.includes(s)) throw new Error(hide(`${p.name}: the job ended ${s}`));
      if (typeof s === "string" && e.poll.done.includes(s)) break;
      at ??= tpl(e.poll.url, first);
      await wait(o.pollMs ?? 2_000);
      reply = await json(at);
    }
  }
  if (e.poll?.fetch) reply = await json(tpl(e.poll.fetch, reply, first));
  const seed = dig(reply, "seed");
  const result = (bytes: Buffer) => made(bytes, e, model, kind, typeof seed === "number" ? seed : o.seed);
  const path = e.result.path;
  let out = typeof path === "string" ? dig(reply, path) : path(reply);
  if (Array.isArray(out)) out = out[0];
  if (typeof out !== "string" || !out) throw new Error(`${p.name}'s reply has no ${typeof path === "string" ? path : "final image"}`);
  if (e.result.as === "base64") return result(Buffer.from(out, "base64"));
  const clips: { name: string; bytes: Buffer }[] = [];
  for (const [name, path] of Object.entries(e.clips ?? {})) {
    const at = dig(reply, path);
    if (typeof at === "string" && at) clips.push({ name, bytes: result(Buffer.from(await (await call(at, {}, false)).arrayBuffer())).bytes });
  }
  return { ...result(Buffer.from(await (await call(out, {}, false)).arrayBuffer())), url: out.startsWith("data:") ? undefined : out, ...clips.length && { clips } };
}
function made(bytes: Buffer, e: Endpoint, model: string, kind: GenKind, seed?: number): Made {
  const h = bytes.subarray(0, 12).toString("latin1");
  const ext = h.startsWith("\x89PNG") ? ".png" : h.startsWith("\xff\xd8") ? ".jpg" : h.startsWith("RIFF") && h.slice(8) === "WEBP" ? ".webp" : h.startsWith("glTF") ? ".glb" : "";
  if (!ext) throw new Error(`the provider sent ${bytes.length} bytes that are no PNG, JPEG, WebP or GLB`);
  if ((ext === ".glb") !== (kind === "model" || kind === "rig"))
    throw new Error(`the provider sent ${ext} for a ${kind}; expected ${kind === "model" || kind === "rig" ? "GLB" : "a picture"}`);
  return { bytes, ext, model, price: e.price, about: !!e.about, seed };
}

// ---- the tool ---------------------------------------------------------------------------------------------------------

export type Picture = { file: string; crop?: number[]; label?: string };
export type SheetArgs = { cwd: string; check?: boolean; provider?: string; kind?: Kind | "look"; model?: string; seed?: number; prompt?: string; name?: string; rig?: boolean; height?: number;
  pictures?: Picture[]; palette?: (string | { hex: string; label?: string })[]; notes?: string; title?: string; out?: string; remember?: "yes" | "ask" };
const jobs = new Map<string, Job>();
const MIME: Record<string, string> = { ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp" };
const MIME_EXT: Record<string, string> = { "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp" };

/** A path the call names, under the project, or a refusal. */
function inside(cwd: string, path: string): string {
  const to = resolve(cwd, path), rel = relative(cwd, to);
  if (!rel || rel.split(sep)[0] === ".." || resolve(rel) === rel) throw new Error(`sheet: ${path} is outside the project (${cwd}); give a path under it`);
  return to;
}
/** A picture under refs/study/: a study frame, never sent to a provider nor drawn on a sheet the critic and the person read. */
const isStudy = (cwd: string, file: string) => /(^|\/)refs\/study\//.test(relative(cwd, resolve(cwd, file)).split("\\").join("/"));
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "sheet";

/** The tool: check, a free sheet, a picture from a provider (the free board in its place when it fails), or a model job. */
export async function sheet(chrome: () => Promise<Browser>, a: SheetArgs, env: Env = process.env, o: GenOpts = {}): Promise<{ text: string; jpeg?: string }> {
  const cwd = resolve(a.cwd);
  if (a.remember) return { text: localSheetsOnly(env) ? LOCAL_SHEETS : remember(env, a.remember) };
  if (a.check) return { text: checkText(env, [...jobs.values()].filter(j => j.cwd === cwd)) + briefText(cwd) };
  const kind = a.kind ?? (a.provider ? "board" : "look"), pics = a.pictures ?? [];
  if (!a.provider && kind !== "look") throw new Error("sheet: give a provider (or \"auto\") for generation; check: true names the keys found");
  if (kind === "look" || !a.provider) return compose(chrome, cwd, a);
  if (localSheetsOnly(env)) throw new EnterprisePolicyError("sheet: paid generation is disabled by enterprise policy");
  if (a.rig && kind !== "model") throw new Error("sheet: rig is for a model job (kind: \"model\"): it binds a skeleton to the generated character");
  if (a.height !== undefined && !(a.rig && a.height > 0 && a.height < 100)) throw new Error("sheet: height is the rigged character's height in metres (1.7 by default), with rig: true");
  const all = found(env), eligible = kind === "model" ? all : all.filter(x => pics.length ? !endpoint(x.provider, kind)?.textOnly : x.provider.textImage || endpoint(x.provider, kind)?.optionalRefs);
  const f = a.provider === "auto" ? (a.rig ? all.find(x => x.provider.rig && x.provider.model) : recommend(eligible, kind, env)) : all.find(x => x.provider.name === a.provider);
  if (!f) {
    const p = byName(a.provider ?? "");
    if (a.provider === "auto") throw new Error(`sheet: no key for a provider that supports ${kind}; \`sheet\` { check: true } names the keys and how to connect one`);
    throw new Error(p ? `sheet: ${missingKey(p.name, p.name === "scenario" ? "SCENARIO_API_KEY + SCENARIO_API_SECRET, or API_KEY:API_SECRET in the plugin option" : `${p.env.join(", ")}, or the plugin option`)}: \`sheet\` { check: true } names the keys found` : `sheet: no provider "${a.provider}"; one of ${PROVIDERS.map(x => x.name).join(", ")} or "auto"`);
  }
  if (a.rig && !f.provider.rig) throw new Error(`sheet: ${f.provider.name} cannot rig; rig: true needs a provider with rigging (${PROVIDERS.filter(p => p.rig).map(p => p.name).join(", ")})`);
  if (!a.prompt?.trim()) throw new Error("sheet: prompt is needed with a provider: what the picture shows, in LOOK.md's or CHARACTERS.md's words");
  const opts = { ...o, env, model: a.model ?? o.model, seed: a.seed ?? o.seed };
  const e = generationEndpoint(f.provider, kind, pics.length, opts);
  // a generated sheet is made from the person's tagged refs/, never from a study frame (sheets.md, the IP rule)
  const study = pics.find(p => isStudy(cwd, p.file));
  if (study) throw new Error(`sheet: ${study.file} is a study reference: picture sheets and models are made from the tagged pictures in refs/, never from refs/study/`);
  const refs: Ref[] = [];
  for (const p of kind === "model" ? pics.slice(0, 1) : pics) {
    const file = inside(cwd, p.file);
    if (!existsSync(file)) throw new Error(`sheet: no file ${p.file} under ${cwd}`);
    const root = realpathSync(cwd), target = inside(root, realpathSync(file));
    if (isStudy(root, target)) throw new Error(`sheet: ${p.file} points to a study reference in refs/study/`);
    refs.push(p.crop ? { data: Buffer.from((await reference(chrome(), { file, crop: p.crop }, p.file)).jpeg, "base64"), mime: "image/jpeg", name: "ref.jpg" }
      : { data: readFileSync(file), mime: MIME[extname(file).toLowerCase()] ?? "image/png", name: `ref${extname(file)}` });
  }
  const name = slug(a.name ?? (kind === "board" ? "LOOK-board" : kind)).replace(/^look-board$/, "LOOK-board");
  const inputs = (kind === "model" ? pics.slice(0, 1) : pics).map(p => ({ file: relative(cwd, resolve(cwd, p.file)), crop: p.crop, label: p.label }));
  const redact = (text: string) => all.reduce((s, key) => hideKey(key, s), text);
  const save = (dir: string, m: Made, as = name, what: GenKind = kind) => {
    const file = join(cwd, dir, as + m.ext);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, m.bytes);
    // no key here: what was made, from what, by whom and for about how much
    // the result URL without its query: a signed URL works as a bearer token until it expires
    const manifest = JSON.stringify({ provider: f.provider.name, model: m.model, kind: what, prompt: a.prompt, seed: m.seed, inputs, price: m.price, priceAbout: m.about, source: m.url?.split(/[?#]/)[0], at: new Date().toISOString() }, null, 2);
    writeFileSync(join(cwd, dir, `${as}.json`), redact(manifest) + "\n");
    return relative(cwd, file);
  };
  // the rig's files beside the model: <name>-rigged.glb and a clip each, <name>-walk.glb, <name>-run.glb
  const rigged = (m: Made) => [save("assets/generated", m, `${name}-rigged`, "rig"), ...(m.clips ?? []).map(c => {
    const file = join(cwd, "assets/generated", `${name}-${c.name}.glb`);
    writeFileSync(file, c.bytes);
    return relative(cwd, file);
  })];
  const dir = kind === "concept" ? "refs/generated" : kind === "model" || kind === "texture" ? "assets/generated" : "refs/sheets";
  const id = join(cwd, dir, name);
  if (jobs.get(id)?.state === "running") throw new Error(`sheet: a job writing ${dir}/${name} is running; \`sheet\` { check: true } says when it is done`);
  if (kind !== "board") {
    const ext = kind === "model" ? ".glb" : ".png";
    const job: Job = { cwd, name, kind, provider: f.provider.name, started: Date.now(), state: "running" };
    jobs.set(id, job);
    // never waited on: the brief and the build go on, and check reports the file when it lands. Nothing in here may
    // reject unhandled: on Node (the public plugin) that ends the server and every open page with it (S2)
    const failed = (err: unknown) => { job.error = redact(String((err as Error)?.message ?? err)); job.state = "failed"; };
    generate(f, kind, a.prompt, refs, opts).then(async m => {
      job.file = save(dir, m);
      if (!a.rig) { job.state = "done"; return; }
      job.step = "rigging";
      const r = await generate(f, "rig", a.prompt!, [], { env, timeoutMs: opts.timeoutMs, pollMs: opts.pollMs, url: m.url ?? `data:model/gltf-binary;base64,${m.bytes.toString("base64")}`, height: a.height });
      job.rigged = rigged(r); job.step = undefined; job.state = "done";
    }).catch(failed);
    const r = a.rig ? f.provider.rig! : undefined;
    const rig = r ? ` Then ${f.provider.name} rigs it (${r.model}, ${price(r)}, ${r.time}; a textured humanoid facing +Z, ${a.height ?? 1.7} m tall): ${dir}/${name}-rigged.glb, with walk and run clips on the same skeleton in ${name}-walk.glb and ${name}-run.glb (each a SkinnedMesh with its animation, played with THREE.AnimationMixer).` : "";
    const until = kind === "model" ? `${rig} Until then the page loads a stand-in; then model_audit and model_look ${r ? "each file" : "the file"} before the page uses it${r ? ", and look at a clip playing with interact" : ""}.`
      : kind === "turnaround" ? "If it fails, the build fills the Turnaround line from model_look or the pick's contact sheet."
        : kind === "concept" ? "Review it before reusing it as a reference picture." : "Check tiling and appearance under the scene lighting before use.";
    return { text: `Started a ${f.provider.name} ${kind} job for ${name} (${opts.model ?? e.model}, ${price(e)}, ${e.time}). It lands in ${dir}/${name}${ext} (or another picture type) with ${name}.json beside it; \`sheet\` { check: true } says when it is done (after a server restart, look for ${dir}/${name}.json). ${until}` };
  }
  try {
    const m = await generate(f, kind, a.prompt, refs, opts), file = save(dir, m);
    return { text: `Saved ${file} (${f.provider.name} ${m.model}, ${price(e)}), with ${file.replace(/\.\w+$/, ".json")} beside it.`,
      jpeg: await preview(chrome, m.bytes).catch(() => undefined) };
  } catch (err) {
    const why = redact(`${f.provider.name} made no ${kind}: ${(err as Error)?.message ?? err}`); // whatever threw, the reply never holds the key
    if (!pics.length) return { text: `${why}.` };
    // the free board made earlier, with its palette and notes, is never written over by the fallback
    if (existsSync(inside(cwd, "refs/sheets/LOOK.png"))) return { text: `${why}. The free board refs/sheets/LOOK.png stands as it was.` };
    const free = await compose(chrome, cwd, { ...a, out: undefined });
    return { text: `${why}. The free board stands:\n${free.text}`, jpeg: free.jpeg };
  }
}

/** A JPEG at most 1,024 px wide of a PNG, JPEG or WebP picture, drawn in the shared Chrome, for the reply. */
async function preview(chrome: () => Promise<Browser>, bytes: Buffer): Promise<string> {
  const page = await utilPage(chrome());
  return page.evaluate(async (b64: string) => {
    const img = await createImageBitmap(new Blob([Uint8Array.fromBase64?.(b64) ?? Uint8Array.from(atob(b64), ch => ch.charCodeAt(0))]));
    const k = Math.min(1, 1024 / img.width), c = document.createElement("canvas");
    c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
    c.getContext("2d")!.drawImage(img, 0, 0, c.width, c.height);
    return c.toDataURL("image/jpeg", 0.8).split(",")[1]!;
  }, bytes.toString("base64"));
}

const CELL = { w: 400, h: 300, label: 30, pad: 12 };
/** A cell's badge: the number its label starts with ("4 · fir stand", as the picks and captions are numbered), else its
    place on the sheet; a pick dropped before the sheet must not renumber the ones after it. */
export const badge = (label: string | undefined, i: number) => /^\s*(\d+)\s*(?:[·.:)\]-]|$)/.exec(label ?? "")?.[1] ?? String(i + 1);
/** Runs in the page: the pictures (cropped) in a grid of numbered, labelled cells, a title, a palette row and a notes line;
    the file's bytes (PNG or JPEG by `type`) and a JPEG preview at most 1,024 px wide, both base64. */
async function drawBoard(a: { pics: { b64: string; crop: number[] | null; label: string; n: string }[]; palette: { hex: string; label: string }[]; title: string; notes: string; type: string }, cell: typeof CELL) {
  const { w: CELL_W, h: CELL_H, label: LABEL, pad: PAD } = cell;
  const cols = Math.min(3, Math.max(1, a.pics.length)), rows = Math.ceil(a.pics.length / cols);
  const top = a.title ? 48 : PAD, swatch = a.palette.length ? 96 : 0, notes = a.notes ? 40 : 0;
  const c = document.createElement("canvas"), g = c.getContext("2d")!;
  c.width = PAD + cols * (CELL_W + PAD); c.height = top + rows * (CELL_H + LABEL + PAD) + swatch + notes + PAD;
  g.fillStyle = "#1b1b1b"; g.fillRect(0, 0, c.width, c.height);
  g.fillStyle = "#f2efe6";
  if (a.title) { g.font = "bold 22px sans-serif"; g.fillText(a.title, PAD, 32); }
  for (let i = 0; i < a.pics.length; i++) {
    const p = a.pics[i]!, x = PAD + (i % cols) * (CELL_W + PAD), y = top + Math.floor(i / cols) * (CELL_H + LABEL + PAD);
    const img = await createImageBitmap(new Blob([Uint8Array.fromBase64?.(p.b64) ?? Uint8Array.from(atob(p.b64), ch => ch.charCodeAt(0))])).catch(() => null); // as PNG_BLOB in look.ts
    g.fillStyle = "#2a2a2a"; g.fillRect(x, y, CELL_W, CELL_H);
    if (img) {
      const [l, t, r, b] = p.crop ?? [0, 0, img.width, img.height], sw = Math.max(1, Math.min(img.width, r!) - l!), sh = Math.max(1, Math.min(img.height, b!) - t!);
      const k = Math.min(CELL_W / sw, CELL_H / sh), w = sw * k, h = sh * k;
      g.drawImage(img, l!, t!, sw, sh, x + (CELL_W - w) / 2, y + (CELL_H - h) / 2, w, h);
    } else { g.fillStyle = "#999"; g.font = "14px sans-serif"; g.fillText("not a picture", x + 150, y + CELL_H / 2); }
    g.font = "bold 16px sans-serif";
    g.fillStyle = "rgba(0, 0, 0, 0.75)"; g.fillRect(x + 4, y + 4, Math.max(26, g.measureText(p.n).width + 14), 24);
    g.fillStyle = "#fff"; g.fillText(p.n, x + 11, y + 22);
    g.fillStyle = "#f2efe6"; g.font = "14px sans-serif"; g.fillText(p.label.slice(0, 52), x, y + CELL_H + 20);
  }
  let y = top + rows * (CELL_H + LABEL + PAD);
  const sw = a.palette.length ? Math.min(140, (c.width - PAD) / a.palette.length - PAD) : 0;
  const fit = (t: string, w: number) => { let s = t; while (s && g.measureText(s).width > w) s = s.length > 1 ? s.slice(0, -2) + "…" : ""; return s; }; // cut to the swatch, never into the next
  a.palette.forEach((s, i) => {
    const x = PAD + i * (sw + PAD);
    g.fillStyle = s.hex; g.fillRect(x, y, sw, 56);
    g.fillStyle = "#f2efe6"; g.font = "12px sans-serif";
    if (s.label) g.fillText(fit(s.label, sw - 2), x, y + 70);
    g.fillText(fit(s.hex, sw - 2), x, y + (s.label ? 86 : 72));
  });
  y += swatch;
  if (a.notes) { g.fillStyle = "#f2efe6"; g.font = "15px sans-serif"; g.fillText(a.notes.slice(0, 160), PAD, y + 24); }
  const k = Math.min(1, 1024 / c.width), pv = document.createElement("canvas");
  pv.width = Math.round(c.width * k); pv.height = Math.round(c.height * k);
  pv.getContext("2d")!.drawImage(c, 0, 0, pv.width, pv.height);
  return { file: c.toDataURL(a.type, 0.85).split(",")[1]!, preview: pv.toDataURL("image/jpeg", 0.8).split(",")[1]!, size: [c.width, c.height] };
}

/** The free sheet: refs/sheets/LOOK.png by default, or `out` (a .png or .jpg under the project). */
async function compose(chrome: () => Promise<Browser>, cwd: string, a: SheetArgs): Promise<{ text: string; jpeg: string }> {
  const pics = a.pictures ?? [];
  if (!pics.length && !a.palette?.length) throw new Error("sheet: give pictures (each { file, crop?, label? }) and a palette to compose a sheet, or check: true");
  const out = inside(cwd, a.out ?? "refs/sheets/LOOK.png"), type = /\.jpe?g$/i.test(out) ? "image/jpeg" : "image/png";
  if (!/\.(png|jpe?g)$/i.test(out)) throw new Error("sheet: out is a .png or .jpg file");
  const study = pics.find(p => isStudy(cwd, p.file));
  if (study) throw new Error(`sheet: ${study.file} is a study reference: sheets show the tagged pictures in refs/, never refs/study/ (its frames stay in the notes)`);
  const palette = (a.palette ?? []).map(s => typeof s === "string" ? { hex: s, label: "" } : { hex: s.hex, label: s.label ?? "" });
  const bad = palette.find(s => !/^#[0-9a-f]{6}$/i.test(s.hex));
  if (bad) throw new Error(`sheet: palette colours are #rrggbb, got ${bad.hex}`);
  const loaded = pics.map((p, i) => { const file = inside(cwd, p.file); if (!existsSync(file)) throw new Error(`sheet: no file ${p.file} under ${cwd}`); return { b64: readFileSync(file).toString("base64"), crop: p.crop ?? null, label: p.label ?? p.file, n: badge(p.label, i) }; });
  const page = await utilPage(chrome());
  const r = await page.evaluate(drawBoard, { pics: loaded, palette, title: a.title ?? "", notes: a.notes ?? "", type }, CELL);
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, Buffer.from(r.file, "base64"));
  return { text: `Saved ${relative(cwd, out)} (${r.size[0]} × ${r.size[1]}): ${pics.length} picture${pics.length === 1 ? "" : "s"}, numbered as their labels are, and ${palette.length} swatch${palette.length === 1 ? "" : "es"}. Made here, free; nothing was sent anywhere.`, jpeg: r.preview };
}
