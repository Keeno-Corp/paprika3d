// Copy-ready automated telemetry pipeline test suite (runs with `bun test`; swap the `bun:test` import to `vitest` if using Vitest).
// Run on every commit and in CI to verify schema validation, PII blocking, offline durability,
// retry/backoff, PostHog /batch/ delivery, onboarding funnel invariants, and hillclimbing gates.

import { describe, expect, test } from "bun:test";
import { ExperimentManager } from "./experiments.ts";
import { evaluateExperiment, type GoalSpec, type MetricSnapshot } from "./hillclimb.ts";
import { OnboardingFunnel, type OnboardingStepSpec } from "./onboarding-funnel.ts";
import {
  createPostHogTransport,
  MemoryStorage,
  TelemetryClient,
  TestTransport,
} from "./telemetry.ts";

const STEPS: readonly OnboardingStepSpec[] = [
  { index: 0, id: "welcome", required: true, skippable: false },
  { index: 1, id: "first_move", required: true, skippable: false },
  { index: 2, id: "att_prompt", required: false, skippable: true },
];

describe("telemetry pipeline", () => {
  test("validates schema, blocks PII and NaN, and tracks D1/D7/D30 cohort days", async () => {
    let nowMs = Date.parse("2026-12-01T10:00:00.000Z");
    const storage = new MemoryStorage();
    const transport = new TestTransport();
    const client = new TelemetryClient({
      transport,
      storage,
      platform: "web",
      appVersion: "1.0.0",
      strict: true,
      now: () => nowMs,
    });

    const first = await client.init();
    expect(first.isFirstLaunch).toBe(true);
    expect(() => client.track("BadName", {})).toThrow();
    expect(() => client.track("player_signup", { email: "redacted-value" })).toThrow(/PII/);
    expect(() => client.track("score_update", { score: Number.NaN })).toThrow(/non-finite/);

    // Advance 7 UTC days and start session 2 on the same install
    nowMs = Date.parse("2026-12-08T12:00:00.000Z");
    await client.flush();
    const client2 = new TelemetryClient({
      transport,
      storage,
      platform: "web",
      appVersion: "1.0.1",
      strict: true,
      now: () => nowMs,
    });
    const second = await client2.init();
    expect(second.isFirstLaunch).toBe(false);
    await client2.flush();

    const s2 = transport.events.find((e) => e.event_name === "session_start" && e.session_number === 2);
    expect(s2?.cohort_day_utc).toBe("2026-12-01");
    expect(s2?.days_since_install).toBe(7);
    expect(transport.duplicateIds).toEqual([]);
  });

  test("retries 503 with backoff, dead-letters 400, and survives offline reload", async () => {
    let nowMs = Date.parse("2026-12-01T10:00:00.000Z");
    const storage = new MemoryStorage();
    const transport = new TestTransport();
    const client = new TelemetryClient({
      transport,
      storage,
      platform: "ios",
      appVersion: "1.0.0",
      baseBackoffMs: 1_000,
      now: () => nowMs,
      random: () => 0.5,
    });
    await client.init();
    transport.queueStatus(503, 200);

    await client.flush();
    expect(client.getHealth().queued).toBe(2);
    expect(client.getHealth().retries).toBe(1);

    // Simulate reload from durable storage while events are still queued
    nowMs += 5_000;
    const reloaded = new TelemetryClient({
      transport,
      storage,
      platform: "ios",
      appVersion: "1.0.0",
      now: () => nowMs,
    });
    await reloaded.init();
    await reloaded.flush({ force: true });
    expect(transport.events.length).toBeGreaterThanOrEqual(3);

    // 400 permanent error must dead-letter instead of stalling
    transport.queueStatus(400);
    reloaded.track("purchase_failed", { sku: "starter_pack", reason_code: "store_error" });
    await reloaded.flush({ force: true });
    expect(reloaded.getHealth().queued).toBe(0);
    expect(reloaded.getHealth().failed).toBe(1);
  });

  test("PostHog transport formats /batch/ payload with distinct_id and uuid deduplication", async () => {
    const calls: Array<{ url: string; body: Record<string, unknown> }> = [];
    const transport = createPostHogTransport({
      apiKey: "phc_test_key",
      host: "https://us.i.posthog.com",
      fetchImpl: (async (url, init) => {
        calls.push({ url: String(url), body: JSON.parse(String(init?.body)) });
        return new Response("{}", { status: 200 });
      }) as typeof fetch,
    });
    const client = new TelemetryClient({ transport, platform: "web", appVersion: "1.0.0" });
    await client.init();
    await client.flush();

    expect(calls.length).toBe(1);
    expect(calls[0]!.url).toBe("https://us.i.posthog.com/batch/");
    expect(calls[0]!.body.api_key).toBe("phc_test_key");
    const batch = calls[0]!.body.batch as Array<Record<string, unknown>>;
    expect(batch.length).toBe(2);
    expect(typeof batch[0]!.uuid).toBe("string");
    expect(batch[0]!.distinct_id).toBe(client.getInstallId());
  });

  test("onboarding funnel enforces view-before-complete and emits activation once", async () => {
    let nowMs = 1_000;
    const transport = new TestTransport();
    const client = new TelemetryClient({ transport, platform: "web", appVersion: "1.0.0", strict: true, now: () => nowMs });
    await client.init();
    const funnel = new OnboardingFunnel({ client, steps: STEPS, funnelVersion: "v1", strict: true, now: () => nowMs });
    await funnel.hydrate();

    expect(() => funnel.completeStep("welcome")).toThrow(/before viewStep/);

    funnel.viewStep("welcome");
    nowMs += 400;
    funnel.interactStep("welcome", "tap_start");
    nowMs += 600;
    funnel.completeStep("welcome");

    funnel.viewStep("first_move");
    nowMs += 300;
    funnel.failStep("first_move", "wrong_direction");
    nowMs += 500;
    funnel.completeStep("first_move");

    funnel.viewStep("att_prompt");
    nowMs += 200;
    funnel.skipStep("att_prompt", "user_declined");

    funnel.startFirstCoreLoop("arcade");
    nowMs += 15_000;
    funnel.completeFirstCoreLoop("win", 1200, "arcade");
    await client.flush();

    const names = transport.events.map((e) => e.event_name);
    expect(names).toContain("onboarding_start");
    expect(names).toContain("onboarding_complete");
    expect(names).toContain("first_core_loop_complete");
    expect(names.filter((n) => n === "onboarding_complete").length).toBe(1);
  });

  test("experiments bucket deterministically and hillclimb evaluator gates SRM, guardrails, and lift", async () => {
    const transport = new TestTransport();
    const client = new TelemetryClient({ transport, platform: "web", appVersion: "1.0.0" });
    await client.init();
    const exps = new ExperimentManager(client, [
      { id: "exp_paywall_v2", variants: [{ id: "control", weight: 50 }, { id: "treatment", weight: 50 }] },
    ]);
    const v1 = exps.getVariant("exp_paywall_v2");
    const v2 = exps.getVariant("exp_paywall_v2");
    expect(v1).toBe(v2);
    await client.flush();
    expect(transport.events.filter((e) => e.event_name === "experiment_exposure").length).toBe(1);

    const goal: GoalSpec = {
      experimentId: "exp_paywall_v2",
      primary: { metric: "onboarding_cvr", kind: "proportion", direction: "maximize", minRelativeLift: 0.05 },
      minSamplePerArm: 300,
      minCohortMaturityDays: 1,
      expectedSplit: { control: 0.5, treatment: 0.5 },
      guardrails: [
        { metric: "d1_retention", op: "min_delta", limit: -0.02 },
        { metric: "client_error_rate", op: "max_value", limit: 0.01 },
      ],
    };

    const winning: MetricSnapshot = {
      experimentId: "exp_paywall_v2",
      capturedAtUtc: "2026-12-15T00:00:00.000Z",
      cohortMaturityDays: 3,
      dataQuality: { duplicateRate: 0.001, schemaErrorRate: 0, missingIdentityRows: 0 },
      control: { n: 500, successes: { onboarding_cvr: 200 }, guardrails: { d1_retention: 0.32, client_error_rate: 0.002 } },
      treatment: { n: 505, successes: { onboarding_cvr: 260 }, guardrails: { d1_retention: 0.33, client_error_rate: 0.002 } },
    };
    expect(evaluateExperiment(winning, goal).verdict).toBe("PROMOTE");

    const brokenGuardrail: MetricSnapshot = {
      ...winning,
      treatment: { ...winning.treatment, guardrails: { d1_retention: 0.25, client_error_rate: 0.002 } },
    };
    expect(evaluateExperiment(brokenGuardrail, goal).verdict).toBe("ROLLBACK");

    const srmBad: MetricSnapshot = {
      ...winning,
      control: { ...winning.control, n: 700 },
      treatment: { ...winning.treatment, n: 300 },
    };
    expect(evaluateExperiment(srmBad, goal).verdict).toBe("BLOCKED_SRM");
  });
});
