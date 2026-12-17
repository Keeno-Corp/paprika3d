---
name: monetization-surfaces
description: Build and instrument paywalls, surfaced offers, reengagement modals, and push notifications. Run live PostHog experiments against CVR, revenue, retention, or custom goals in React/Capacitor 2D and three.js games.
license: MIT
---

# Monetization and reengagement surfaces

Use this skill with [game-telemetry](../game-telemetry/SKILL.md). If installed separately, install both: `npx skills add Keeno-Corp/paprika3d --skill monetization-surfaces --skill game-telemetry`.

1. Pick a natural placement and the event that makes a player eligible. Record the same opportunity in both arms before the variant can affect what happens, including a no-message control. Keep an accessible exit; never gate core play on purchase, sign-in, or notification consent.
2. Wire [surface hooks and identity](README.md) to the existing TelemetryClient, ExperimentManager, PostHog and R2 mirror. Record actual views, actions and provider outcomes, not render attempts or assumed delivery. Use verified store receipts for revenue. Do not copy SDKs or create another telemetry pipeline.
3. Connect [live feedback](references/live-feedback.md) to the shared evaluator. Predefine one quantitative goal and safety guardrails per comparison; run many reversible hypotheses in non-overlapping cohorts or with planned corrections. Use a mature, fixed-window control comparison, not click-through alone, before promoting or rolling back.
4. Test both arms, suppression, purchase cancellation, notification opt-out and cold-open attribution against TestTransport. Check the same events and IDs reach PostHog and the R2 mirror before reading a result.
