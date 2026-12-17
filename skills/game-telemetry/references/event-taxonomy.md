# Event Taxonomy and Schema

Every event emitted by the game uses one canonical JSON envelope plus a typed `props` object. Keep event names `snake_case` (`^[a-z][a-z0-9_]{1,63}$`) and never rename a shipped event without bumping `schema_version` or aliasing it in the warehouse.

## 1. Canonical Event Envelope

| Field | Type | Purpose |
|---|---|---|
| `event_id` | `string` (UUID) | Globally unique ID for server-side idempotent deduplication |
| `event_name` | `string` | `snake_case` event name from the catalog below |
| `schema_version` | `number` | Integer schema revision (start at `1`) |
| `ts_utc` | `string` | Client UTC ISO-8601 timestamp (`new Date(now()).toISOString()`) |
| `client_ts_ms` | `number` | Epoch ms at emit time (for sub-second step duration ordering) |
| `install_id` | `string` | Persistent anonymous install UUID (the shared `playerId` when identity is configured); never rotated on app update |
| `user_id` | `string \| null` | Verified account ID at capture time when player identity is configured; otherwise set by the game's `identify` call |
| `cohort_day_utc` | `string` | Immutable `YYYY-MM-DD` UTC date of first ever launch (cohort anchor for D1-D90) |
| `days_since_install` | `number` | Whole UTC calendar days between `cohort_day_utc` and `ts_utc` (`0`, `1`, `3`, `7`, `30`, `60`, `90`...) |
| `session_id` | `string` | UUID created during `TelemetryClient.init()` for this app session |
| `session_number` | `number` | Monotonic count of sessions for this `install_id` starting at `1` |
| `seq` | `number` | Strictly monotonic event counter per `session_id` starting at `1` (detects dropped events) |
| `platform` | `"web" \| "ios" \| "android"` | Runtime platform |
| `app_version` | `string` | Semantic version (`1.4.2`) |
| `build_number` | `string` | CI/App Store build number or git short SHA |
| `funnel_version` | `string` | Active onboarding funnel version (`v1`, `v2-short`) |
| `consent_state` | `"unknown" \| "granted" \| "denied"` | Privacy / App Tracking Transparency (ATT) status |
| `experiments` | `Record<string, string>` | Map of active `experiment_id -> variant_id` at emit time |
| `props` | `Record<string, unknown>` | Event-specific typed payload (no PII, no `NaN`/`Infinity`, <= 16 KB serialized) |

## 2. Lifecycle and Retention Events (D1/D3/D7/D30/D60/D90)

| Event | Required `props` | When to fire |
|---|---|---|
| `app_install` | `referrer`, `source`, `campaign`, `locale`, `timezone`, `device_tier` | Once ever per `install_id` on first launch |
| `attribution_touch` | `attribution_channel` (`web_link`, `app_link`, `play_install_referrer`), `is_first_touch`, optional `utm_*` campaign slugs and `referral_code` | Consented tagged link or Play referrer via [referral-attribution](../../referral-attribution/SKILL.md); join on `install_id` without changing `app_install` |
| `app_open` | `is_cold_start`, `launch_source` (`direct`, `push`, `deeplink`, `store`) | Every launch or resume from background |
| `session_start` | `is_first_session`, `session_number` | New `session_id` started in `init()` |
| `session_heartbeat` | `active_ms`, `current_screen`, `in_gameplay` | Every 30 s while foregrounded (never in background) |
| `app_background` | `reason` (optional game-supplied `foreground_ms`, `current_screen`) | On `visibilitychange` hidden or Capacitor `appStateChange` (`isActive: false`) |
| `app_foreground` | `background_ms` (optional game-supplied `current_screen`) | On resume from background |
| `session_end` | `duration_ms`, `active_ms`, `exit_reason` (`background`, `unload`, `timeout`, `crash_recovery`) | On `pagehide`, background flush, or next-launch recovery |

## 3. Onboarding Funnel Events

See `references/onboarding-funnel.md` for full state machine invariants.

| Event | Required `props` | When to fire |
|---|---|---|
| `onboarding_start` | `funnel_version`, `total_steps`, `entry_point` | First entry into onboarding |
| `onboarding_step_view` | `step_index`, `step_id`, `funnel_version`, `time_since_install_ms` | Each onboarding screen/prompt becomes visible |
| `onboarding_step_interact` | `step_index`, `step_id`, `action`, `latency_ms` | First meaningful player input on that step |
| `onboarding_step_complete` | `step_index`, `step_id`, `duration_ms`, `attempt_count`, `skipped` (`false`) | Step completion criteria met |
| `onboarding_step_skip` | `step_index`, `step_id`, `duration_ms`, `reason` | Player explicitly skips a skippable step |
| `onboarding_step_fail` | `step_index`, `step_id`, `reason`, `attempt_count` | Failed attempt or validation error on a step |
| `onboarding_abandon` | `last_completed_step_index`, `current_step_index`, `current_step_id`, `elapsed_ms`, `exit_reason` | Player backgrounds/leaves before `onboarding_complete` |
| `onboarding_complete` | `funnel_version`, `total_duration_ms`, `steps_completed`, `steps_skipped` | Final onboarding step finished (at most once per `install_id` + `funnel_version`) |
| `first_core_loop_start` | `mode`, `time_since_install_ms` | First real gameplay round after or during onboarding |
| `first_core_loop_complete` | `mode`, `outcome` (`win`, `lose`, `quit`), `score`, `duration_ms`, `time_since_install_ms` | First real gameplay round finishes (activation / aha-moment metric) |

## 4. Core Gameplay, Progression, and Engagement

| Event | Required `props` | When to fire |
|---|---|---|
| `level_start` | `level_id`, `level_index`, `attempt_number`, `mode`, `difficulty` | Player begins a level or run |
| `level_complete` | `level_id`, `level_index`, `duration_ms`, `score`, `stars`, `retries_in_run`, `actions_count` | Level or run won |
| `level_fail` | `level_id`, `level_index`, `duration_ms`, `fail_reason`, `progress_pct`, `retries_in_run` | Level or run lost |
| `checkpoint_reached` | `level_id`, `checkpoint_id`, `elapsed_ms` | Mid-level milestone |
| `feature_discovered` | `feature_id`, `entry_point`, `days_since_install` | First time player uses a meta-feature (shop, leaderboard, daily quest, crafting) |
| `daily_return_claim` | `streak_day`, `reward_type`, `reward_amount` | Daily login reward claimed |
| `screen_view` | `screen_name`, `prev_screen` (optional `transition_ms`) | Top-level UI route/modal transition |

## 5. Monetization, CVR, and ARPU / ARPPU

Store all prices in integer minor units (`price_micros` = price * 1,000,000, and `usd_cents_est` for cross-currency ARPU rollups) to avoid floating-point rounding bugs. Always include `is_sandbox` so TestFlight/Xcode/staging receipts are excluded from production revenue queries.

| Event | Required `props` | When to fire |
|---|---|---|
| `paywall_view` | `placement`, `trigger`, `offer_id`, `sku_list`, `variant` | Paywall or starter-pack modal shown |
| `paywall_dismiss` | `placement`, `offer_id`, `view_duration_ms` | Paywall closed without buying |
| `store_open` | `entry_point`, `currency_balances` | In-game shop opened |
| `item_view` | `sku`, `category`, `price_micros`, `currency`, `placement` | Product detail viewed |
| `purchase_initiated` | `sku`, `price_micros`, `currency`, `placement`, `offer_id` | Player taps Buy before StoreKit / Play Billing / Stripe sheet |
| `purchase_completed` | `transaction_id`, `sku`, `price_micros`, `currency`, `usd_cents_est`, `store` (`app_store`, `play_store`, `web`), `is_sandbox`, `placement`, `is_first_purchase` | Verified purchase receipt succeeded |
| `purchase_failed` | `sku`, `reason_code` (`user_cancelled`, `payment_declined`, `store_error`, `receipt_invalid`), `placement` | Purchase did not complete |
| `purchase_restored` | `sku_list`, `store`, `is_sandbox` | App Store "Restore Purchases" succeeded |
| `subscription_event` | `action` (`started`, `renewed`, `cancelled`, `expired`, `trial_started`, `trial_converted`), `sku`, `period`, `usd_cents_est`, `is_sandbox` | Subscription lifecycle transition (prefer server webhook + client correlation via `install_id`/`user_id`) |
| `ad_opportunity` | `ad_format` (`rewarded`, `interstitial`, `banner`), `placement`, `ready` | Ad placement reached (measures fill rate) |
| `ad_impression` | `ad_format`, `placement`, `network`, `ecpm_micros` | Ad actually displayed |
| `ad_reward_granted` | `placement`, `reward_type`, `reward_amount` | Rewarded video completed and credited |
| `currency_earned` | `currency_type`, `amount`, `source`, `balance_after` | Soft or hard currency faucet |
| `currency_spent` | `currency_type`, `amount`, `sink`, `item_id`, `balance_after` | Soft or hard currency sink |

## 6. Experiments and Technical Health

| Event | Required `props` | When to fire |
|---|---|---|
| `experiment_exposure` | `experiment_id`, `variant_id`, `assignment_source` (`local_hash`, `remote_config`, `override`), `bucket` | Once per session when player reaches the experiment's decision point |
| `client_error` | `error_type`, `message` (truncated <= 240 chars, scrubbed of PII), `screen`, `fatal` | Uncaught JS error, unhandled promise rejection, WebGL context loss, or Capacitor plugin failure (rate-limited to <= 10/session) |
| `perf_sample` | `fps_p50`, `fps_p10`, `load_ms`, `memory_mb`, `renderer` (`webgl2`, `webgpu`, `canvas2d`, `dom`), `draw_calls` | Once after first playable frame and every 60 s during active gameplay |
| `telemetry_health` | `dropped_events_count`, `schema_errors_count`, `retry_count`, `queue_depth` | Optional summary event if the game forwards `client.getHealth()` counters on flush |
| `tunable_applied` | `tunables_version`, `source`, `changed_count`, `changed_keys` | Whenever a remote config or experiment arm updates bounded tunable parameters |
| `tunable_snapshot` | `tunables_version`, flattened parameter keys (`key.replace(/\./g, "_")`) | Once per session via `emitSnapshotOnce()` so PostHog/warehouse queries can join outcomes to exact config values |

## 6b. Early Go / No-Go Signal, Qualitative Diagnostics, Virality, and Verified Net Revenue

| Event | Required `props` | When to fire |
|---|---|---|
| `attribution_captured` | `source`, `medium`, `campaign`, `creative_id`, `is_paid`, optional `skan_cv`, `cpi_usd_est`, `install_referrer` | Once on first launch (gated by ATT `consent_state` on iOS for cross-app IDs) |
| `playtime_milestone` | `milestone_sec` (`60`, `300`, `900`, `1800`), `active_play_ms`, `context` | Once per session at each survival threshold (Day-0 hook curve) |
| `retry_decision` | `outcome` (`accepted`, `declined`), `context`, `latency_ms`, `run_outcome` | When player taps retry or leaves after a run ends (instant-retry rate) |
| `player_stuck` | `context`, `idle_ms` | No meaningful gameplay progress for >= 20 s while foregrounded |
| `rage_quit_suspected` | `friction_reason`, `context`, `ms_since_friction`, `exit_reason` | Background/exit within 10 s of a level fail, stuck state, ad, or paywall |
| `micro_survey_submitted` | `survey_id`, `rating`, `sentiment` (`positive`, `neutral`, `negative`), `context` | 1-tap qualitative pulse after early core loop |
| `store_rating_prompt` | `placement`, `outcome` (`accepted`, `dismissed`, `later`) | App Store / Play Store rating dialog shown |
| `share_initiated` / `share_completed` | `channel`, `context`, `has_invite_code` | Player opens or finishes a share / invite flow (K-factor) |
| `session_entry_source` | `launch_source` (`organic`, `push_notification`, `deep_link`, `widget`), `is_organic_return` | Every session start to separate organic pull from push-driven returns |
| `revenue_verified_net` | `source`, `transaction_id`, `sku_or_placement`, `gross_usd_cents`, `store_fee_usd_cents`, `net_usd_cents`, `is_refund`, `is_sandbox` | Server-side webhook (App Store Server Notifications v2, Play RTDN, Stripe, ad ILRD) |

## 7. PII and Privacy Denylist

Never place these keys or values anywhere inside `props`:
- `email`, `e_mail`, `phone`, `phone_number`, `full_name`, `first_name`, `last_name`, `address`, `ip`, `ip_address`, `password`, `passwd`, `secret`, `token`, `api_key`, `auth`, `authorization`, `cookie`, `ssn`, `credit_card`, `card_number`, `idfa`, `gaid`, `advertising_id`.
- On iOS App Store builds, never collect IDFA or cross-app identifiers unless ATT `consent_state === "granted"`, and never fingerprint devices to work around a denied ATT prompt.
