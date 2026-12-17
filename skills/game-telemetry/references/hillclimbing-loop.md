# Live-Feedback Agent Hillclimbing Loop

An ongoing agent can continuously improve onboarding CVR, retention (D1/D3/D7/D30/D60/D90), and monetization (paywall CVR, ARPU, ARPPU) using live user telemetry as its reward signal, provided every iteration goes through strict statistical, data-quality, and guardrail gates.

## 1. Define Quantifiable Goals in `goals.json`

Check a version-controlled `goals.json` into the game repo so the agent always optimizes against explicit, measurable targets:

```json
{
  "experimentId": "exp_onboarding_fast_start_01",
  "primary": {
    "metric": "onboarding_cvr",
    "kind": "proportion",
    "direction": "maximize",
    "baseline": 0.42,
    "target": 0.55,
    "minRelativeLift": 0.05,
    "alpha": 0.05
  },
  "minSamplePerArm": 300,
  "minCohortMaturityDays": 1,
  "expectedSplit": { "control": 0.5, "treatment": 0.5 },
  "dataQuality": {
    "maxDuplicateRate": 0.01,
    "maxSchemaErrorRate": 0.005,
    "srmAlpha": 0.001
  },
  "guardrails": [
    { "metric": "d1_retention", "op": "min_delta", "limit": -0.02 },
    { "metric": "client_error_rate", "op": "max_value", "limit": 0.01 },
    { "metric": "fps_p10", "op": "min_value", "limit": 30 }
  ]
}
```

## 2. Closed-Loop Iteration Protocol

Repeat this loop on a schedule (daily/weekly) or whenever an active experiment reaches `minSamplePerArm` and `minCohortMaturityDays`:

1. **Pull live `MetricSnapshot`**:
   - Query PostHog's HogQL Query API (`POST https://<posthog-host>/api/projects/<project_id>/query/` with a server-side `POSTHOG_PERSONAL_API_KEY` from env, never in client code) or run the warehouse SQL in `references/metrics-sql.md` over R2/ClickHouse/BigQuery, and write the snapshot JSON to `experiments/snapshots/<date>.json`.
2. **Gate on data quality and SRM first**:
   - Run `evaluateExperiment(snapshot, goal)` from `templates/hillclimb.ts`.
   - If verdict is `BLOCKED_DATA_QUALITY` (high duplicate rate, schema errors, or missing `cohort_day_utc` / identity rows) or `BLOCKED_SRM` (chi-square `p < 0.001` on control vs treatment split), **stop optimizing product changes and fix the telemetry pipeline first**. (Immature cohorts or undersized arms return `KEEP_RUNNING`.)
3. **Act on the statistical verdict**:
   - `PROMOTE`: treatment beats control on the primary metric (`p < alpha` and lift >= `minRelativeLift`) AND every guardrail holds. Make treatment the new default, archive the experiment flag, update `baseline` in `goals.json`, and log the win in `experiments/LOG.md`.
   - `ROLLBACK`: any guardrail regressed (for example paywall CVR rose +15% but D1 retention dropped -4% or `client_error_rate` spiked) OR treatment significantly underperformed control. Revert traffic to control immediately and log what failed.
   - `KEEP_RUNNING`: sample size, maturity window, or statistical significance not yet reached. Do not peek-and-ship early.
4. **Pick the next hypothesis from live data, human criteria, and funnel drop-offs**:
   - Generate the factual scorecard via `buildDecisionScorecard(metrics, humanCriteria?)` (`templates/scorecard.ts`) and check `surfacesToInspect` alongside your warehouse funnel step breakdown (`viewed_users - completed_users`, `median_interact_ms`, `failed_users`, `player_stuck`, `rage_quit_suspected`).
   - For monetization, inspect `paywall_view` -> `purchase_initiated` -> `revenue_verified_net` to separate offer/placement friction from store checkout failures and refunds.
   - Formulate **one** focused, reversible hypothesis as a bounded `TunablePatch` against the game's `TunableRegistry` (`templates/tunables.ts`, validated against `experiments/tunables-manifest.json`).
5. **Implement behind `ExperimentManager` + `TunableRegistry` and verify before shipping**:
   - Bind the treatment patch via `tunables.applyExperimentArm(experiments, "exp_id", { control: {}, treatment: patch })` (which logs `experiment_exposure`, plus `tunable_applied` when the arm patch is non-empty) and call `tunables.emitSnapshotOnce()` once per session to log `tunable_snapshot`.
   - Run the unit pipeline tests (`templates/pipeline.test.ts`) and E2E funnel tests for **both** `control` and `treatment` variants (pass `?exp_override=exp_id:treatment` in dev/test).
   - For three.js games, verify both variants with `open`, `look`, `interact`, and `perf` so a CVR experiment never breaks rendering or frame time.
   - For React + Capacitor App Store builds, verify remote config changes (copy, pricing tier, step order, paywall placement) can toggle without an App Store binary resubmission where Apple/Google policy allows, and tag TestFlight/staging builds with `is_sandbox: true`.

## 3. Experiment Log (`experiments/LOG.md`)

Keep one append-only Markdown table in `experiments/LOG.md` so future agent runs never repeat failed hypotheses (append real runs only; never seed with fake demo rows):

```markdown
| Date | Experiment ID | Hypothesis | Primary Metric | Lift (95% CI) | Guardrails | Verdict | Notes |
|---|---|---|---|---|---|---|---|
```
