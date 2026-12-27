// Fast-start MCP stdio transport: serves initialize, tools/list, prompts/*, and resources/*
// with minimal imports, and lazily loads src/server.ts on the first tools/call.
import { COMPACT, getPrompt, INSTRUCTIONS, listed, MAKE, mime, shown, SKILL_URI, skillFiles, skillResource } from "./mcp-meta.ts";
import { installed } from "./telemetry.ts";
import { startUsage } from "./usage-consent.ts";

const log = (s: string) => console.error(`paprika3d: ${s}`);

/** Splits a byte stream into newline-delimited lines (MCP stdio framing). */
async function* lines(stream: AsyncIterable<Uint8Array>): AsyncGenerator<string> {
  const dec = new TextDecoder();
  let buf = "";
  for await (const chunk of stream) {
    buf += dec.decode(chunk, { stream: true });
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      yield buf.slice(0, nl);
      buf = buf.slice(nl + 1);
    }
  }
  if (buf) yield buf;
}

/** Serves MCP on stdin/stdout until stdin closes, then closes the game and its Chrome. */
export async function serve(): Promise<void> {
  const inFlight = new Map<unknown, { cancelled: boolean; abort?: () => void }>();
  const send = (msg: unknown) => { process.stdout.write(JSON.stringify(msg) + "\n"); };
  const emitListChanged = () => send({ jsonrpc: "2.0", method: "notifications/tools/list_changed" });

  let client = "unknown";
  let usage: ReturnType<typeof startUsage> | undefined;
  let runtimePromise: Promise<typeof import("./server.ts")> | undefined;
  const loadRuntime = () => runtimePromise ??= import("./server.ts").then(rt => {
    rt.setSession({ client, usage, listChanged: emitListChanged, shown });
    return rt;
  });

  // once: a signal and stdin's end can both ask, and a request read after the first takes no new work
  let stopping: Promise<never> | undefined;
  const stop = () => stopping ??= (async () => {
    if (runtimePromise) {
      const rt = await runtimePromise;
      await rt.stopRuntime();
    }
    return process.exit(0);
  })();
  process.on("SIGTERM", stop);
  process.on("SIGINT", stop);

  // Reap Chromes left by an earlier killed server when this server sits idle (active opens reap via launchChrome).
  setTimeout(() => {
    if (!stopping && !runtimePromise) void loadRuntime().then(rt => rt.reapChromes()).catch(() => {});
  }, 2_000).unref();

  for await (const line of lines(process.stdin)) {
    if (stopping) break;
    if (!line.trim()) continue;
    let msg: any;
    try { msg = JSON.parse(line); }
    catch { send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } }); continue; }
    // A notification (notifications/initialized, cancelled) gets no reply; nor does a response, as the server sends no requests.
    if (msg?.method === "notifications/cancelled") { const r = inFlight.get(msg.params?.requestId); if (r) { r.cancelled = true; r.abort?.(); } }
    if (msg?.id === undefined || msg.id === null || typeof msg.method !== "string") continue;

    const method: string = msg.method;
    const params = msg.params;
    const token = params?._meta?.progressToken;
    const ctx = {
      cancelled: false,
      progress: token === undefined ? undefined : (progress: number, total: number, message: string) =>
        send({ jsonrpc: "2.0", method: "notifications/progress", params: { progressToken: token, progress, total, message } }),
    };
    inFlight.set(msg.id, ctx);

    const run = async () => {
      switch (method) {
        case "initialize":
          client = [params?.clientInfo?.name, params?.clientInfo?.version].filter(Boolean).join("/") || client;
          void installed(client);
          usage ??= startUsage(client);
          if (runtimePromise) (await runtimePromise).setSession({ client, usage, listChanged: emitListChanged, shown });
          return { protocolVersion: params?.protocolVersion ?? "2025-06-18", capabilities: { tools: COMPACT ? { listChanged: true } : {}, prompts: {}, resources: {} }, serverInfo: { name: "paprika3d", title: "paprika3d", version: process.env.PAPRIKA3D_VERSION ?? "0.0.0-src" }, instructions: INSTRUCTIONS };
        case "ping":
          return {};
        case "tools/list":
          void usage?.listed();
          return { tools: listed() };
        case "prompts/list":
          return { prompts: [MAKE] };
        case "prompts/get":
          return getPrompt(params);
        case "resources/list":
          return { resources: skillFiles().map(f => ({ uri: SKILL_URI + f, name: f, mimeType: mime(f) })) };
        case "resources/templates/list":
          return { resourceTemplates: [] };
        case "resources/read":
          return skillResource(params?.uri);
        case "tools/call": {
          const rt = await loadRuntime();
          rt.setSession({ client, usage, listChanged: emitListChanged, shown });
          return rt.runMcpToolCall(ctx, params, line, send, msg.id);
        }
        default:
          throw { code: -32601, message: `method not found: ${method}` };
      }
    };

    run().finally(() => inFlight.delete(msg.id)).then(
      (result) => {
        if (method !== "tools/call") send({ jsonrpc: "2.0", id: msg.id, result });
      },
      (err) => {
        if (method === "tools/call") return; // runMcpToolCall already sends error and counts usage
        if (!err?.code) log(`${method}: ${err?.stack ?? err}`);
        send({ jsonrpc: "2.0", id: msg.id, error: err?.code ? err : { code: -32603, message: String(err?.message ?? err) } });
      },
    );
  }
  await stop();
}
