# Robust Data Pipeline and Frequent Testing

Telemetry that silently drops events, duplicates revenue, or accepts broken schemas destroys retention and ARPU numbers and misleads hillclimbing agents. Build the client and ingest pipeline to be offline-first, idempotent, self-monitoring, and tested on every commit.

## 1. Client Pipeline Architecture (`templates/telemetry.ts`)

1. **Emit-time validation**:
   - Validate `event_name` against `^[a-z][a-z0-9_]{1,63}$`.
   - Recursively scan `props` for PII keys (denylist), `NaN`/`Infinity`, functions/symbols, and serialized byte size > 16 KB.
   - In dev/test (`strict: true`), throw immediately on any violation.
   - In production (`strict: false`), increment `schemaErrors` (readable via `client.getHealth()`), and drop the invalid event.
2. **Durable offline queue**:
   - Persist pending events in `StorageAdapter` (`localStorage` on web, `@capacitor/preferences` or SQLite on iOS/Android).
   - Cap queue size (`maxQueueSize`, default `500`). On overflow, drop the oldest non-critical events first (keep `purchase_completed`, `app_install`, `onboarding_complete` prioritized) and increment `droppedEventsCount`.
   - On next app launch, `init()` hydrates the persisted queue; flush happens once the queue hits `batchSize`, on the 10 s `startAutoFlush` interval, or when you call `client.flush()`.
3. **Batched, idempotent delivery**:
   - Flush when queue reaches `batchSize` (default `20`), every `flushIntervalMs` (default `10_000`), or on background/exit.
   - Each batch carries `{ batch_id, sent_at_utc, events }` where every event has a unique `event_id`.
   - Server ingestion MUST deduplicate on `event_id` (e.g. `INSERT OR IGNORE` / `ON CONFLICT (event_id) DO NOTHING` / `ReplacingMergeTree`). That turns at-least-once client retries into exact counts.
4. **Retry policy**:
   - `2xx`: remove batch from durable queue, reset backoff.
   - `429` or `5xx` or network error: keep batch in queue and retry with exponential backoff (`base * 2^attempt`, capped at `60_000 ms`) plus random jitter (`0.5x..1.5x`).
   - `4xx` (except `408`/`429`): permanent schema/auth rejection; dead-letter/drop batch, increment `failed` (`getHealth().failed`), never spin in an infinite retry loop.
5. **Exit flush**:
   - Web: on `visibilitychange` (`hidden`) and `pagehide`, send queued events with `navigator.sendBeacon` (falling back to `fetch(..., { keepalive: true })`).
   - Capacitor iOS/Android: on `App.addListener("appStateChange", ({ isActive }) => !isActive && client.flush({ urgent: true }))` and `Network.addListener("networkStatusChange", ({ connected }) => connected && client.flush())`.

## 2. Transport Adapters (PostHog Default + Optional R2 Mirror)

`TelemetryTransport` is a single function: `send(batch: EventBatch, opts?: { urgent?: boolean }): Promise<TransportResult>`.

For games using the `player-identity` skill, pass its initialized instance as `identity` to `TelemetryClient`. The client records `playerId` as `install_id` and the current `accountId` as `user_id`. It queues a single PostHog `$identify` link from the guest UUID to the first verified account on that install. Queued events retain their original IDs through retries and account switches. Don't call `identify` separately when using this integration. If telemetry is already deployed, initialize player identity with the same storage and `legacyInstallIdKey: "paprika_telemetry_v1:install_id"` (substitute your custom prefix, if any) before `client.init()`, preserving the cohort and queued events. Telemetry continues to work standalone without an identity instance.

- **PostHog (default primary backend)**: `createPostHogTransport({ apiKey, host })` in `templates/telemetry.ts` posts directly to PostHog `/batch/` (`api_key`, `batch: events.map(e => ({ event: e.event_name, distinct_id: e.user_id ?? e.install_id, timestamp: e.ts_utc, uuid: e.event_id, properties: { ...e.props, ...envelope } }))` so envelope fields always take precedence over `props`). Works with PostHog US (`https://us.i.posthog.com`), EU (`https://eu.i.posthog.com`), or a self-hosted PostHog URL. Passing `uuid: e.event_id` makes retries idempotent in PostHog.
- **Cloudflare Worker -> R2 raw mirror (optional, recommended for >= 90-day raw retention and ClickHouse/BigQuery portability)**: combine `createPostHogTransport(...)` with `createHttpTransport({ endpoint, writeKey })` via `createMultiTransport(posthog, [r2Mirror])`. The default mirror is best-effort. Pass `{ requireMirrors: true }` as the third argument when the raw mirror must also acknowledge each batch: a retryable mirror-only failure retains the queue and resends the same event IDs to both sinks. Deduplicate on event ID, not batch ID. Permanent errors still follow the dead-letter policy, and a sustained outage can fill the client queue. For sustained production delivery, prefer one durable worker ingest that acknowledges after persistent enqueue and retries each sink separately. Never embed PostHog personal API keys or R2 credentials in client bundles; clients only hold the public PostHog project API key (`phc_...`) or a write-only ingest token.
- **Other backends**: `createHttpTransport` adapts cleanly to Amplitude (`/2/httpapi`), Mixpanel, or a custom BigQuery/ClickHouse ingest endpoint.
- **Testing (`TestTransport`)**: in-memory transport in `templates/telemetry.ts` that records every batch, can simulate `503` / `400` / offline failures on demand, and lets tests assert exact event sequences.

## 3. Frequent Testing Matrix

Run these four layers continuously so broken hooks or schema drift never reach production:

In this repo, `bun test ./test/game-data-e2e.test.ts` exercises the shared identity, gameplay, surfaces, referral and mock Meta sender, durable retry, experiment readout and dashboard writes over local HTTP. The mock deduplicates on event ID and does not execute PostHog HogQL or call external services.

| Layer | Frequency | What it verifies |
|---|---|---|
| **1. Unit and pipeline tests** (`templates/pipeline.test.ts`) | Every commit / PR | Envelope fields, PII blocking, `NaN` rejection, unique `event_id`, funnel state machine invariants, offline queue reload recovery, 503 retry + backoff, 400 dead-letter, PostHog batch delivery, SRM and statistical evaluator |
| **2. Game E2E funnel test** (paprika3d `interact` + `test` or Playwright) | Every edit / PR | Real game boots at frame 0, walks every onboarding step to `onboarding_complete` + `first_core_loop_complete`, triggers paywall/purchase mock, asserts exact event order and non-zero durations |
| **3. Staging ingest smoke test** | Every deploy + hourly cron | Sends a synthetic `is_sandbox: true` funnel + purchase batch to the live ingest endpoint, queries the warehouse 60 s later, and asserts exact row count = 1 per `event_id` (proves dedup + end-to-end delivery) |
| **4. Production data-quality canaries** (`references/metrics-sql.md`) | Daily (and hourly for volume) | Alerts on > 30% volume drop, duplicate rate > 0.5%, `schema_errors_count > 0`, missing `cohort_day_utc`, broken funnel step ordering, or SRM `p < 0.001` on active experiments |

## 4. Paprika3d Verification (Three.js Games)

Expose a read-only snapshot in `window.__game.observe()`:

```js
const funnelState = funnel.getState();
telemetry: { ...client.getHealth(), funnelStep: funnelState.currentStepId, onboardingComplete: funnelState.completed },
// { queued, sent, failed, droppedEvents, schemaErrors, retries, lastEvent, eventNames, installId, cohortDayUtc, sessionId, sessionNumber, experiments, funnelStep, onboardingComplete }
```

Then verify in paprika3d:
1. Call `open` on the project.
2. Drive the onboarding flow with `interact` and add `expect`:
   - `expect: { "telemetry.onboardingComplete": true, "telemetry.schemaErrors": 0 }`
   - `save: "onboarding-telemetry"`
3. Run `eval` to inspect your `TestTransport` capture array (in dev/test mode) and verify every `onboarding_step_view` -> `onboarding_step_interact` -> `onboarding_step_complete` pair has monotonic `seq` and `duration_ms > 0`.
4. Run `test` after edits; Claude Code's after-edit hook automatically reruns `onboarding-telemetry` on every change.
