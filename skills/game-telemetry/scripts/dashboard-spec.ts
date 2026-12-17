const install = "toString(properties.install_id)";
const opportunity = "toString(properties.opportunity_id)";
const productionReceipt = "lower(toString(properties.is_sandbox)) IN ('false', '0') AND notEmpty(toString(properties.transaction_id))";

const installs = `installs AS (
  SELECT ${install} AS install_id, min(timestamp) AS installed_at
  FROM events
  WHERE event = 'app_install' AND timestamp >= now() - INTERVAL 60 DAY AND notEmpty(${install})
  GROUP BY install_id
)`;

const purchases = `purchases AS (
  SELECT ${install} AS install_id, min(timestamp) AS purchased_at,
    argMin(toFloat64OrZero(toString(properties.usd_cents_est)), timestamp) AS cents
  FROM events
  WHERE event = 'purchase_completed' AND timestamp >= now() - INTERVAL 60 DAY
    AND notEmpty(${install}) AND ${productionReceipt}
  GROUP BY install_id, toString(properties.transaction_id)
)`;

const purchaseCohort = `WITH ${installs}, ${purchases}, outcomes AS (
  SELECT i.install_id AS install_id,
    countIf(p.purchased_at >= i.installed_at AND p.purchased_at < i.installed_at + INTERVAL 7 DAY) AS purchases,
    sumIf(p.cents, p.purchased_at >= i.installed_at AND p.purchased_at < i.installed_at + INTERVAL 7 DAY) AS cents
  FROM installs i LEFT JOIN purchases p ON i.install_id = p.install_id
  WHERE i.installed_at <= now() - INTERVAL 7 DAY
  GROUP BY i.install_id
)`;

const retention = `WITH ${installs}, activity AS (
  SELECT ${install} AS install_id, timestamp
  FROM events
  WHERE event IN ('app_open', 'app_foreground', 'session_start') AND timestamp >= now() - INTERVAL 60 DAY
    AND notEmpty(${install})
), returns AS (
  SELECT i.install_id AS install_id, toDate(toTimeZone(i.installed_at, 'UTC')) AS cohort_day,
    groupUniqArrayIf(dateDiff('day', toDate(toTimeZone(i.installed_at, 'UTC')), toDate(toTimeZone(a.timestamp, 'UTC'))), a.timestamp >= i.installed_at) AS return_days
  FROM installs i LEFT JOIN activity a ON i.install_id = a.install_id
  GROUP BY i.install_id, cohort_day
)
${[1, 7, 30].map(day => `SELECT 'D${day}' AS day,
  count() AS eligible_installs, countIf(has(return_days, ${day})) AS returned_installs,
  round(100.0 * returned_installs / nullIf(eligible_installs, 0), 2) AS retention_pct
FROM returns WHERE cohort_day + ${day} < toDate(toTimeZone(now(), 'UTC'))`).join("\nUNION ALL\n")}`;

const onboarding = `WITH ${installs}, steps AS (
  SELECT ${install} AS install_id, timestamp, event
  FROM events WHERE event IN ('onboarding_start', 'onboarding_complete', 'first_core_loop_complete')
    AND timestamp >= now() - INTERVAL 60 DAY AND notEmpty(${install})
), outcomes AS (
  SELECT i.install_id AS install_id,
    minIf(s.timestamp, s.event = 'onboarding_start' AND s.timestamp >= i.installed_at AND s.timestamp < i.installed_at + INTERVAL 7 DAY) AS started_at,
    maxIf(s.timestamp, s.event = 'onboarding_complete' AND s.timestamp >= i.installed_at AND s.timestamp < i.installed_at + INTERVAL 7 DAY) AS completed_at,
    countIf(s.event = 'first_core_loop_complete' AND s.timestamp >= i.installed_at AND s.timestamp < i.installed_at + INTERVAL 7 DAY) AS core_loops
  FROM installs i LEFT JOIN steps s ON i.install_id = s.install_id
  WHERE i.installed_at <= now() - INTERVAL 7 DAY
  GROUP BY i.install_id
)
SELECT count() AS installs, countIf(started_at > toDateTime(0)) AS started,
  countIf(started_at > toDateTime(0) AND completed_at >= started_at) AS completed,
  countIf(core_loops > 0) AS activated_independently
FROM outcomes`;

function surfaceFunnel(kind: string, impression: string, conversion: string) {
  return `WITH impressions AS (
  SELECT ${install} AS install_id, ${opportunity} AS opportunity_id, min(timestamp) AS viewed_at
  FROM events WHERE event = '${impression}' AND properties.surface_kind = '${kind}'
    AND timestamp >= now() - INTERVAL 30 DAY AND notEmpty(${install}) AND notEmpty(${opportunity})
  GROUP BY install_id, opportunity_id
), conversions AS (
  SELECT ${install} AS install_id, ${opportunity} AS opportunity_id, timestamp
  FROM events WHERE event = '${conversion}' AND properties.surface_kind = '${kind}'
    AND timestamp >= now() - INTERVAL 30 DAY AND notEmpty(${install}) AND notEmpty(${opportunity})${conversion === "purchase_completed" ? ` AND ${productionReceipt}` : ""}
), outcomes AS (
  SELECT i.install_id AS install_id, i.opportunity_id AS opportunity_id,
    countIf(c.timestamp >= i.viewed_at AND c.timestamp < i.viewed_at + INTERVAL 48 HOUR) AS conversions
  FROM impressions i LEFT JOIN conversions c ON i.install_id = c.install_id AND i.opportunity_id = c.opportunity_id
  WHERE i.viewed_at <= now() - INTERVAL 48 HOUR
  GROUP BY i.install_id, i.opportunity_id
)
SELECT count() AS impressions, countIf(conversions > 0) AS converted,
  round(100.0 * converted / nullIf(impressions, 0), 2) AS conversion_pct
FROM outcomes`;
}

const experiments = `WITH exposures AS (
  SELECT ${install} AS install_id, toString(properties.experiment_id) AS experiment_id,
    any(toString(properties.variant_id)) AS variant, min(timestamp) AS exposed_at
  FROM events WHERE event = 'experiment_exposure' AND timestamp >= now() - INTERVAL 30 DAY
    AND properties.assignment_source IN ('local_hash', 'remote_config')
    AND notEmpty(${install}) AND notEmpty(toString(properties.experiment_id)) AND notEmpty(toString(properties.variant_id))
  GROUP BY install_id, experiment_id
  HAVING uniqExact(toString(properties.variant_id)) = 1
), ${purchases}, outcomes AS (
  SELECT e.install_id AS install_id, e.experiment_id AS experiment_id, e.variant AS variant,
    e.exposed_at AS exposed_at,
    countIf(p.purchased_at >= e.exposed_at AND p.purchased_at < e.exposed_at + INTERVAL 48 HOUR) AS purchases,
    sumIf(p.cents, p.purchased_at >= e.exposed_at AND p.purchased_at < e.exposed_at + INTERVAL 48 HOUR) AS cents
  FROM exposures e LEFT JOIN purchases p ON e.install_id = p.install_id
  GROUP BY e.install_id, e.experiment_id, e.variant, e.exposed_at
), engagement AS (
  SELECT e.install_id AS install_id, e.experiment_id AS experiment_id,
    countIf(a.event IN ('app_open', 'app_foreground', 'session_start') AND a.timestamp > e.exposed_at AND a.timestamp < e.exposed_at + INTERVAL 48 HOUR) AS returns
  FROM exposures e LEFT JOIN (
    SELECT ${install} AS install_id, event, timestamp FROM events
    WHERE event IN ('app_open', 'app_foreground', 'session_start') AND timestamp >= now() - INTERVAL 30 DAY
      AND notEmpty(${install})
  ) a ON e.install_id = a.install_id
  GROUP BY e.install_id, e.experiment_id
)
SELECT o.experiment_id AS experiment_id, o.variant AS variant, max(exposed_at) AS last_enrolled_at, count() AS exposed,
  countIf(exposed_at <= now() - INTERVAL 48 HOUR) AS mature,
  round(100.0 * countIf(exposed_at <= now() - INTERVAL 48 HOUR AND purchases > 0) / nullIf(mature, 0), 2) AS purchaser_cvr_pct,
  round(100.0 * countIf(exposed_at <= now() - INTERVAL 48 HOUR AND g.returns > 0) / nullIf(mature, 0), 2) AS return_cvr_pct,
  round(sumIf(cents, exposed_at <= now() - INTERVAL 48 HOUR) / 100.0 / nullIf(mature, 0), 2) AS gross_arpu_usd
FROM outcomes o LEFT JOIN engagement g ON o.install_id = g.install_id AND o.experiment_id = g.experiment_id
GROUP BY o.experiment_id, o.variant ORDER BY last_enrolled_at DESC, experiment_id, variant LIMIT 100`;

export function dashboardSpec(game: string, name = game) {
  const tag = `paprika-game-${game}`;
  const tile = (id: string, name: string, description: string, query: string) => ({
    name, description, tags: [`${tag}-${id}`],
    query: { kind: "DataVisualizationNode", source: { kind: "HogQLQuery", query }, display: "ActionsTable" },
  });
  return {
    dashboard: { name: `${name} | Game overview`, tags: [tag], description: "Managed by the paprika3d game telemetry dashboard script. Install-scoped metrics; see tile descriptions for windows." },
    insights: [
      tile("cvr", "Install → verified purchase CVR", "First 7 days from install, using mature installs from the last 60 days.", `${purchaseCohort}
SELECT count() AS installs, countIf(purchases > 0) AS purchasers,
  round(100.0 * purchasers / nullIf(installs, 0), 2) AS conversion_pct FROM outcomes`),
      tile("revenue", "Gross purchase revenue and ARPU (USD)", "First 7 days, same cohort as install CVR. Includes zero-purchase installs; not net revenue.", `${purchaseCohort}
SELECT round(sum(cents) / 100.0, 2) AS gross_revenue_usd,
  round(sum(cents) / 100.0 / nullIf(count(), 0), 2) AS gross_arpu_usd FROM outcomes`),
      tile("retention", "D1 / D7 / D30 retention", "Exact UTC-day return; only fully observed install cohorts in the last 60 days.", retention),
      tile("onboarding", "Onboarding funnel", "Mature 7-day install cohort: install → start → complete. Activation is reported separately.", onboarding),
      tile("paywall", "Paywall: impression → purchase", "Verified purchases attributed to the paywall within 48 hours.", surfaceFunnel("paywall", "paywall_view", "purchase_completed")),
      tile("offer", "Surfaced offer: impression → purchase", "Verified purchases attributed to the offer within 48 hours.", surfaceFunnel("surfaced_offer", "surfaced_offer_view", "purchase_completed")),
      tile("reengagement", "Reengagement modal: impression → accept", "Acceptances with the same opportunity ID within 48 hours.", surfaceFunnel("reengagement_modal", "reengagement_modal_view", "reengagement_modal_accept")),
      tile("push", "Push: confirmed delivery → open", "Only confirmed deliveries; absent delivery receipts mean impression CVR is unavailable.", surfaceFunnel("push_notification", "push_notification_deliver", "push_notification_open")),
      tile("experiments", "Recent experiments by variant", "Last 30 days of exposures and mature 48-hour purchase and return results. Descriptive, not a promotion decision.", experiments),
    ],
  };
}
