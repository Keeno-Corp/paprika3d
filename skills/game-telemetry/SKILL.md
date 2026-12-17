---
name: game-telemetry
description: "Build a granular game telemetry and event hook suite, measured onboarding funnel, tested data pipeline (D1-D90 retention, CVR, ARPU/ARPPU), and live-feedback agent hillclimbing loop for three.js and React/TypeScript/Capacitor games."
license: MIT
compatibility: >-
  Zero-dependency TypeScript modules that run in plain browser ES modules, Vite, three.js / WebGL / WebGPU games, and
  React + TypeScript + Capacitor iOS/Android App Store builds. Works standalone or with paprika3d's open, interact,
  eval and test tools.
metadata:
  author: paprika3d
  based-on: "Original paprika3d game telemetry, onboarding funnel and live hillclimbing kit (MIT)"
---

# Game Telemetry, Onboarding Funnel, and Live Hillclimbing

Build a schema-validated event hook suite, a fully measured onboarding funnel, a durable and frequently tested data pipeline, and a closed-loop live feedback system so an ongoing agent can hillclimb against CVR, retention (D1/D3/D7/D30/D60/D90), and monetization (ARPU/ARPPU/LTV) across both **three.js** and **React + TypeScript + Capacitor** games.

Outside Claude Code (an `npx skills add` install where `${CLAUDE_PLUGIN_ROOT}` is not set), resolve `references/` and `templates/` from this skill's folder. If `open` and `test` are not among your tools and you are testing a three.js page, the paprika3d MCP server runs as `npx -y paprika3d serve` (stdio).

For a human-readable overview, set up the [PostHog dashboard](references/posthog-dashboard.md). Re-run its sync after adding a surface or experiment, or changing the dashboard's event or metric definitions.

## Workflow: build in this order

1. **Copy the core templates into the project** (zero external runtime dependencies):
   - `templates/telemetry.ts`: typed event envelope, runtime schema and PII validator, durable offline queue, batched transport with exponential backoff + jitter, `sendBeacon` / `keepalive` exit flush, built-in PostHog `/batch/` transport (`createPostHogTransport`), optional HTTP/R2 mirror fan-out (`createMultiTransport`), and `TestTransport`.
   - `templates/onboarding-funnel.ts`: ordered onboarding funnel state machine with strict step invariants, per-step timing, retry/skip/abandon tracking, and activation (`first_core_loop_*`) hooks.
   - `templates/experiments.ts`: deterministic hash bucketing (`install_id` + `experiment_id`), sticky assignment, remote config override, and once-per-exposure `experiment_exposure` logging.
   - `templates/hillclimb.ts`: `GoalSpec` and `MetricSnapshot` schemas, Sample Ratio Mismatch (SRM) chi-square gate, data-quality gate, two-proportion z-test and Welch t-test evaluator, guardrail checks, and `PROMOTE` / `ROLLBACK` / `KEEP_RUNNING` verdicts.
   - `templates/early-signal.ts`: Day-0 go/no-go hooks (`captureAttribution`, `SessionHookTracker` for 1m/5m/15m/30m playtime survival, instant-retry rate, `player_stuck`, `rage_quit_suspected`, `trackMicroSurvey`, `trackStoreRatingPrompt`, `trackShareEvent`, `trackSessionEntrySource`, and server `VerifiedRevenueEvent` schema).
   - `templates/scorecard.ts`: preset-free human decision scorecard (`buildDecisionScorecard`, `formatScorecardMarkdown`) that reports observed Day-0, retention, virality, and net revenue metrics alongside optional human-supplied criteria (no hardcoded kill thresholds or genre presets).
   - `templates/tunables.ts`: bounded, schema-validated agent-tunable parameter registry (`TunableRegistry` across `onboarding`, `core_loop`, `difficulty`, `economy`, `monetization`, `ads`, `reengagement`, and `social` surfaces) taking each game's own parameter definitions and hard safety bounds, with `applyExperimentArm`, `emitSnapshotOnce`, and `toAgentManifest()`.
   - `templates/react-capacitor.tsx`: React context/hooks (`TelemetryProvider`, `useTelemetry`, `useOnboardingFunnel`, `useExperiment`, `useScreenView`) plus Capacitor App, Network, and Preferences adapters for iOS and Android App Store builds.
   - `templates/pipeline.test.ts`: automated unit and pipeline integrity suite to run on every commit and in CI.
2. **Define the game's event catalog and onboarding steps first** (`references/event-taxonomy.md`, `references/onboarding-funnel.md`):
   - Lock down the ordered `ONBOARDING_STEPS` array with a `funnel_version` string before writing UI or gameplay hooks.
   - Map every retention, progression, paywall, IAP/subscription, ad, economy, and error hook to its exact payload fields.
   - Keep `install_id` and `cohort_day_utc` (`YYYY-MM-DD`) immutable from first launch so D1/D3/D7/D30/D60/D90 retention cohorts never drift.
3. **Wire player identity, platform lifecycle and privacy gates**:
   - For shared identity with accounts or monetization, initialize the `player-identity` skill and pass its instance as `TelemetryConfig.identity` before boot. Adopt any existing telemetry install ID; see `references/pipeline-and-testing.md`.
   - **Three.js / web games**: initialize `TelemetryClient` at boot, hook `visibilitychange` + `pagehide` for exit flush, and expose a read-only `telemetry` summary in `window.__game.observe()` (queued, sent, failed, lastEvent, funnelStep, onboardingComplete) without altering game determinism. Read timestamps through the page's clock (`Date.now` / `performance.now`) so paprika3d's paused, seeded clock keeps `interact` and `test` replays deterministic.
   - **React + TypeScript + Capacitor (iOS / Android App Store)**: wrap the root app in `TelemetryProvider` with the Capacitor storage (`@capacitor/preferences`) and lifecycle (`@capacitor/app` `appStateChange`, `@capacitor/network`) adapters. Gate advertising/cross-app attribution behind ATT `consent_state`, tag TestFlight/Xcode receipts with `is_sandbox: true`, and never put PII (email, phone, name, raw IP, IDFA without ATT) in any event payload.
4. **Test the data pipeline frequently** (`references/pipeline-and-testing.md`):
   - Copy `templates/pipeline.test.ts` into the project's test suite and run it on every PR and nightly CI job.
   - Verify end-to-end funnel firing in the running game:
     - In a **three.js** game, drive the full onboarding flow from frame 0 through `onboarding_complete` and `first_core_loop_complete` with `open` and `interact`, inspect captured events via `eval` or `window.__game.observe().telemetry`, and save the play with `interact`'s `save` so `test` and the after-edit hook catch broken telemetry hooks on every edit.
     - In a **React + Capacitor** game, run a Playwright or Vitest + Testing Library funnel test that walks every onboarding step, triggers paywall/purchase hooks against `TestTransport`, simulates offline reload recovery, and asserts zero schema errors.
   - Add warehouse SQL views and daily canary queries (`references/metrics-sql.md`) to catch silent volume drops, duplicate spikes, broken funnel ordering, or missing `cohort_day_utc` in production.
5. **Connect the go/no-go scorecard and live-feedback agent hillclimbing loop** (`references/go-no-go-scorecard.md`, `references/tunable-surfaces.md`, `references/hillclimbing-loop.md`):
   - Define `goals.json` with one primary metric (for example `onboarding_cvr`, `paywall_cvr`, `d1_retention`, `arpu_d7`), minimum sample size `minSamplePerArm`, cohort maturity window `minCohortMaturityDays`, and non-negotiable guardrails (retention floor, error rate ceiling, FPS floor).
   - Wire `TunableRegistry` (`templates/tunables.ts`) with the game's own real tunable definitions and hard safety bounds (no preset defaults), and export `experiments/tunables-manifest.json`.
   - Generate the factual scorecard (`buildDecisionScorecard(metrics, humanCriteria?)` in `templates/scorecard.ts`) for human go/no-go review (all kill criteria are decided by a human given live data), ship one bounded `TunablePatch` behind `experiments.getVariant(...)`, verify telemetry tests pass for both `control` and `treatment`, wait for `minSamplePerArm` and `minCohortMaturityDays`, run `evaluateExperiment(snapshot, goal)`, and `PROMOTE` or `ROLLBACK` into `experiments/LOG.md`.

## Non-negotiable pipeline rules

- **Every event carries the full envelope**: `event_id` (unique UUID for idempotent ingest deduplication), `event_name` (`snake_case`), `schema_version`, `ts_utc` (ISO-8601), `install_id`, `cohort_day_utc`, `days_since_install`, `session_id`, `session_number`, `seq` (strictly monotonic per session), `platform`, `app_version`, `funnel_version`, `consent_state`, and `experiments` (active variant map).
- **Validate at emit, never corrupt the warehouse**: reject malformed event names (must match `^[a-z][a-z0-9_]{1,63}$`), `NaN`/`Infinity`, oversized payloads (> 16 KB), and PII keys (`email`, `phone`, `password`, `token`, `secret`, `idfa`, `ssn`, `credit_card`). Throw in dev/test (`strict: true`); drop the invalid event and increment `schemaErrors` in production (`strict: false`).
- **Never emit per-frame 60 fps events**: aggregate gameplay counters (actions, hits, retries, FPS percentiles) per run, level, or 30 s heartbeat.
- **Separate retryable from permanent errors**: retry 429/5xx/network failures with exponential backoff + jitter; dead-letter 4xx schema rejections immediately so bad payloads never stall the queue.
- **No silent hillclimbing**: an agent never promotes a variant when `evaluateExperiment` returns `BLOCKED_DATA_QUALITY`, `BLOCKED_SRM`, `KEEP_RUNNING`, or when any guardrail fails.

## Reference index

- `references/event-taxonomy.md` - Complete event catalog for retention, onboarding, gameplay, paywall/IAP/ads, virtual economy, experiments, and technical health.
- `references/onboarding-funnel.md` - Step-by-step onboarding funnel design, state machine invariants, activation boundary, and drop-off diagnostics.
- `references/pipeline-and-testing.md` - Durable offline queue, transport adapters (PostHog, Amplitude, Cloudflare Worker, BigQuery/ClickHouse), unit/E2E testing matrix, and CI/production canary checks.
- `references/metrics-sql.md` - Production SQL queries for D1/D3/D7/D30/D60/D90 retention, onboarding and paywall CVR, ARPU/ARPPU/LTV, and data-quality alerts.
- `references/hillclimbing-loop.md` - Closed-loop agent optimization protocol: `goals.json`, live `MetricSnapshot` contract, SRM and guardrail gates, hypothesis log, and promote/rollback procedure.
- `references/go-no-go-scorecard.md` - Early prototype signal (CPI/ROAS attribution, Day-0 survival curves, instant retry, stuck/rage-quit, micro-surveys, virality, verified net revenue) and preset-free human decision scorecard.
- `references/tunable-surfaces.md` - Eight game-defined agent-tunable parameter surface categories, safety validation, manifest export, and data-to-tuning loop.
