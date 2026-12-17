# Live experiment feedback

Use the [shared hillclimbing loop](../../game-telemetry/references/hillclimbing-loop.md), including its PostHog query and R2 reconciliation paths, not a separate experiment service. Each surface supplies a `surface_opportunity` for its denominator, diagnostics from the hooks, and verified purchase or gameplay events for outcomes. Use `properties.install_id` (`playerId`) for randomization and for joining the first opportunity to outcomes. Do not join on raw `distinct_id`: it can switch to `accountId` after sign-in. Exclude internal and sandbox traffic; keep the no-action, no-render and no-send controls in the denominator.

| Surface | Diagnostics | Example primary goals (per eligible install) |
| --- | --- | --- |
| Paywall | View → checkout → verified purchase; dismissal and payment errors | Verified purchaser CVR; revenue cents including zeros |
| Surfaced offer | Impression → select → verified purchase; dismissal | Verified purchaser CVR; incremental total revenue cents |
| Reengagement modal | Impression → accept/dismiss → resumed play | Core loop completion CVR; gameplay minutes within 24 hours |
| Push notification | Provider acceptance → confirmed delivery where available → open | Organic or notification-driven return CVR within 48 hours; completed levels |

Use `opportunity_id` to attribute actual touch events and measure diagnostic funnels. Count unique `(experiment_id, opportunity_id, event_name)` for retryable diagnostic callbacks. Do not require a touch, open, or checkout attribution for the primary incremental outcome: count in-window qualifying events in both arms. Do not substitute provider acceptance for delivery. Leave unsupported delivery metrics unknown, not zero.

## The PostHog readout

Save a server-side HogQL query per comparison. The example below reads a single versioned experiment and fixed 48-hour window for any of the four surfaces; choose `purchased`, `returned`, `revenue_cents` or another numeric outcome as `primary`. Replace both enrollment bounds with fixed dates for your readout. The example defines return as a **later** session (exclude the opportunity's own session if it can be the first event of that session). Use the same filters for both variants and validate field availability in a staging project.

```sql
WITH enrollment AS (
  SELECT properties.install_id AS installId,
    min(timestamp) AS enrolled_at,
    any(properties.variant) AS variant
  FROM events
  WHERE event = 'surface_opportunity'
    AND properties.experiment_id = 'push_timing_v1'
    AND timestamp >= toDateTime('2026-01-01 00:00:00', 'UTC')
    AND timestamp < toDateTime('2026-01-08 00:00:00', 'UTC')
    AND timestamp + INTERVAL 48 HOUR <= now()
  GROUP BY installId
  HAVING uniqExact(properties.variant) = 1
), receipts AS (
  SELECT properties.transaction_id AS transaction_id,
    any(properties.install_id) AS install_id,
    min(timestamp) AS purchased_at, max(toFloat64(properties.usd_cents_est)) AS cents
  FROM events
  WHERE event = 'purchase_completed' AND lower(toString(properties.is_sandbox)) IN ('false', '0')
    AND notEmpty(toString(properties.transaction_id))
    AND timestamp > toDateTime('2026-01-01 00:00:00', 'UTC')
    AND timestamp < toDateTime('2026-01-08 00:00:00', 'UTC') + INTERVAL 48 HOUR
  GROUP BY transaction_id
), revenue AS (
  SELECT e.installId AS installId, count() AS purchases, sum(r.cents) AS cents
  FROM enrollment e INNER JOIN receipts r ON e.installId = r.install_id
  WHERE r.purchased_at > e.enrolled_at AND r.purchased_at <= e.enrolled_at + INTERVAL 48 HOUR
  GROUP BY e.installId
), behavior AS (
  SELECT e.installId AS installId,
    max(toUInt8(ev.event = 'session_start' AND ev.timestamp > e.enrolled_at)) AS returned,
    max(toUInt8(ev.event = 'client_error')) AS had_client_error
  FROM enrollment e LEFT JOIN events ev ON ev.properties.install_id = e.installId
  WHERE ev.timestamp > e.enrolled_at AND ev.timestamp <= e.enrolled_at + INTERVAL 48 HOUR
    AND ev.event IN ('session_start', 'client_error')
  GROUP BY e.installId
)
SELECT e.installId AS installId, e.variant AS variant,
  toUInt8(coalesce(r.purchases, 0) > 0) AS purchased,
  coalesce(r.cents, 0) AS revenue_cents, coalesce(b.returned, 0) AS returned,
  coalesce(b.had_client_error, 0) AS had_client_error
FROM enrollment e
LEFT JOIN revenue r ON e.installId = r.installId
LEFT JOIN behavior b ON e.installId = b.installId
```

Before using the rows, run the [pipeline quality canaries](../../game-telemetry/references/metrics-sql.md) for the same range; count missing identities, inconsistent variants, unknown arms, receipt conflicts and deduplicated retries **before** filtering or grouping. Block decisions on invalid or missing required fields, inconsistent assignments, unresolved PostHog/R2 discrepancies or missing guardrail data. Filter staging/test projects or traffic upstream; sandbox receipts alone are not enough to filter test installs. Keep the raw R2 mirror for audit and replay, not a second source of cohorts or double-counted rows. Scope production query scans to the experiment window and retain original verified receipt time on retries.

Map each query row to `{ installId, variant, primary, guardrails }`; use `0/1` for proportions, and one finite per-install value for custom or revenue goals. Compute the guardrails on the same cohort (e.g. D1 retention, error rate, opt-out or dismiss rate) and put them in `guardrails` using the exact `GoalSpec` metric names. Pass rows plus the actual data-quality rates, UTC readout time and youngest included enrollment's maturity in days to `surfaceSnapshot(goal, window, rows)`, then call the shared `evaluateExperiment(snapshot, goal)`. Do not feed attribution metrics (e.g. push open rate) as decision metrics when the control could not perform that action.

## Run wide exploration without promoting noise

1. Queue multiple bounded ideas (copy, timing, placement, eligible audience). Compare each with a stable control, version the flags, freeze audience/split, and predefine the attribution window, minimum detectable lift, sample size, direction and guardrails. Use non-overlapping cohorts for conflicting surfaces; for concurrent comparisons preallocate traffic and adjust `primary.alpha` for the planned family of comparisons. The shared evaluator is two-arm: explore multiple candidates as separately planned control/treatment tests, not by pooling today's winners.
2. Run a staging/sandbox check of every branch before enrollment. Verify an opportunity but no view/send in holdouts, confirm dismissal/cancellation paths, restore flows, opt-out and cold-start notification taps, and flush a test batch through both sinks with matching IDs.
3. On the preregistered readout, use the quality, SRM, guardrail, maturity and sample gates. Agents may read interim counts to detect breakage or trigger a safety rollback, not repeatedly test for a winner. Log the goal, variant, evidence and keep/rollback decision in the shared experiments ledger. Only promote through the approved reversible flag workflow; if blocked, leave the baseline intact and investigate. No agent may override store, permission, spend or messaging policies.
