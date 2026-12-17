# Canonical Metrics SQL (Retention, CVR, ARPU, ARPPU, Canaries)

Standard SQL queries (compatible with DuckDB, Postgres, BigQuery, and ClickHouse with minor date-diff syntax adjustments) over a deduplicated `events` table keyed by `event_id`.

Always filter `WHERE COALESCE(CAST(props->>'is_sandbox' AS BOOLEAN), FALSE) = FALSE` on production revenue and retention queries (since `is_sandbox` lives in `props`).

## 1. Deduplicated Base View

```sql
CREATE OR REPLACE VIEW v_events_clean AS
SELECT *
FROM (
  SELECT
    *,
    ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY ingested_at_utc ASC) AS rn
  FROM raw_events
)
WHERE rn = 1;
```

## 2. D1 / D3 / D7 / D30 / D60 / D90 Retention (Classic N-Day)

```sql
WITH cohorts AS (
  SELECT
    install_id,
    MIN(CAST(cohort_day_utc AS DATE)) AS cohort_day
  FROM v_events_clean
  WHERE event_name IN ('app_install', 'session_start')
  GROUP BY install_id
),
activity AS (
  SELECT DISTINCT
    install_id,
    CAST(ts_utc AS DATE) AS active_day
  FROM v_events_clean
  WHERE event_name IN ('app_open', 'session_start', 'session_heartbeat')
)
SELECT
  c.cohort_day,
  COUNT(DISTINCT c.install_id) AS cohort_size,
  COUNT(DISTINCT CASE WHEN DATE_DIFF('day', c.cohort_day, a.active_day) = 1  THEN c.install_id END) * 1.0 / COUNT(DISTINCT c.install_id) AS d1_ret,
  COUNT(DISTINCT CASE WHEN DATE_DIFF('day', c.cohort_day, a.active_day) = 3  THEN c.install_id END) * 1.0 / COUNT(DISTINCT c.install_id) AS d3_ret,
  COUNT(DISTINCT CASE WHEN DATE_DIFF('day', c.cohort_day, a.active_day) = 7  THEN c.install_id END) * 1.0 / COUNT(DISTINCT c.install_id) AS d7_ret,
  COUNT(DISTINCT CASE WHEN DATE_DIFF('day', c.cohort_day, a.active_day) = 30 THEN c.install_id END) * 1.0 / COUNT(DISTINCT c.install_id) AS d30_ret,
  COUNT(DISTINCT CASE WHEN DATE_DIFF('day', c.cohort_day, a.active_day) = 60 THEN c.install_id END) * 1.0 / COUNT(DISTINCT c.install_id) AS d60_ret,
  COUNT(DISTINCT CASE WHEN DATE_DIFF('day', c.cohort_day, a.active_day) = 90 THEN c.install_id END) * 1.0 / COUNT(DISTINCT c.install_id) AS d90_ret
FROM cohorts c
LEFT JOIN activity a ON a.install_id = c.install_id
GROUP BY c.cohort_day
ORDER BY c.cohort_day DESC;
```

Only evaluate `dN_ret` for cohorts where `CURRENT_DATE - cohort_day > N` (matured cohorts) so partial days never under-report retention.

## 3. Step-by-Step Onboarding Funnel CVR and Drop-Off

```sql
WITH funnel_events AS (
  SELECT
    funnel_version,
    install_id,
    CAST(props->>'step_index' AS INTEGER) AS step_index,
    props->>'step_id' AS step_id,
    event_name,
    CAST(props->>'duration_ms' AS DOUBLE) AS duration_ms,
    CAST(props->>'latency_ms' AS DOUBLE) AS latency_ms
  FROM v_events_clean
  WHERE event_name IN (
    'onboarding_step_view',
    'onboarding_step_interact',
    'onboarding_step_complete',
    'onboarding_step_skip',
    'onboarding_step_fail'
  )
)
SELECT
  funnel_version,
  step_index,
  step_id,
  COUNT(DISTINCT CASE WHEN event_name = 'onboarding_step_view'     THEN install_id END) AS viewed_users,
  COUNT(DISTINCT CASE WHEN event_name = 'onboarding_step_interact' THEN install_id END) AS interacted_users,
  COUNT(DISTINCT CASE WHEN event_name = 'onboarding_step_complete' THEN install_id END) AS completed_users,
  COUNT(DISTINCT CASE WHEN event_name = 'onboarding_step_skip'     THEN install_id END) AS skipped_users,
  COUNT(DISTINCT CASE WHEN event_name = 'onboarding_step_fail'     THEN install_id END) AS failed_users,
  COUNT(DISTINCT CASE WHEN event_name = 'onboarding_step_complete' THEN install_id END) * 1.0
    / NULLIF(COUNT(DISTINCT CASE WHEN event_name = 'onboarding_step_view' THEN install_id END), 0) AS step_cvr,
  PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY CASE WHEN event_name = 'onboarding_step_complete' THEN duration_ms END) AS median_step_ms,
  PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY CASE WHEN event_name = 'onboarding_step_interact' THEN latency_ms END) AS median_interact_ms
FROM funnel_events
GROUP BY funnel_version, step_index, step_id
ORDER BY funnel_version, step_index;
```

## 4. Monetization: Paywall CVR, Payer CVR, ARPU, ARPPU, and Cohort LTV

```sql
WITH cohort_users AS (
  SELECT install_id, MIN(CAST(cohort_day_utc AS DATE)) AS cohort_day
  FROM v_events_clean
  WHERE event_name IN ('app_install', 'session_start')
  GROUP BY install_id
),
paywall AS (
  SELECT DISTINCT install_id FROM v_events_clean WHERE event_name = 'paywall_view'
),
purchases AS (
  SELECT
    install_id,
    CAST(ts_utc AS DATE) AS purchase_day,
    CAST(props->>'usd_cents_est' AS DOUBLE) / 100.0 AS usd_rev
  FROM v_events_clean
  WHERE event_name = 'purchase_completed'
    AND COALESCE(CAST(props->>'is_sandbox' AS BOOLEAN), FALSE) = FALSE
)
SELECT
  c.cohort_day,
  COUNT(DISTINCT c.install_id) AS installs,
  COUNT(DISTINCT pw.install_id) AS paywall_viewers,
  COUNT(DISTINCT p.install_id) AS payers,
  COUNT(DISTINCT p.install_id) * 1.0 / NULLIF(COUNT(DISTINCT c.install_id), 0) AS overall_payer_cvr,
  COUNT(DISTINCT p.install_id) * 1.0 / NULLIF(COUNT(DISTINCT pw.install_id), 0) AS paywall_to_purchase_cvr,
  COALESCE(SUM(p.usd_rev), 0) AS total_revenue_usd,
  COALESCE(SUM(p.usd_rev), 0) / NULLIF(COUNT(DISTINCT c.install_id), 0) AS arpu_usd,
  COALESCE(SUM(p.usd_rev), 0) / NULLIF(COUNT(DISTINCT p.install_id), 0) AS arppu_usd,
  COALESCE(SUM(CASE WHEN DATE_DIFF('day', c.cohort_day, p.purchase_day) <= 7  THEN p.usd_rev END), 0) / NULLIF(COUNT(DISTINCT c.install_id), 0) AS ltv_d7_usd,
  COALESCE(SUM(CASE WHEN DATE_DIFF('day', c.cohort_day, p.purchase_day) <= 30 THEN p.usd_rev END), 0) / NULLIF(COUNT(DISTINCT c.install_id), 0) AS ltv_d30_usd
FROM cohort_users c
LEFT JOIN paywall pw ON pw.install_id = c.install_id
LEFT JOIN purchases p ON p.install_id = c.install_id
GROUP BY c.cohort_day
ORDER BY c.cohort_day DESC;
```

## 5. Experiment Variant Readout (Feeds `MetricSnapshot` for Agent Hillclimbing)

```sql
WITH exposures AS (
  SELECT
    props->>'experiment_id' AS experiment_id,
    props->>'variant_id' AS variant_id,
    install_id,
    MIN(ts_utc) AS first_exposed_at
  FROM v_events_clean
  WHERE event_name = 'experiment_exposure'
    AND props->>'experiment_id' = :experiment_id
  GROUP BY 1, 2, 3
),
outcomes AS (
  SELECT
    e.variant_id,
    e.install_id,
    MAX(CASE WHEN ev.event_name = 'onboarding_complete' THEN 1 ELSE 0 END) AS onboarding_completed,
    MAX(CASE WHEN ev.event_name = 'purchase_completed' AND COALESCE(CAST(ev.props->>'is_sandbox' AS BOOLEAN), FALSE) = FALSE THEN 1 ELSE 0 END) AS purchased,
    COALESCE(SUM(CASE WHEN ev.event_name = 'purchase_completed' AND COALESCE(CAST(ev.props->>'is_sandbox' AS BOOLEAN), FALSE) = FALSE THEN CAST(ev.props->>'usd_cents_est' AS DOUBLE) ELSE 0 END), 0) AS revenue_cents,
    MAX(CASE WHEN ev.event_name = 'client_error' THEN 1 ELSE 0 END) AS had_error,
    MAX(CASE WHEN ev.event_name IN ('app_open', 'session_start') AND DATE_DIFF('day', CAST(e.first_exposed_at AS DATE), CAST(ev.ts_utc AS DATE)) = 1 THEN 1 ELSE 0 END) AS retained_d1
  FROM exposures e
  LEFT JOIN v_events_clean ev
    ON ev.install_id = e.install_id
   AND ev.ts_utc >= e.first_exposed_at
  GROUP BY 1, 2
)
SELECT
  variant_id,
  COUNT(*) AS n,
  SUM(onboarding_completed) AS onboarding_completions,
  SUM(purchased) AS purchasers,
  SUM(revenue_cents) AS total_revenue_cents,
  AVG(revenue_cents) AS mean_revenue_cents,
  STDDEV_SAMP(revenue_cents) AS sd_revenue_cents,
  AVG(retained_d1) AS d1_retention,
  AVG(had_error) AS client_error_rate
FROM outcomes
GROUP BY variant_id;
```

## 6. PostHog HogQL Variant (Live-Feedback Query API)

When querying PostHog directly (`POST https://<posthog-host>/api/projects/<project_id>/query/` with `{ "query": { "kind": "HogQLQuery", "query": "..." } }` and `Authorization: Bearer $POSTHOG_PERSONAL_API_KEY`), properties live under `properties.<key>` and `uuid` is `event_id`:

```sql
-- Experiment readout in PostHog HogQL
WITH exposures AS (
  SELECT
    properties.variant_id AS variant_id,
    distinct_id,
    min(timestamp) AS first_exposed_at
  FROM events
  WHERE event = 'experiment_exposure'
    AND properties.experiment_id = 'exp_onboarding_fast_start_01'
    AND timestamp >= now() - INTERVAL 30 DAY
  GROUP BY variant_id, distinct_id
)
SELECT
  e.variant_id,
  count(DISTINCT e.distinct_id) AS n,
  countIf(DISTINCT e.distinct_id, ev.event = 'onboarding_complete') AS onboarding_completions,
  countIf(DISTINCT e.distinct_id, ev.event = 'purchase_completed' AND coalesce(toBool(ev.properties.is_sandbox), false) = false) AS purchasers,
  sumIf(toFloat64OrZero(toString(ev.properties.usd_cents_est)), ev.event = 'purchase_completed' AND coalesce(toBool(ev.properties.is_sandbox), false) = false) AS total_revenue_cents,
  countIf(DISTINCT e.distinct_id, ev.event IN ('app_open', 'session_start') AND dateDiff('day', toDate(e.first_exposed_at), toDate(ev.timestamp)) = 1) * 1.0 / count(DISTINCT e.distinct_id) AS d1_retention,
  countIf(DISTINCT e.distinct_id, ev.event = 'client_error') * 1.0 / count(DISTINCT e.distinct_id) AS client_error_rate
FROM exposures e
LEFT JOIN events ev
  ON ev.distinct_id = e.distinct_id
 AND ev.timestamp >= e.first_exposed_at
GROUP BY e.variant_id;
```

## 7. Day-0 Go / No-Go Scorecard Readout (PostHog HogQL)

```sql
-- Prototype Day-0 hook depth, qualitative signal, and verified net D7 ROAS
SELECT
  count(DISTINCT distinct_id) AS installs,
  countIf(DISTINCT distinct_id, event = 'playtime_milestone' AND toInt64OrZero(toString(properties.milestone_sec)) = 300) * 1.0 / count(DISTINCT distinct_id) AS survival_5m_rate,
  countIf(DISTINCT distinct_id, event = 'playtime_milestone' AND toInt64OrZero(toString(properties.milestone_sec)) = 900) * 1.0 / count(DISTINCT distinct_id) AS survival_15m_rate,
  countIf(DISTINCT distinct_id, event = 'onboarding_complete') * 1.0 / count(DISTINCT distinct_id) AS onboarding_cvr,
  countIf(event = 'retry_decision' AND properties.outcome = 'accepted') * 1.0 / nullIf(countIf(event = 'retry_decision'), 0) AS instant_retry_rate,
  countIf(DISTINCT distinct_id, event = 'rage_quit_suspected') * 1.0 / count(DISTINCT distinct_id) AS rage_quit_rate,
  countIf(event = 'micro_survey_submitted' AND properties.sentiment = 'positive') * 1.0 / nullIf(countIf(event = 'micro_survey_submitted'), 0) AS micro_survey_positive_rate,
  sumIf(toFloat64OrZero(toString(properties.net_usd_cents)), event = 'revenue_verified_net' AND coalesce(toBool(properties.is_sandbox), false) = false) / 100.0 / count(DISTINCT distinct_id) AS verified_net_arpu_usd
FROM events
WHERE timestamp >= now() - INTERVAL 7 DAY;
```

## 8. Daily Pipeline Data-Quality Canaries

Run daily and fail/alert if any check trips:

```sql
SELECT
  COUNT(*) AS raw_rows,
  COUNT(DISTINCT event_id) AS unique_events,
  1.0 - (COUNT(DISTINCT event_id) * 1.0 / NULLIF(COUNT(*), 0)) AS duplicate_rate,
  SUM(CASE WHEN install_id IS NULL OR cohort_day_utc IS NULL THEN 1 ELSE 0 END) AS missing_identity_rows,
  SUM(CASE WHEN event_name = 'telemetry_health' THEN COALESCE(CAST(props->>'schema_errors_count' AS BIGINT), 0) ELSE 0 END) AS client_schema_errors,
  SUM(CASE WHEN event_name = 'telemetry_health' THEN COALESCE(CAST(props->>'dropped_events_count' AS BIGINT), 0) ELSE 0 END) AS client_dropped_events
FROM raw_events
WHERE ingested_at_utc >= CURRENT_TIMESTAMP - INTERVAL '24 hours';
```
