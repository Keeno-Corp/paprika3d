import type { GoalSpec, MetricSnapshot, VariantMetrics } from "../../game-telemetry/templates/hillclimb.ts";

export interface SurfaceMetricRow {
  installId: string;
  variant: "control" | "treatment";
  primary: number;
  guardrails: Record<string, number>;
}

function summarize(rows: SurfaceMetricRow[], goal: GoalSpec): VariantMetrics {
  const n = rows.length;
  if (!n) return { n };
  const mean = (values: readonly number[]) => values.reduce((sum, x) => sum + x, 0) / n;
  const values = rows.map(row => row.primary);
  const average = mean(values);
  const sd = n > 1 ? Math.sqrt(values.reduce((sum, x) => sum + (x - average) ** 2, 0) / (n - 1)) : 0;
  const metric = goal.primary.metric;
  return {
    n,
    ...(goal.primary.kind === "proportion"
      ? { successes: { [metric]: values.reduce((sum, x) => sum + x, 0) } }
      : { continuous: { [metric]: { mean: average, sd } } }),
    guardrails: Object.fromEntries(goal.guardrails.map(({ metric }) => [metric, mean(rows.map(row => row.guardrails[metric]!))])),
  };
}

export function surfaceSnapshot(
  goal: GoalSpec,
  window: Pick<MetricSnapshot, "capturedAtUtc" | "cohortMaturityDays" | "dataQuality">,
  rows: readonly SurfaceMetricRow[],
): MetricSnapshot {
  const { duplicateRate, schemaErrorRate, missingIdentityRows } = window.dataQuality;
  if (![duplicateRate, schemaErrorRate].every(rate => Number.isFinite(rate) && rate >= 0 && rate <= 1)
    || !Number.isSafeInteger(missingIdentityRows) || missingIdentityRows < 0
    || !Number.isFinite(window.cohortMaturityDays) || window.cohortMaturityDays < 0
    || !Number.isFinite(Date.parse(window.capturedAtUtc))) {
    throw new Error("Missing or invalid readout metadata");
  }
  const seen = new Set<string>();
  const arms: Record<SurfaceMetricRow["variant"], SurfaceMetricRow[]> = { control: [], treatment: [] };
  for (const row of rows) {
    if (!row.installId || seen.has(row.installId)) throw new Error("Expected one row per eligible install");
    if (row.variant !== "control" && row.variant !== "treatment") throw new Error("Expected control or treatment");
    if (!Number.isFinite(row.primary) || (goal.primary.kind === "proportion" && row.primary !== 0 && row.primary !== 1)) {
      throw new Error(`Invalid primary metric: ${goal.primary.metric}`);
    }
    for (const { metric } of goal.guardrails) {
      if (!Number.isFinite(row.guardrails[metric])) throw new Error(`Missing or invalid guardrail: ${metric}`);
    }
    seen.add(row.installId);
    arms[row.variant].push(row);
  }
  return { ...window, experimentId: goal.experimentId, control: summarize(arms.control, goal), treatment: summarize(arms.treatment, goal) };
}
