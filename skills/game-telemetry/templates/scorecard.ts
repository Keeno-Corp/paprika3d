// Data-only prototype & shipped-game decision scorecard for human go/no-go review.
// Contains no hardcoded genre presets or automated kill thresholds: all go/no-go criteria are defined by a human given live data.

import type { TunableSurface } from "./tunables.ts";

export interface PrototypeMetrics {
  gameId: string;
  buildVersion: string;
  capturedAtUtc: string;
  installs: number;
  cohortAgeDays: number;
  // Day-0 same-day hook signal
  d0PlaytimeMedianMin?: number;
  d0PlaytimeP75Min?: number;
  d0SessionsPerUser?: number;
  survival1mRate?: number;
  survival5mRate?: number;
  survival15mRate?: number;
  onboardingCvr?: number;
  instantRetryRate?: number;
  stuckRate?: number;
  rageQuitRate?: number;
  microSurveyPositiveRate?: number;
  // Retention
  d1Retention?: number;
  d3Retention?: number;
  d7Retention?: number;
  d30Retention?: number;
  d60Retention?: number;
  d90Retention?: number;
  // Acquisition, virality & verified net monetization
  cpiUsd?: number;
  d7Roas?: number;
  verifiedNetArpuD7Usd?: number;
  kFactor?: number;
  organicReturnShare?: number;
}

/** Optional threshold explicitly supplied by a human reviewer for a specific review. */
export interface HumanCriterion {
  metric: keyof PrototypeMetrics;
  op: "gte" | "lte";
  target: number;
  label?: string;
  relatedSurfaces?: readonly TunableSurface[];
}

export interface CriterionCheck {
  metric: string;
  label: string;
  op: "gte" | "lte";
  target: number;
  observed: number | null;
  status: "met" | "missed" | "missing";
  relatedSurfaces: readonly TunableSurface[];
}

export interface DecisionScorecard {
  gameId: string;
  buildVersion: string;
  capturedAtUtc: string;
  installs: number;
  cohortAgeDays: number;
  observed: Record<string, number>;
  missing: string[];
  /** Evaluations of any criteria explicitly provided by a human reviewer (empty if none supplied). */
  criteriaChecks: CriterionCheck[];
  /** Surfaces linked to any human-supplied criteria that were missed. */
  surfacesToInspect: TunableSurface[];
}

const TRACKED_METRICS: readonly (keyof PrototypeMetrics)[] = [
  "d0PlaytimeMedianMin",
  "d0PlaytimeP75Min",
  "d0SessionsPerUser",
  "survival1mRate",
  "survival5mRate",
  "survival15mRate",
  "onboardingCvr",
  "instantRetryRate",
  "stuckRate",
  "rageQuitRate",
  "microSurveyPositiveRate",
  "d1Retention",
  "d3Retention",
  "d7Retention",
  "d30Retention",
  "d60Retention",
  "d90Retention",
  "cpiUsd",
  "d7Roas",
  "verifiedNetArpuD7Usd",
  "kFactor",
  "organicReturnShare",
];

/**
 * Assemble a factual, preset-free scorecard from live metrics for human go/no-go review.
 * Optionally checks human-supplied criteria without issuing an automated kill verdict.
 */
export function buildDecisionScorecard(
  metrics: PrototypeMetrics,
  humanCriteria: readonly HumanCriterion[] = [],
): DecisionScorecard {
  const observed: Record<string, number> = {};
  const missing: string[] = [];

  for (const key of TRACKED_METRICS) {
    const val = metrics[key];
    if (typeof val === "number" && Number.isFinite(val)) {
      observed[String(key)] = val;
    } else {
      missing.push(String(key));
    }
  }

  const criteriaChecks: CriterionCheck[] = [];
  const surfaceSet = new Set<TunableSurface>();

  for (const c of humanCriteria) {
    const raw = metrics[c.metric];
    const label = c.label ?? String(c.metric);
    const surfaces = c.relatedSurfaces ?? [];
    if (typeof raw !== "number" || !Number.isFinite(raw)) {
      criteriaChecks.push({
        metric: String(c.metric),
        label,
        op: c.op,
        target: c.target,
        observed: null,
        status: "missing",
        relatedSurfaces: surfaces,
      });
      continue;
    }
    const met = c.op === "gte" ? raw >= c.target : raw <= c.target;
    criteriaChecks.push({
      metric: String(c.metric),
      label,
      op: c.op,
      target: c.target,
      observed: raw,
      status: met ? "met" : "missed",
      relatedSurfaces: surfaces,
    });
    if (!met) {
      for (const s of surfaces) surfaceSet.add(s);
    }
  }

  return {
    gameId: metrics.gameId,
    buildVersion: metrics.buildVersion,
    capturedAtUtc: metrics.capturedAtUtc,
    installs: metrics.installs,
    cohortAgeDays: metrics.cohortAgeDays,
    observed,
    missing,
    criteriaChecks,
    surfacesToInspect: Array.from(surfaceSet),
  };
}

/** Render a compact Markdown summary table of observed metrics for human review. */
export function formatScorecardMarkdown(card: DecisionScorecard): string {
  const lines: string[] = [
    `# Scorecard: ${card.gameId} (${card.buildVersion})`,
    `Captured: ${card.capturedAtUtc} | Installs: ${card.installs} | Cohort age: ${card.cohortAgeDays}d`,
    "",
    "| Metric | Observed |",
    "|---|---|",
  ];
  for (const [k, v] of Object.entries(card.observed)) {
    lines.push(`| ${k} | ${v} |`);
  }
  if (card.criteriaChecks.length > 0) {
    lines.push("", "| Human Criterion | Target | Observed | Status |", "|---|---|---|---|");
    for (const c of card.criteriaChecks) {
      lines.push(`| ${c.label} | ${c.op} ${c.target} | ${c.observed ?? "n/a"} | ${c.status} |`);
    }
  }
  return lines.join("\n");
}
