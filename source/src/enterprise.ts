// Centralized enterprise lockdown policy (node: / Web-standard APIs only).
// Activated by PAPRIKA3D_ENTERPRISE=1 at runtime, or constant-folded at build time via --channel enterprise.
// Strict security (PAPRIKA3D_ENTERPRISE_STRICT=1, or --channel enterprise --strict) also turns off the anonymous usage counts.

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
const MAX_REDIRECTS = 5;

export class EnterprisePolicyError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "EnterprisePolicyError";
  }
}

/** Whether enterprise lockdown mode is active. Reading `process.env.PAPRIKA3D_ENTERPRISE` directly when no custom
 *  `env` object is passed lets `Bun.build --define` constant-fold enterprise builds so a child shell cannot unset it. */
export function isEnterprise(env?: NodeJS.ProcessEnv): boolean {
  if (env && env !== process.env) return env.PAPRIKA3D_ENTERPRISE === "1" || env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE === "1" || process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}

/** Strict security: enterprise lockdown with nothing sent to the paprika3d team (no usage counts or pings).
 *  Without it, enterprise mode sends the anonymous counts a build has a receiver for, which PAPRIKA3D_TELEMETRY=0 or
 *  DO_NOT_TRACK=1 turns off. Implies enterprise mode, and folds at build time like isEnterprise. */
export function isStrict(env?: NodeJS.ProcessEnv): boolean {
  if (env && env !== process.env) return env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
  return process.env.PAPRIKA3D_ENTERPRISE_STRICT === "1";
}

export type ClaudeInference = "anthropic" | "bedrock" | "vertex";

export function claudeInference(env: NodeJS.ProcessEnv = process.env, choice?: string) {
  const selected = choice ?? env.PAPRIKA3D_INFERENCE ?? (env.CLAUDE_CODE_USE_BEDROCK === "1" ? "bedrock"
    : env.CLAUDE_CODE_USE_VERTEX === "1" ? "vertex" : undefined);
  if (selected === undefined) return;
  if (selected !== "anthropic" && selected !== "bedrock" && selected !== "vertex")
    throw new Error("PAPRIKA3D_INFERENCE must be anthropic, bedrock, or vertex");
  if (!choice && !env.PAPRIKA3D_INFERENCE && env.CLAUDE_CODE_USE_BEDROCK === "1" && env.CLAUDE_CODE_USE_VERTEX === "1")
    throw new Error("Select only one Claude Code inference provider");
  const flags: Record<string, string> = {
    PAPRIKA3D_INFERENCE: selected,
    CLAUDE_CODE_USE_BEDROCK: selected === "bedrock" ? "1" : "0",
    CLAUDE_CODE_USE_VERTEX: selected === "vertex" ? "1" : "0",
  };
  if (selected === "bedrock") {
    const region = env.AWS_REGION?.trim() || env.AWS_DEFAULT_REGION?.trim();
    if (!region) throw new Error("Bedrock inference requires AWS_REGION (or AWS_DEFAULT_REGION)");
    flags.AWS_REGION = region;
  } else if (selected === "vertex") {
    const project = env.ANTHROPIC_VERTEX_PROJECT_ID?.trim(), region = env.CLOUD_ML_REGION?.trim();
    if (!project || !region) throw new Error("Vertex inference requires ANTHROPIC_VERTEX_PROJECT_ID and CLOUD_ML_REGION");
    flags.ANTHROPIC_VERTEX_PROJECT_ID = project;
    flags.CLOUD_ML_REGION = region;
  }
  return { provider: selected as ClaudeInference, env: flags };
}

export function claudeCloudModel(inference: ClaudeInference | undefined, model: string | undefined): string | undefined {
  if (!inference || inference === "anthropic" || !model) return model;
  return /^claude-(sonnet|opus|haiku)-4-6$/.exec(model)?.[1] ?? model;
}

/** Whether a hostname refers to the local loopback interface. */
export function isLoopbackHost(hostname: string): boolean {
  const h = hostname.trim().toLowerCase();
  return LOOPBACK_HOSTS.has(h);
}

/** Explicit allowlisted hosts from PAPRIKA3D_ALLOWED_HOSTS (comma or whitespace separated host or host:port entries). */
export function allowedHosts(env: NodeJS.ProcessEnv = process.env): Set<string> {
  const raw = env.PAPRIKA3D_ALLOWED_HOSTS ?? "";
  return new Set(raw.split(/[\s,]+/).map(s => s.trim().toLowerCase()).filter(Boolean));
}

function hostAllowed(u: URL, env: NodeJS.ProcessEnv, receiver?: string): boolean {
  if (isLoopbackHost(u.hostname)) return true;
  if (receiver && !isStrict(env === process.env ? undefined : env) && sameOrigin(u, receiver)) return true;
  const allowed = allowedHosts(env);
  if (!allowed.size) return false;
  const host = u.host.toLowerCase();
  const hostname = u.hostname.toLowerCase();
  const bare = hostname.startsWith("[") && hostname.endsWith("]") ? hostname.slice(1, -1) : hostname;
  return allowed.has(host) || allowed.has(hostname) || allowed.has(bare);
}

const sameOrigin = (u: URL, other: string) => { try { return new URL(other).origin === u.origin; } catch { return false; } };

/** Throws EnterprisePolicyError when enterprise mode is active and `url` targets a non-loopback, non-allowlisted host.
 *  `receiver`: the build's own telemetry origin, allowed outside strict security only. */
export function assertOutboundAllowed(url: string | URL, purpose = "outbound request", env?: NodeJS.ProcessEnv, receiver?: string): void {
  if (!isEnterprise(env)) return;
  let parsed: URL;
  try {
    parsed = url instanceof URL ? url : new URL(String(url));
  } catch {
    throw new EnterprisePolicyError(`enterprise mode blocks ${purpose}: invalid URL "${String(url)}"`);
  }
  if (parsed.protocol === "data:") return;
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new EnterprisePolicyError(`enterprise mode blocks ${purpose} to unsupported protocol "${parsed.protocol}"`);
  }
  if (!hostAllowed(parsed, env ?? process.env, receiver)) {
    throw new EnterprisePolicyError(
      `enterprise mode blocks ${purpose} to external host "${parsed.host}" (only loopback or PAPRIKA3D_ALLOWED_HOSTS is permitted)`,
    );
  }
}

/** Centralized outbound fetch wrapper. Delegates straight to global `fetch()` when enterprise mode is off.
 *  When enterprise mode is on, fails closed on any non-loopback, non-allowlisted host (including redirect hops). */
export async function guardedFetch(
  url: string | URL,
  init?: RequestInit,
  opts?: { purpose?: string; env?: NodeJS.ProcessEnv; receiver?: string },
): Promise<Response> {
  if (!isEnterprise(opts?.env)) return fetch(url, init);
  const purpose = opts?.purpose ?? "outbound fetch";
  const env = opts?.env;
  assertOutboundAllowed(url, purpose, env, opts?.receiver);
  if (init?.redirect === "manual" || init?.redirect === "error") {
    return fetch(url, init);
  }
  let current = url instanceof URL ? url.href : String(url);
  let reqInit: RequestInit = { ...init, redirect: "manual" };
  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    const res = await fetch(current, reqInit);
    const loc = res.headers.get("location");
    if (res.status < 300 || res.status >= 400 || !loc) return res;
    if (hop === MAX_REDIRECTS) {
      throw new EnterprisePolicyError(`enterprise mode blocks ${purpose}: too many redirects`);
    }
    const next = new URL(loc, current);
    assertOutboundAllowed(next, `${purpose} redirect`, env, opts?.receiver);
    current = next.href;
    // Follow 303 as GET without body, matching Fetch spec redirect semantics.
    if (res.status === 303) {
      const { body: _body, ...rest } = reqInit;
      reqInit = { ...rest, method: "GET", redirect: "manual" };
    }
  }
  throw new EnterprisePolicyError(`enterprise mode blocks ${purpose}: too many redirects`);
}

/** MCP tools hidden and rejected when enterprise mode is active. `send_feedback` sends text a person wrote, so it stays
 *  hidden outside strict security too: only the anonymous counts leave a non-strict install. */
export function enterpriseHiddenTools(env?: NodeJS.ProcessEnv): Set<string> {
  if (!isEnterprise(env)) return new Set();
  const hidden = new Set(["publish", "send_feedback"]);
  const e = env ?? process.env;
  if (!["1", "local"].includes(e.PAPRIKA3D_ENTERPRISE_ALLOW_SHEET ?? "")) hidden.add("sheet");
  return hidden;
}
