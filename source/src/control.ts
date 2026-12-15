// The client half of the MCP server's control socket (server.ts answers it): what the after-edit hook and the CLI use
// to ask the running server for a check. Kept apart from server.ts so the hook can ask without loading puppeteer.
import { readState } from "./state.ts";

/** The Claude Code edit that triggered a check, when the hook ran it. */
export interface Edit { ref: string; file: string; time: string; session: string }

/** What a check returns to the CLI: counts, whether the failing set changed, and the runner text; when asked with
    `faults`, the Lighting and Surfaces lines on the reloaded page against the last look's (or the last recheck's) at the
    same frame: closed, opened and all open now (left out when the page drew nothing to check). */
export type CheckReply = { passed: number; failed: number; changed: boolean; text: string; /** the `Drawn on:` line, which only the CLI's plain report prints */ drew?: string; faults?: { closed: string[]; opened: string[]; open: string[] }; cancelled?: boolean };

export type AskServerResult =
  | { kind: "ok"; reply: CheckReply }
  | { kind: "cancelled" }
  | { kind: "gone" }
  | { kind: "refused" | "timeout" | "error"; status?: number; message?: string };

const DEFAULT_CONTROL_TIMEOUT_MS = 150_000;
function controlTimeoutMs(): number {
  const raw = Number(process.env.PAPRIKA3D_CONTROL_TIMEOUT_MS);
  return Number.isFinite(raw) && raw > 0 ? raw : DEFAULT_CONTROL_TIMEOUT_MS;
}
function isTimeoutError(e: unknown): boolean {
  const err = e as { name?: unknown; code?: unknown } | null;
  return err?.name === "TimeoutError" || err?.name === "AbortError" || err?.code === "ABORT_ERR";
}

/** Asks the server named in the project's state.json to run a check (of the saved checks in game-tests.json with
    `tests`, and a recheck of the fault lines with `faults`) on its game named `game` ("main" when left out). Returns
    a tagged result distinguishing a live answer, cancellation, a dead socket, refusal (403/409), timeout, and error. */
export async function askServer(dir: string, body: { game?: string; edit?: Edit; ci?: boolean; tests?: boolean; faults?: boolean }, s = readState(dir).server): Promise<AskServerResult> {
  if (!s) return { kind: "gone" }; // `s`: the caller's already-read state.server, so state.json is parsed once per run
  const timeoutMs = controlTimeoutMs();
  const timeoutMsg = `control socket timed out after ${timeoutMs >= 1000 ? `${Math.round(timeoutMs / 1000)} s` : `${timeoutMs} ms`}`;
  let res: Response;
  try { res = await fetch(`http://127.0.0.1:${s.port}/check`, { method: "POST", body: JSON.stringify({ token: s.token, ...body }), signal: AbortSignal.timeout(timeoutMs) }); }
  catch (e) {
    if (isTimeoutError(e)) return { kind: "timeout", message: timeoutMsg };
    return { kind: "gone" }; // nobody listens: the server is gone
  }
  if (res.status === 403 || res.status === 409) {
    const text = await res.text().catch(() => "");
    return { kind: "refused", status: res.status, message: text.trim() || undefined };
  }
  if (!res.ok) {
    let raw = "";
    try { raw = await res.text(); } catch (e) { if (isTimeoutError(e)) return { kind: "timeout", message: timeoutMsg }; }
    let message: string | undefined;
    try {
      const parsed = JSON.parse(raw) as { error?: unknown };
      if (typeof parsed?.error === "string" && parsed.error) message = parsed.error;
    } catch {}
    return { kind: "error", status: res.status, message: message ?? (raw.trim() || `HTTP ${res.status}`) };
  }
  let data: unknown;
  try { data = await res.json(); }
  catch (e) {
    if (isTimeoutError(e)) return { kind: "timeout", message: timeoutMsg };
    return { kind: "error", status: res.status, message: `malformed JSON from control socket: ${(e as Error).message}` };
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    return { kind: "error", status: res.status, message: "malformed reply from control socket" };
  }
  const reply = data as CheckReply;
  if (reply.cancelled === true) return { kind: "cancelled" };
  return { kind: "ok", reply };
}
