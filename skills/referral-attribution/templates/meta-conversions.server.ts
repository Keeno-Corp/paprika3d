interface MetaConfig {
  datasetId: string;
  accessToken: string;
  graphVersion: string;
  sourceUrl: string;
  testEventCode?: string;
}

type VerifiedWebConversion = {
  playerId: string;
  eventId: string;
  occurredAtMs: number;
  advertisingConsent: boolean;
  fbc?: string;
} & ({ kind: "onboarding_complete" } | { kind: "purchase_completed"; value: number; currency: string });

type Result =
  | { status: "sent" | "skipped" }
  | { status: "rejected" | "retry"; httpStatus?: number };

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;

export function createMetaConversions(config: MetaConfig, fetchImpl: typeof fetch = globalThis.fetch) {
  const { accessToken, datasetId, graphVersion, testEventCode } = config;
  const page = new URL(config.sourceUrl);
  if (!/^\d+$/.test(datasetId) || !/^v\d+\.\d+$/.test(graphVersion) || !accessToken.trim()
    || page.protocol !== "https:" || page.username || page.password || page.search || page.hash)
    throw new Error("Invalid server configuration for Meta Conversions API");
  const endpoint = `https://graph.facebook.com/${graphVersion}/${datasetId}/events`;

  return async function sendVerifiedWebConversion(event: VerifiedWebConversion, nowMs = Date.now()): Promise<Result> {
    if (event.advertisingConsent !== true) return { status: "skipped" };
    if (!UUID.test(event.playerId) || !UUID.test(event.eventId) || !Number.isSafeInteger(event.occurredAtMs)
      || event.occurredAtMs <= 0 || event.occurredAtMs > nowMs || nowMs - event.occurredAtMs > 7 * 86_400_000)
      return { status: "rejected" };
    if (event.kind !== "onboarding_complete" && event.kind !== "purchase_completed") return { status: "rejected" };
    const purchase = event.kind === "purchase_completed";
    if (purchase && (!Number.isFinite(event.value) || event.value < 0 || !/^[A-Z]{3}$/.test(event.currency)))
      return { status: "rejected" };
    const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(event.playerId.toLowerCase()));
    const externalId = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("");
    const fbc = event.fbc && /^fb\.\d{1,2}\.\d{13}\.[A-Za-z0-9_-]{1,512}$/.test(event.fbc) ? event.fbc : undefined;
    const payload = {
      data: [{
        event_name: purchase ? "Purchase" : "OnboardingComplete",
        event_id: event.eventId,
        event_time: Math.floor(event.occurredAtMs / 1000),
        action_source: "website",
        event_source_url: page.href,
        user_data: { external_id: [externalId], ...(fbc ? { fbc } : {}) },
        ...(purchase ? { custom_data: { value: event.value, currency: event.currency } } : {}),
      }],
      ...(testEventCode ? { test_event_code: testEventCode } : {}),
    };

    try {
      const response = await fetchImpl(endpoint, {
        method: "POST",
        headers: { "content-type": "application/json", authorization: `Bearer ${accessToken}` },
        body: JSON.stringify(payload),
        redirect: "error",
        signal: AbortSignal.timeout(10_000),
      });
      if (!response.ok) {
        await response.body?.cancel();
        const retryable = response.status === 408 || response.status === 429 || response.status >= 500;
        return { status: retryable ? "retry" : "rejected", httpStatus: response.status };
      }
      const body = await response.json() as { events_received?: unknown } | null;
      return body?.events_received === 1 ? { status: "sent" } : { status: "retry", httpStatus: response.status };
    } catch {
      return { status: "retry" };
    }
  };
}
