// Ordered onboarding funnel state machine with strict step invariants, per-step timing,
// retry/skip/abandon capture, durable completion guard, and first-core-loop activation hooks.

import type { StorageAdapter, TelemetryClient } from "./telemetry.ts";
import { MemoryStorage } from "./telemetry.ts";

export interface OnboardingStepSpec {
  readonly index: number;
  readonly id: string;
  readonly required: boolean;
  readonly skippable: boolean;
}

export interface OnboardingState {
  funnelVersion: string;
  started: boolean;
  completed: boolean;
  currentStepIndex: number;
  currentStepId: string | null;
  completedSteps: string[];
  skippedSteps: string[];
  firstCoreLoopCompleted: boolean;
}

export interface OnboardingFunnelConfig {
  client: TelemetryClient;
  steps: readonly OnboardingStepSpec[];
  funnelVersion: string;
  storage?: StorageAdapter;
  storagePrefix?: string;
  strict?: boolean;
  now?: () => number;
}

export class OnboardingFunnel {
  private readonly client: TelemetryClient;
  private readonly steps: readonly OnboardingStepSpec[];
  private readonly stepById: Map<string, OnboardingStepSpec>;
  private readonly funnelVersion: string;
  private readonly storage: StorageAdapter;
  private readonly prefix: string;
  private readonly strict: boolean;
  private readonly now: () => number;

  private started = false;
  private completed = false;
  private startedAtMs = 0;
  private installStartMs = 0;
  private currentStep: OnboardingStepSpec | null = null;
  private highestCompletedIndex = -1;
  private viewedAtMs = new Map<string, number>();
  private interacted = new Set<string>();
  private attempts = new Map<string, number>();
  private completedSteps = new Set<string>();
  private skippedSteps = new Set<string>();
  private coreLoopStartedAtMs: number | null = null;
  private firstCoreLoopCompleted = false;

  constructor(config: OnboardingFunnelConfig) {
    this.client = config.client;
    this.steps = [...config.steps].sort((a, b) => a.index - b.index);
    this.stepById = new Map(this.steps.map((s) => [s.id, s]));
    this.funnelVersion = config.funnelVersion;
    this.storage = config.storage ?? new MemoryStorage();
    this.prefix = config.storagePrefix ?? "paprika_onboarding_v1";
    this.strict = config.strict ?? false;
    this.now = config.now ?? (() => Date.now());
    this.client.setFunnelVersion(this.funnelVersion);
  }

  async hydrate(): Promise<void> {
    const done = await this.storage.getItem(`${this.prefix}:done:${this.funnelVersion}`);
    this.completed = done === "1";
    const coreDone = await this.storage.getItem(`${this.prefix}:core_done`);
    this.firstCoreLoopCompleted = coreDone === "1";
    const installTs = await this.storage.getItem(`${this.prefix}:install_ts`);
    if (installTs && Number.isFinite(Number(installTs))) {
      this.installStartMs = Number(installTs);
    } else {
      this.installStartMs = this.now();
      await this.storage.setItem(`${this.prefix}:install_ts`, String(this.installStartMs));
    }
  }

  start(entryPoint = "cold_start"): void {
    if (this.completed || this.started) return;
    this.started = true;
    this.startedAtMs = this.now();
    if (!this.installStartMs) this.installStartMs = this.startedAtMs;
    this.client.track("onboarding_start", {
      funnel_version: this.funnelVersion,
      total_steps: this.steps.length,
      entry_point: entryPoint,
    });
  }

  viewStep(stepId: string): void {
    if (this.completed) return;
    if (!this.started) this.start("implicit_step_view");
    const step = this.requireStep(stepId);
    if (!step) return;
    if (this.completedSteps.has(step.id) || this.skippedSteps.has(step.id)) return;
    if (this.viewedAtMs.has(step.id)) return;

    const nowMs = this.now();
    this.currentStep = step;
    this.viewedAtMs.set(step.id, nowMs);
    this.attempts.set(step.id, 1);
    this.client.track("onboarding_step_view", {
      funnel_version: this.funnelVersion,
      step_index: step.index,
      step_id: step.id,
      time_since_install_ms: Math.max(0, nowMs - this.installStartMs),
    });
  }

  interactStep(stepId: string, action: string): void {
    if (this.completed) return;
    const step = this.requireViewedStep(stepId, "interactStep");
    if (!step || this.interacted.has(step.id)) return;
    this.interacted.add(step.id);
    const viewedAt = this.viewedAtMs.get(step.id) ?? this.now();
    this.client.track("onboarding_step_interact", {
      funnel_version: this.funnelVersion,
      step_index: step.index,
      step_id: step.id,
      action,
      latency_ms: Math.max(0, this.now() - viewedAt),
    });
  }

  failStep(stepId: string, reason: string): void {
    if (this.completed) return;
    const step = this.requireViewedStep(stepId, "failStep");
    if (!step) return;
    const nextAttempt = (this.attempts.get(step.id) ?? 1) + 1;
    this.attempts.set(step.id, nextAttempt);
    this.client.track("onboarding_step_fail", {
      funnel_version: this.funnelVersion,
      step_index: step.index,
      step_id: step.id,
      reason,
      attempt_count: nextAttempt,
    });
  }

  completeStep(stepId: string): void {
    if (this.completed) return;
    const step = this.requireViewedStep(stepId, "completeStep");
    if (!step || this.completedSteps.has(step.id)) return;
    if (step.index < this.highestCompletedIndex) {
      this.failInvariant(`Non-monotonic step completion: "${stepId}" (index ${step.index}) < ${this.highestCompletedIndex}`);
      return;
    }

    const nowMs = this.now();
    const viewedAt = this.viewedAtMs.get(step.id) ?? nowMs;
    this.completedSteps.add(step.id);
    this.highestCompletedIndex = Math.max(this.highestCompletedIndex, step.index);
    this.client.track("onboarding_step_complete", {
      funnel_version: this.funnelVersion,
      step_index: step.index,
      step_id: step.id,
      duration_ms: Math.max(0, nowMs - viewedAt),
      attempt_count: this.attempts.get(step.id) ?? 1,
      skipped: false,
    });
    this.checkCompletion();
  }

  skipStep(stepId: string, reason = "user_skip"): void {
    if (this.completed) return;
    const step = this.requireViewedStep(stepId, "skipStep");
    if (!step) return;
    if (!step.skippable) {
      this.failInvariant(`Step "${stepId}" is not skippable`);
      return;
    }
    if (this.skippedSteps.has(step.id) || this.completedSteps.has(step.id)) return;

    const nowMs = this.now();
    const viewedAt = this.viewedAtMs.get(step.id) ?? nowMs;
    this.skippedSteps.add(step.id);
    this.highestCompletedIndex = Math.max(this.highestCompletedIndex, step.index);
    this.client.track("onboarding_step_skip", {
      funnel_version: this.funnelVersion,
      step_index: step.index,
      step_id: step.id,
      duration_ms: Math.max(0, nowMs - viewedAt),
      reason,
    });
    this.checkCompletion();
  }

  abandon(exitReason: string): void {
    if (!this.started || this.completed) return;
    this.client.track("onboarding_abandon", {
      funnel_version: this.funnelVersion,
      last_completed_step_index: this.highestCompletedIndex,
      current_step_index: this.currentStep?.index ?? -1,
      current_step_id: this.currentStep?.id ?? "none",
      elapsed_ms: Math.max(0, this.now() - this.startedAtMs),
      exit_reason: exitReason,
    });
  }

  startFirstCoreLoop(mode = "default"): void {
    if (this.firstCoreLoopCompleted || this.coreLoopStartedAtMs !== null) return;
    const nowMs = this.now();
    this.coreLoopStartedAtMs = nowMs;
    this.client.track("first_core_loop_start", {
      mode,
      time_since_install_ms: Math.max(0, nowMs - (this.installStartMs || nowMs)),
    });
  }

  completeFirstCoreLoop(outcome: "win" | "lose" | "quit", score: number, mode = "default"): void {
    if (this.firstCoreLoopCompleted) return;
    const nowMs = this.now();
    const startMs = this.coreLoopStartedAtMs ?? nowMs;
    this.firstCoreLoopCompleted = true;
    void this.storage.setItem(`${this.prefix}:core_done`, "1");
    this.client.track("first_core_loop_complete", {
      mode,
      outcome,
      score,
      duration_ms: Math.max(0, nowMs - startMs),
      time_since_install_ms: Math.max(0, nowMs - (this.installStartMs || nowMs)),
    });
  }

  getState(): OnboardingState {
    return {
      funnelVersion: this.funnelVersion,
      started: this.started,
      completed: this.completed,
      currentStepIndex: this.currentStep?.index ?? -1,
      currentStepId: this.currentStep?.id ?? null,
      completedSteps: [...this.completedSteps],
      skippedSteps: [...this.skippedSteps],
      firstCoreLoopCompleted: this.firstCoreLoopCompleted,
    };
  }

  private checkCompletion(): void {
    const allRequiredDone = this.steps
      .filter((s) => s.required)
      .every((s) => this.completedSteps.has(s.id));
    const lastStep = this.steps[this.steps.length - 1];
    const reachedEnd = !lastStep || this.completedSteps.has(lastStep.id) || this.skippedSteps.has(lastStep.id);
    if (allRequiredDone && reachedEnd && !this.completed) {
      this.completed = true;
      void this.storage.setItem(`${this.prefix}:done:${this.funnelVersion}`, "1");
      this.client.track("onboarding_complete", {
        funnel_version: this.funnelVersion,
        total_duration_ms: Math.max(0, this.now() - this.startedAtMs),
        steps_completed: this.completedSteps.size,
        steps_skipped: this.skippedSteps.size,
      });
    }
  }

  private requireStep(stepId: string): OnboardingStepSpec | null {
    const step = this.stepById.get(stepId);
    if (!step) {
      this.failInvariant(`Unknown onboarding step "${stepId}"`);
      return null;
    }
    return step;
  }

  private requireViewedStep(stepId: string, op: string): OnboardingStepSpec | null {
    const step = this.requireStep(stepId);
    if (!step) return null;
    if (!this.viewedAtMs.has(step.id)) {
      this.failInvariant(`${op}("${stepId}") called before viewStep("${stepId}")`);
      return null;
    }
    return step;
  }

  private failInvariant(message: string): void {
    if (this.strict) throw new Error(message);
  }
}
