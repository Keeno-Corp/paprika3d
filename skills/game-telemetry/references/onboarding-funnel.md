# Fully Measured Onboarding Funnel

A retention or CVR problem is almost always visible in the first 3 minutes. A "fully measured" onboarding funnel tracks every screen, every first interaction, every retry/skip, every drop-off point, and the exact moment the player finishes their first real core loop.

## 1. Define `ONBOARDING_STEPS` as an Explicit, Versioned Spec

Put the ordered steps in one shared constant (`onboarding-steps.ts`) imported by both the UI/game code and the test suite:

```ts
export const FUNNEL_VERSION = "v1";

export const ONBOARDING_STEPS = [
  { index: 0, id: "splash_ready", required: true, skippable: false },
  { index: 1, id: "welcome_cta", required: true, skippable: false },
  { index: 2, id: "core_mechanic_prompt", required: true, skippable: false },
  { index: 3, id: "first_action_success", required: true, skippable: false },
  { index: 4, id: "reward_feedback", required: true, skippable: false },
  { index: 5, id: "notification_or_att_prompt", required: false, skippable: true },
  { index: 6, id: "starter_offer_or_hub", required: false, skippable: true },
] as const;
```

Whenever you add, remove, or reorder steps (for example during an agent hillclimbing experiment), bump `FUNNEL_VERSION` (e.g. `v2-fast-start`) so historical funnel queries never mix incompatible step indices.

## 2. State Machine Invariants

`templates/onboarding-funnel.ts` enforces these invariants automatically:

1. **Single start**: `onboarding_start` fires once per funnel attempt; subsequent `start()` calls are idempotent.
2. **View before interact/complete**: `completeStep(stepId)` or `skipStep(stepId)` requires `viewStep(stepId)` first (if a caller forgets, strict mode throws in dev/test so the missing view hook is caught immediately).
3. **Monotonic progression**: `step_index` never goes backward within a funnel version; re-viewing an already-completed step does not emit duplicate `onboarding_step_complete` events.
4. **First-interaction latency**: `interactStep(stepId, action)` records `latency_ms = now() - stepViewedAt` on the first meaningful input for that step, distinguishing "player saw the screen and froze" from "player tried and failed".
5. **Retry and fail granularity**: `failStep(stepId, reason)` increments `attempt_count` for that step so you can spot confusing instructions or broken hitboxes even when players eventually pass.
6. **Abandonment capture**: on `visibilitychange` (hidden), `pagehide`, or Capacitor `appStateChange` (`isActive: false`) while onboarding is incomplete, `abandon(exitReason)` emits `onboarding_abandon` with `last_completed_step_index`, `current_step_index`, `current_step_id`, and `elapsed_ms`.
7. **Single completion**: `onboarding_complete` fires at most once per `(install_id, funnel_version)` and persists completion in durable storage so relaunches never double-count completion.
8. **Activation boundary**: `first_core_loop_start` and `first_core_loop_complete` are tracked separately from `onboarding_complete` so you measure both tutorial completion rate and true gameplay activation rate.

## 3. Granular Metrics Unlocked by This Funnel

- **Step-to-step CVR**: `users(step_complete[i]) / users(step_view[i])` for every step `i`.
- **Cumulative funnel CVR**: `users(onboarding_complete) / users(onboarding_start)`.
- **Time-to-interact (TTI)**: median and p90 `latency_ms` on `onboarding_step_interact` per step.
- **Time-to-value (TTV)**: median `time_since_install_ms` at `first_core_loop_complete`.
- **Friction index**: average `attempt_count` and `onboarding_step_fail` rate per step.
- **Cohort lift**: D1 and D7 retention segmented by `completed_onboarding` and `completed_first_core_loop` (verifies whether your onboarding funnel actually predicts long-term retention!).

## 4. Three.js vs React + Capacitor Wiring

- **Three.js games**: Remember paprika3d's `window.__game` rule: a three.js game should stay testable with `setState({ started: true })` or `{ state: { onboardingStep: ... } }` so automated visual/playtest checks can jump straight into gameplay, while a dedicated onboarding check starts at frame 0 and drives every step through `interact` to verify the full event sequence.
- **React + TypeScript + Capacitor 2D games**: Use `useOnboardingFunnel()` from `templates/react-capacitor.tsx`. Call `funnel.viewStep(stepId)` in a `useEffect` keyed on the current step, `funnel.interactStep(stepId, action)` on the first pointer/key handler, and `funnel.completeStep(stepId)` when the step transitions. Wire `App.addListener("appStateChange", ...)` to call `funnel.abandon("background")` + `telemetry.flush()` when `isActive` becomes `false` before completion.
