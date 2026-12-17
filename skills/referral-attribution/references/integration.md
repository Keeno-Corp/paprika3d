# Referral attribution and early Meta ads

## Links and telemetry

Use an owned HTTPS route such as `https://game.example/play?utm_source=community&utm_medium=share&utm_campaign=launch&ref=Ab12_x`. Generate an opaque `ref` code on your backend; don't put player IDs, email, invite secrets or free-form labels in links. The collector accepts only single, 1–80 character ASCII slugs (letters, digits, underscores and hyphens); UTM slugs are lowercased and referral codes stay case-sensitive. Only the exact configured origin and path are accepted. Paths, full URLs, fragments, click IDs (`fbclid`, etc.), and unrecognized query parameters are not emitted. These are self-reported attribution hints, not proof of referral eligibility, reward entitlement or paid acquisition.

Initialize the existing telemetry client with `identity`, using the same game storage as before (including the [legacy install ID migration](../../player-identity/references/integration.md) if needed). Set telemetry's consent state from your consent manager. Copy the attribution template and adjust its type import if you colocate the files.

```ts
await telemetry.init();
const attribution = createAttribution({
  telemetry, storage, link: "https://game.example/play",
  hasConsent: () => consent.analyticsGranted(),
});
// three.js/web: once at bootstrap, before your router strips the query.
await attribution.captureLink(window.location.href, "web_link");
```

One collector per telemetry session serializes touches. `attribution_touch` contains normalized campaign fields, optional `referral_code`, `attribution_channel`, and `is_first_touch` for the first tagged, consented touch observed by this install. Identical channel/tag combinations are suppressed within a collector; an accepted Play touch is suppressed across launches. First-touch markers are not an exactly-once guarantee across concurrent tabs, storage clears, or crashes. Don't rewrite `app_install`, whose timing can precede a link, consent, or the store response. Use the existing queue and event IDs; join `attribution_touch` to lifecycle and conversion rows on `install_id` in PostHog and the R2 mirror. Keep unattributed installs in the denominator; use reported campaign tags for directional analysis, not billing. Include attribution storage in your data-deletion path.

## React/TypeScript + Capacitor

Configure [App Links / Universal Links](https://capacitorjs.com/docs/guides/deep-links) for the owned HTTPS route and install the matching major version of `@capacitor/app`. Once telemetry and consent are initialized:

```ts
const remove = await listenForAppLinks(App, attribution, incrementLocalLinkErrorCounter);
// On teardown, await remove(). Never log a URL or the underlying error.
if (Capacitor.getPlatform() === "android") {
  await attribution.capturePlayInstall(async () => (await InstallReferrer.read()).referrer);
}
```

For Android, `InstallReferrer.read(): Promise<{ referrer: string | null }>` is a game-owned native bridge, **not a built-in Capacitor plugin**. [Use the Play Install Referrer library](https://developer.android.com/google/play/installreferrer/library): connect to Google Play, read `installReferrer` only on `OK`, and end the connection on every terminal path. Resolve null for unsupported/non-Play installs and handle disconnections as retriable. Don't block gameplay on it; use a bounded timeout/retry and pass only the decoded outer `referrer` parameter query (not a Play URL) to the collector. When routing to Google Play, URL-encode the full inner attribution query as the listing URL's `referrer` value. A link opening an already installed app isn't an install referrer. An App Store redirect doesn't preserve these tags across install.

## Meta web conversion forwarding

Copy the server template into a private Worker or server job; never import it from a game or expose an open forwarding endpoint. After persisting a **backend-verified** web conversion (authoritative game progress or verified production receipt; not raw game telemetry), queue a job populated from the canonical event and your consent store:

- Map `install_id` to `playerId`, `event_id` to `eventId`, and the trusted occurrence time to `occurredAtMs`. For a verified purchase, pass the major currency unit (`price_micros / 1_000_000`) and ISO currency. Exclude sandbox purchases.
- Require advertising consent at collection **and** send time; this is separate from analytics consent. Pass an optional consented web `_fbc` from your advertising integration, never from PostHog/R2. The sender hashes the install UUID for `external_id` and does not send account IDs or raw telemetry. Hashing does not make the identifier anonymous or guarantee Meta matching.
- Construct `createMetaConversions` from server env/bindings (`META_DATASET_ID`, `META_ACCESS_TOKEN`, `META_GRAPH_VERSION`, `META_SOURCE_URL`; optional `META_TEST_EVENT_CODE` for test data). Pin a supported Graph API version. Use a fixed HTTPS source URL without query/fragment. Do not log tokens, URLs with tracking parameters, payloads or response bodies.
- Use a durable job key of `event_id`, retry boundedly on `retry` with backoff, and record sanitized counts for sent/rejected/skipped. Never change the event ID on retry. If a web Pixel is already installed, coordinate the same Meta event name and ID for deduplication. Meta delivery must not delay or gate PostHog/R2 ingestion.

This sender is web-only. Native ads need the app-specific Meta SDK/API configured for the game and the applicable consent/ATT state; don't report native events as website conversions. For iOS use [Apple AdAttributionKit](https://developer.apple.com/documentation/adattributionkit) / SKAdNetwork partner reporting: configure supported campaign reporting in the ad network, verify signed postbacks per Apple's spec before counting, deduplicate by postback ID, and keep the aggregate campaign readout separate from per-install telemetry. There is no valid `playerId` join for those postbacks. This skill does not deploy a postback receiver or a third-party SDK.

## Verify before rollout

In a clean web profile, follow a tagged and an untagged link; reload, sign in and verify attribution and conversion events share `install_id` in PostHog and R2 even if PostHog's person ID changes. Repeat offline and verify queued events on reconnect. On device, verify cold/warm app links, a fresh Play install from a tagged listing URL, an untagged or unsupported install, and both consent states. In Meta Events Manager Test Events, verify receipt with a test event code and optional Pixel deduplication. The repo tests mock transports and native APIs; these live checks require your game's infrastructure.
