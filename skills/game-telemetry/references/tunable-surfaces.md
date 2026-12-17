# Agent-Tunable Parameter Surfaces

Give the ongoing hillclimbing agent explicit, game-defined parameter surfaces (`templates/tunables.ts`) with hard safety bounds instead of letting it rewrite arbitrary game logic on every iteration. Declare only the real parameters that exist in the game; do not ship hardcoded genre presets or placeholder values.

## 1. Eight Surface Categories

| Surface | What belongs here | Metrics typically affected |
|---|---|---|
| `onboarding` | Hint delays, guided first-win assists, tutorial step skip/order, starter grant | `onboarding_cvr`, `time_to_value_ms`, `first_core_loop_complete` |
| `core_loop` | Retry CTA delay, loop tempo / spawn cadence, round length | `instant_retry_rate`, `d0_playtime_median_min`, `d0_sessions_per_user` |
| `difficulty` | Level progression multiplier, dynamic relief / pity fail threshold | `level_complete` rate, `player_stuck`, `rage_quit_suspected`, `d1_retention` |
| `economy` | Currency earn/spend multipliers, upgrade cost curve | `d7_retention`, currency balance, `paywall_cvr` |
| `monetization` | Paywall trigger moment, starter bundle SKU tier | `paywall_cvr`, `verified_net_arpu_d7_usd`, `d1_retention` |
| `ads` | Rewarded ad bonus multiplier, interstitial cooldown floor | `ad_impression` / DAU, ad ILRD, `rage_quit_suspected` |
| `reengagement` | Push notification opt-in timing, daily streak cadence | Push opt-in rate, `d3/d7_retention`, `organic_return_share` |
| `social` | Share/invite prompt trigger, micro-survey cadence | `k_factor`, `share_completed`, survey response rate |

## 2. Hard Safety Bounds

Every tunable declared in `new TunableRegistry({ defs, version, client })` specifies its own `defaultValue` and bounds (`min`, `max`, `allowedValues`, plus optional advisory `step` metadata for agent proposals).
- `validatePatch(patch)` rejects unknown keys, NaN/Infinity, out-of-range numbers, or invalid enums before any change ships.
- `applyExperimentArm(experiments, experimentId, armPatches)` binds each variant to its bounded patch and emits `tunable_applied`.
- `emitSnapshotOnce()` emits one compact `tunable_snapshot` per session so PostHog HogQL and R2 warehouse queries can join outcomes to exact config values.
- Export `registry.toAgentManifest()` to `experiments/tunables-manifest.json` so the optimization agent knows every legal parameter, its bounds, and which guardrails it affects.

## 3. Data-to-Tuning Loop

1. Pull live metrics from PostHog HogQL or R2 and generate the factual scorecard (`buildDecisionScorecard(metrics, humanCriteria?)`).
2. Review observed drop-offs and any human-defined criteria misses (`card.surfacesToInspect`) to pick one bottleneck surface.
3. Propose a bounded `TunablePatch` from `tunables-manifest.json` as the `treatment` arm of a new experiment in `ExperimentManager`.
4. Evaluate with `evaluateExperiment(snapshot, goal)` from `templates/hillclimb.ts` (`PROMOTE` / `ROLLBACK` / `KEEP_RUNNING`).
5. On `PROMOTE`, update the game's default value in its `TunableDef` list and log the result in `experiments/LOG.md`.
