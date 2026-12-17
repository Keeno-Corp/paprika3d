// Live-feedback statistical evaluator for ongoing agent hillclimbing against CVR,
// retention (D1-D90), and monetization (ARPU/ARPPU) with SRM, data-quality, and guardrail gates.

export type MetricKind = "proportion" | "continuous";
export type GoalDirection = "maximize" | "minimize";
export type GuardrailOp = "min_value" | "max_value" | "min_delta" | "max_delta";

export type HillclimbVerdict =
  | "PROMOTE"
  | "ROLLBACK"
  | "KEEP_RUNNING"
  | "BLOCKED_DATA_QUALITY"
  | "BLOCKED_SRM";

export interface GuardrailSpec {
  metric: string;
  op: GuardrailOp;
  limit: number;
}

export interface GoalSpec {
  experimentId: string;
  primary: {
    metric: string;
    kind: MetricKind;
    direction: GoalDirection;
    minRelativeLift: number;
    alpha?: number;
  };
  minSamplePerArm: number;
  minCohortMaturityDays: number;
  expectedSplit: { control: number; treatment: number };
  dataQuality?: {
    maxDuplicateRate?: number;
    maxSchemaErrorRate?: number;
    srmAlpha?: number;
  };
  guardrails: readonly GuardrailSpec[];
}

export interface VariantMetrics {
  n: number;
  /** For proportion metrics (e.g. onboarding_cvr, paywall_cvr, d1_retention): success counts by metric name. */
  successes?: Record<string, number>;
  /** For continuous metrics (e.g. arpu_cents, session_ms): mean and sample standard deviation. */
  continuous?: Record<string, { mean: number; sd: number }>;
  /** Guardrail values (e.g. d1_retention, client_error_rate, fps_p10). */
  guardrails?: Record<string, number>;
}

export interface MetricSnapshot {
  experimentId: string;
  capturedAtUtc: string;
  cohortMaturityDays: number;
  dataQuality: {
    duplicateRate: number;
    schemaErrorRate: number;
    missingIdentityRows: number;
  };
  control: VariantMetrics;
  treatment: VariantMetrics;
}

export interface StatTestResult {
  controlValue: number;
  treatmentValue: number;
  absoluteDiff: number;
  relativeLift: number;
  pValue: number;
  ci95: [number, number];
}

export interface EvaluationReport {
  verdict: HillclimbVerdict;
  reasons: string[];
  srmPValue: number;
  primary: StatTestResult | null;
  failedGuardrails: string[];
}

/** Standard normal survival function approximation (Abramowitz & Stegun 7.1.26). */
function erf(x: number): number {
  const sign = x < 0 ? -1 : 1;
  const ax = Math.abs(x);
  const t = 1 / (1 + 0.3275911 * ax);
  const y = 1 - (((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t) * Math.exp(-ax * ax);
  return sign * y;
}

function twoSidedNormalP(z: number): number {
  if (!Number.isFinite(z)) return 1;
  return Math.max(0, Math.min(1, 1 - erf(Math.abs(z) / Math.SQRT2)));
}

/** 1-df chi-square survival function for Sample Ratio Mismatch detection. */
export function srmChiSquare(
  controlN: number,
  treatmentN: number,
  expectedControlShare = 0.5,
): { chi2: number; pValue: number } {
  const total = controlN + treatmentN;
  if (total <= 0) return { chi2: 0, pValue: 1 };
  const expC = total * expectedControlShare;
  const expT = total * (1 - expectedControlShare);
  if (expC <= 0 || expT <= 0) return { chi2: 0, pValue: 1 };
  const chi2 = ((controlN - expC) ** 2) / expC + ((treatmentN - expT) ** 2) / expT;
  // For df = 1, P(Chi2 >= x) = erfc(sqrt(x / 2)) = twoSidedNormalP(sqrt(x)).
  return { chi2, pValue: twoSidedNormalP(Math.sqrt(chi2)) };
}

export function twoProportionZTest(
  cSuccess: number,
  cN: number,
  tSuccess: number,
  tN: number,
): StatTestResult {
  const pC = cN > 0 ? cSuccess / cN : 0;
  const pT = tN > 0 ? tSuccess / tN : 0;
  const diff = pT - pC;
  const relLift = pC > 0 ? diff / pC : 0;
  const pooled = (cSuccess + tSuccess) / Math.max(1, cN + tN);
  const sePooled = Math.sqrt(Math.max(0, pooled * (1 - pooled) * (1 / Math.max(1, cN) + 1 / Math.max(1, tN))));
  const z = sePooled > 0 ? diff / sePooled : 0;
  const seUnpooled = Math.sqrt(
    Math.max(0, (pC * (1 - pC)) / Math.max(1, cN) + (pT * (1 - pT)) / Math.max(1, tN)),
  );
  return {
    controlValue: pC,
    treatmentValue: pT,
    absoluteDiff: diff,
    relativeLift: relLift,
    pValue: twoSidedNormalP(z),
    ci95: [diff - 1.96 * seUnpooled, diff + 1.96 * seUnpooled],
  };
}

export function welchTTest(
  cMean: number,
  cSd: number,
  cN: number,
  tMean: number,
  tSd: number,
  tN: number,
): StatTestResult {
  const diff = tMean - cMean;
  const relLift = Math.abs(cMean) > 1e-12 ? diff / Math.abs(cMean) : 0;
  const se = Math.sqrt((cSd * cSd) / Math.max(1, cN) + (tSd * tSd) / Math.max(1, tN));
  const t = se > 0 ? diff / se : 0;
  return {
    controlValue: cMean,
    treatmentValue: tMean,
    absoluteDiff: diff,
    relativeLift: relLift,
    pValue: twoSidedNormalP(t),
    ci95: [diff - 1.96 * se, diff + 1.96 * se],
  };
}

export function evaluateExperiment(snapshot: MetricSnapshot, goal: GoalSpec): EvaluationReport {
  const reasons: string[] = [];
  const failedGuardrails: string[] = [];
  const maxDup = goal.dataQuality?.maxDuplicateRate ?? 0.01;
  const maxErr = goal.dataQuality?.maxSchemaErrorRate ?? 0.005;
  const srmAlpha = goal.dataQuality?.srmAlpha ?? 0.001;
  const alpha = goal.primary.alpha ?? 0.05;

  // 1. Data-quality gate
  if (snapshot.dataQuality.duplicateRate > maxDup) {
    reasons.push(`duplicateRate ${(snapshot.dataQuality.duplicateRate * 100).toFixed(2)}% > ${(maxDup * 100).toFixed(2)}%`);
  }
  if (snapshot.dataQuality.schemaErrorRate > maxErr) {
    reasons.push(`schemaErrorRate ${(snapshot.dataQuality.schemaErrorRate * 100).toFixed(2)}% > ${(maxErr * 100).toFixed(2)}%`);
  }
  if (snapshot.dataQuality.missingIdentityRows > 0) {
    reasons.push(`missingIdentityRows = ${snapshot.dataQuality.missingIdentityRows}`);
  }
  const srm = srmChiSquare(snapshot.control.n, snapshot.treatment.n, goal.expectedSplit.control);
  if (reasons.length > 0) {
    return { verdict: "BLOCKED_DATA_QUALITY", reasons, srmPValue: srm.pValue, primary: null, failedGuardrails };
  }

  // 2. Sample Ratio Mismatch gate
  if (snapshot.control.n + snapshot.treatment.n >= 50 && srm.pValue < srmAlpha) {
    return {
      verdict: "BLOCKED_SRM",
      reasons: [`SRM detected (control=${snapshot.control.n}, treatment=${snapshot.treatment.n}, p=${srm.pValue.toExponential(2)})`],
      srmPValue: srm.pValue,
      primary: null,
      failedGuardrails,
    };
  }

  // 3. Guardrail gate (evaluated even before minSamplePerArm so severe regressions roll back fast)
  for (const g of goal.guardrails) {
    const tVal = snapshot.treatment.guardrails?.[g.metric];
    const cVal = snapshot.control.guardrails?.[g.metric];
    if (tVal === undefined) continue;
    const delta = cVal !== undefined ? tVal - cVal : 0;
    const breached =
      (g.op === "min_value" && tVal < g.limit) ||
      (g.op === "max_value" && tVal > g.limit) ||
      (g.op === "min_delta" && cVal !== undefined && delta < g.limit) ||
      (g.op === "max_delta" && cVal !== undefined && delta > g.limit);
    if (breached) {
      failedGuardrails.push(`${g.metric} (${g.op} ${g.limit}, treatment=${tVal}, control=${cVal ?? "n/a"})`);
    }
  }

  // 4. Primary metric test
  let primary: StatTestResult;
  if (goal.primary.kind === "proportion") {
    const cS = snapshot.control.successes?.[goal.primary.metric] ?? 0;
    const tS = snapshot.treatment.successes?.[goal.primary.metric] ?? 0;
    primary = twoProportionZTest(cS, snapshot.control.n, tS, snapshot.treatment.n);
  } else {
    const c = snapshot.control.continuous?.[goal.primary.metric] ?? { mean: 0, sd: 0 };
    const t = snapshot.treatment.continuous?.[goal.primary.metric] ?? { mean: 0, sd: 0 };
    primary = welchTTest(c.mean, c.sd, snapshot.control.n, t.mean, t.sd, snapshot.treatment.n);
  }

  if (failedGuardrails.length > 0) {
    return {
      verdict: "ROLLBACK",
      reasons: [`Guardrail breached: ${failedGuardrails.join("; ")}`],
      srmPValue: srm.pValue,
      primary,
      failedGuardrails,
    };
  }

  // 5. Maturity and sample size gate
  if (snapshot.cohortMaturityDays < goal.minCohortMaturityDays) {
    reasons.push(`cohortMaturityDays ${snapshot.cohortMaturityDays} < ${goal.minCohortMaturityDays}`);
  }
  if (snapshot.control.n < goal.minSamplePerArm || snapshot.treatment.n < goal.minSamplePerArm) {
    reasons.push(`sample size (${snapshot.control.n}/${snapshot.treatment.n}) < minSamplePerArm (${goal.minSamplePerArm})`);
  }
  if (reasons.length > 0) {
    return { verdict: "KEEP_RUNNING", reasons, srmPValue: srm.pValue, primary, failedGuardrails };
  }

  // 6. Statistical decision
  const signedLift = goal.primary.direction === "maximize" ? primary.relativeLift : -primary.relativeLift;
  if (primary.pValue < alpha && signedLift >= goal.primary.minRelativeLift) {
    return {
      verdict: "PROMOTE",
      reasons: [`${goal.primary.metric} lift ${(signedLift * 100).toFixed(2)}% (p=${primary.pValue.toFixed(4)})`],
      srmPValue: srm.pValue,
      primary,
      failedGuardrails,
    };
  }
  if (primary.pValue < alpha && signedLift < 0) {
    return {
      verdict: "ROLLBACK",
      reasons: [`${goal.primary.metric} regressed ${(signedLift * 100).toFixed(2)}% (p=${primary.pValue.toFixed(4)})`],
      srmPValue: srm.pValue,
      primary,
      failedGuardrails,
    };
  }
  return {
    verdict: "KEEP_RUNNING",
    reasons: [`Not yet significant (lift=${(signedLift * 100).toFixed(2)}%, p=${primary.pValue.toFixed(4)})`],
    srmPValue: srm.pValue,
    primary,
    failedGuardrails,
  };
}
