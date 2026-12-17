# Early Prototype Signal & Human Go / No-Go Scorecard

D1/D7 retention and D7 ROAS take days to mature. Capture Day-0 hook signals alongside retention and verified net revenue so a **human decision-maker** has clean, comparable data to make go / no-go and kill calls. Do not hardcode genre presets or auto-kill thresholds.

## 1. The Six Early-Signal Pillars

1. **Acquisition & Unit Economics (`attribution_captured`)**: capture UTM / SKAdNetwork / Play Install Referrer and estimated CPI on first launch so every cohort splits by channel and creative (`CPI` vs `D1/D7 ROAS`).
2. **Day-0 Hook Depth (`playtime_milestone`, `retry_decision`)**: measure median and p75 D0 playtime, 1m / 5m / 15m / 30m survival curves, D0 sessions per user, and instant-retry rate after first loss or win.
3. **Verified Net Revenue (`revenue_verified_net`)**: ingest server-side App Store Server Notifications v2, Google Play RTDN, Stripe webhooks, and ad-mediation impression-level revenue (ILRD) into PostHog + R2 so ARPU/ROAS reflects real net cash after store fees and refunds.
4. **Qualitative "Why" (`player_stuck`, `rage_quit_suspected`, `micro_survey_submitted`)**: pair numeric drop-offs with stuck-state detection, abrupt post-friction exits, PostHog Session Replay (sampled on web), and a 1-tap micro-survey after early core loops.
5. **Organic Pull & Virality (`share_initiated`, `share_completed`, `session_entry_source`)**: track K-factor (`shares * install_per_share`) and organic return share (`is_organic_return = true` vs push-notification launches).
6. **Human Decision Brief (`templates/scorecard.ts`)**: run `buildDecisionScorecard(metrics, humanCriteria?)` to collect observed metrics, missing-data keys (`card.missing`), and `card.surfacesToInspect`, and `formatScorecardMarkdown(card)` to render the observed metrics table and any human-supplied `HumanCriterion` checks (`met` / `missed` / `missing`), without issuing an automated kill verdict.

## 2. Wiring `templates/early-signal.ts`

- Call `captureAttribution(client, { search: location.search, referrer: document.referrer })` once on first install.
- Call `trackSessionEntrySource(client, { launchSource })` on every session start.
- Tick `SessionHookTracker` periodically while foregrounded, call `markProgress()` on real gameplay progress, `recordFriction()` on fail/ad/paywall, and `onExit()` inside your background / `pagehide` handler.
- Trigger `trackMicroSurvey()` at the game's configured early-loop cadence.
