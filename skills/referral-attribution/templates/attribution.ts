import type { StorageAdapter, TelemetryClient } from "../../game-telemetry/templates/telemetry.ts";

const TAGS = ["utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "ref"] as const;
type Tags = Partial<Record<(typeof TAGS)[number], string>>;
type Channel = "web_link" | "app_link" | "play_install_referrer";

function readTags(query: URLSearchParams): Tags {
  const tags: Tags = {};
  for (const key of TAGS) {
    const [value, duplicate] = query.getAll(key);
    if (duplicate === undefined && value && /^[A-Za-z0-9_-]{1,80}$/.test(value))
      tags[key] = key === "ref" ? value : value.toLowerCase();
  }
  return tags;
}

export function createAttribution(options: {
  telemetry: Pick<TelemetryClient, "getInstallId" | "track">;
  storage: StorageAdapter;
  link: string;
  hasConsent: () => boolean;
  storagePrefix?: string;
}) {
  const { telemetry, storage, hasConsent } = options;
  const link = new URL(options.link);
  if (link.protocol !== "https:" || link.username || link.password || link.search || link.hash)
    throw new Error("Attribution requires a fixed HTTPS landing URL");
  const playerId = telemetry.getInstallId();
  if (!playerId) throw new Error("Initialize game telemetry before attribution");
  const prefix = `${options.storagePrefix ?? "paprika_attribution_v1"}:${playerId}`;
  const seen = new Set<string>();
  let pending: Promise<unknown> = Promise.resolve();

  function capture(channel: Channel, load: () => Tags | undefined | Promise<Tags | undefined>) {
    const operation = pending.then(async () => {
      if (!hasConsent()) return null;
      const playKey = `${prefix}:play`;
      if (channel === "play_install_referrer" && await storage.getItem(playKey)) return null;
      if (!hasConsent()) return null;
      const tags = await load();
      if (!tags || Object.keys(tags).length === 0) return null;
      const signature = JSON.stringify([channel, tags]);
      if (seen.has(signature)) return null;
      const firstKey = `${prefix}:first`;
      const isFirstTouch = !await storage.getItem(firstKey);
      if (!hasConsent()) return null;
      const { ref, ...campaign } = tags;
      const event = telemetry.track("attribution_touch", {
        ...campaign, ...(ref ? { referral_code: ref } : {}), attribution_channel: channel, is_first_touch: isFirstTouch,
      });
      if (event) {
        seen.add(signature);
        if (isFirstTouch) await storage.setItem(firstKey, "1");
        if (channel === "play_install_referrer") await storage.setItem(playKey, "1");
      }
      return event;
    });
    pending = operation.catch(() => {});
    return operation;
  }

  return {
    captureLink(raw: string, channel: "web_link" | "app_link") {
      return capture(channel, () => {
        if (raw.length > 4096) return;
        let url: URL;
        try { url = new URL(raw); } catch { return; }
        if (url.protocol !== "https:" || url.origin !== link.origin || url.pathname !== link.pathname || url.username || url.password) return;
        return readTags(url.searchParams);
      });
    },
    capturePlayInstall(read: () => Promise<string | null>) {
      return capture("play_install_referrer", async () => {
        const referrer = await read();
        if (referrer && referrer.length <= 4096) return readTags(new URLSearchParams(referrer));
      });
    },
  };
}

interface CapacitorLinks {
  getLaunchUrl(): Promise<{ url: string } | undefined>;
  addListener(event: "appUrlOpen", listener: (event: { url: string }) => void): Promise<{ remove(): Promise<void> }>;
}

export async function listenForAppLinks(
  app: CapacitorLinks,
  attribution: ReturnType<typeof createAttribution>,
  onError: () => void,
): Promise<() => Promise<void>> {
  const listener = ({ url }: { url: string }) => {
    void attribution.captureLink(url, "app_link").catch(() => onError());
  };
  const subscription = await app.addListener("appUrlOpen", listener);
  try {
    const launch = await app.getLaunchUrl();
    if (launch) await attribution.captureLink(launch.url, "app_link");
    return () => subscription.remove();
  } catch (error) {
    await subscription.remove();
    throw error;
  }
}
