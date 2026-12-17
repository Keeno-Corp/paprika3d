// Early go/no-go signal helpers: acquisition attribution, Day-0 playtime survival milestones,
// instant-retry intent, stuck-state & rage-quit detection, 1-tap micro-surveys, virality, and verified net revenue schema.

import type { TelemetryClient } from "./telemetry.ts";

export interface AttributionInput {
  search?: string;
  referrer?: string;
  installReferrer?: string;
  skanConversionValue?: number;
  campaign?: string;
  creativeId?: string;
  adNetwork?: string;
  cpiEstimateUsd?: number;
}

/** Parse UTM / store attribution once per install and emit `attribution_captured`. */
export function captureAttribution(
  client: TelemetryClient,
  input: AttributionInput = {},
): Record<string, string | number | boolean> {
  const params = new URLSearchParams(input.search ?? "");
  const source = params.get("utm_source") ?? input.adNetwork ?? (input.referrer ? "web_referral" : "organic");
  const medium = params.get("utm_medium") ?? (source === "organic" ? "organic" : "paid");
  const campaign = params.get("utm_campaign") ?? input.campaign ?? "none";
  const creativeId = params.get("utm_content") ?? input.creativeId ?? "none";

  const props: Record<string, string | number | boolean> = {
    source,
    medium,
    campaign,
    creative_id: creativeId,
    is_paid: medium !== "organic",
  };
  if (typeof input.skanConversionValue === "number" && Number.isFinite(input.skanConversionValue)) {
    props.skan_cv = input.skanConversionValue;
  }
  if (typeof input.cpiEstimateUsd === "number" && Number.isFinite(input.cpiEstimateUsd)) {
    props.cpi_usd_est = input.cpiEstimateUsd;
  }
  if (input.installReferrer) {
    props.install_referrer = input.installReferrer.slice(0, 128);
  }
  client.track("attribution_captured", props);
  return props;
}

export interface SessionHookOptions {
  client: TelemetryClient;
  /** Playtime survival milestones in seconds (default: 60s, 300s, 900s, 1800s). */
  milestonesSec?: readonly number[];
  /** Seconds without progress in a level before emitting `player_stuck` (default: 20s). */
  stuckThresholdSec?: number;
  /** Window after a fail/stuck/paywall event where an abrupt exit counts as `rage_quit_suspected` (default: 10s). */
  rageQuitWindowSec?: number;
  now?: () => number;
}

/** Tracks Day-0 hook depth: survival milestones, instant-retry rate, stuck states, and rage-quit signals. */
export class SessionHookTracker {
  private readonly client: TelemetryClient;
  private readonly milestones: readonly number[];
  private readonly stuckThresholdMs: number;
  private readonly rageQuitWindowMs: number;
  private readonly now: () => number;

  private readonly emittedMilestones = new Set<number>();
  private activeMs = 0;
  private lastTickMs: number;
  private lastProgressMs: number;
  private stuckEmittedForContext: string | null = null;
  private lastFriction: { reason: string; atMs: number; context: string } | null = null;
  private currentContext = "boot";

  constructor(opts: SessionHookOptions) {
    this.client = opts.client;
    this.milestones = opts.milestonesSec ?? [60, 300, 900, 1800];
    this.stuckThresholdMs = (opts.stuckThresholdSec ?? 20) * 1000;
    this.rageQuitWindowMs = (opts.rageQuitWindowSec ?? 10) * 1000;
    this.now = opts.now ?? (() => Date.now());
    this.lastTickMs = this.now();
    this.lastProgressMs = this.lastTickMs;
  }

  /** Call periodically (e.g. every 1s or on major game ticks) while foregrounded to advance playtime & stuck checks. */
  tick(context = this.currentContext): void {
    const t = this.now();
    this.currentContext = context;
    const dt = Math.max(0, Math.min(t - this.lastTickMs, 30_000));
    this.activeMs += dt;
    this.lastTickMs = t;

    const activeSec = Math.floor(this.activeMs / 1000);
    for (const m of this.milestones) {
      if (activeSec >= m && !this.emittedMilestones.has(m)) {
        this.emittedMilestones.add(m);
        this.client.track("playtime_milestone", {
          milestone_sec: m,
          active_play_ms: this.activeMs,
          context,
        });
      }
    }

    if (
      t - this.lastProgressMs >= this.stuckThresholdMs &&
      this.stuckEmittedForContext !== context
    ) {
      this.stuckEmittedForContext = context;
      this.recordFriction("stuck", context);
      this.client.track("player_stuck", {
        context,
        idle_ms: t - this.lastProgressMs,
      });
    }
  }

  /** Call whenever the player makes meaningful progress (clears an obstacle, scores, advances step). */
  markProgress(context = this.currentContext): void {
    this.currentContext = context;
    this.lastProgressMs = this.now();
    this.stuckEmittedForContext = null;
  }

  /** Record a frustrating moment (level fail, ad interruption, paywall hit) for rage-quit correlation. */
  recordFriction(reason: string, context = this.currentContext): void {
    this.lastFriction = { reason, atMs: this.now(), context };
  }

  /** Call on background / pagehide / quit: emits `rage_quit_suspected` if exit follows recent friction. */
  onExit(exitReason = "background"): boolean {
    const t = this.now();
    if (this.lastFriction && t - this.lastFriction.atMs <= this.rageQuitWindowMs) {
      this.client.track("rage_quit_suspected", {
        friction_reason: this.lastFriction.reason,
        context: this.lastFriction.context,
        ms_since_friction: t - this.lastFriction.atMs,
        exit_reason: exitReason,
      });
      this.lastFriction = null;
      return true;
    }
    return false;
  }

  trackRetryOffer(outcome: "accepted" | "declined", opts: { context: string; latencyMs?: number; runOutcome?: string }): void {
    this.client.track("retry_decision", {
      outcome,
      context: opts.context,
      latency_ms: Math.max(0, Math.round(opts.latencyMs ?? 0)),
      run_outcome: opts.runOutcome ?? "loss",
    });
  }

  getActivePlayMs(): number {
    return this.activeMs;
  }
}

export function trackMicroSurvey(
  client: TelemetryClient,
  opts: { surveyId: string; rating: number; sentiment: "positive" | "neutral" | "negative"; context: string },
): void {
  client.track("micro_survey_submitted", {
    survey_id: opts.surveyId,
    rating: opts.rating,
    sentiment: opts.sentiment,
    context: opts.context,
  });
}

export function trackStoreRatingPrompt(
  client: TelemetryClient,
  opts: { placement: string; outcome: "accepted" | "dismissed" | "later" },
): void {
  client.track("store_rating_prompt", {
    placement: opts.placement,
    outcome: opts.outcome,
  });
}

export function trackShareEvent(
  client: TelemetryClient,
  opts: { stage: "initiated" | "completed"; channel: string; context: string; inviteCode?: string },
): void {
  client.track(opts.stage === "initiated" ? "share_initiated" : "share_completed", {
    channel: opts.channel,
    context: opts.context,
    has_invite_code: Boolean(opts.inviteCode),
  });
}

export function trackSessionEntrySource(
  client: TelemetryClient,
  opts: { launchSource: "organic" | "push_notification" | "deep_link" | "widget" },
): void {
  client.track("session_entry_source", {
    launch_source: opts.launchSource,
    is_organic_return: opts.launchSource === "organic",
  });
}

/**
 * Canonical server-verified net revenue payload (emitted from your Cloudflare Worker / backend
 * receiving App Store Server Notifications v2, Google Play RTDN, or Ad Mediation ILRD webhooks).
 * Never trust client-only purchase events for final net ARPU / ROAS.
 */
export interface VerifiedRevenueEvent {
  event_name: "revenue_verified_net";
  install_id: string;
  user_id?: string | null;
  source: "app_store_iap" | "google_play_iap" | "stripe_web" | "ad_mediation_ilrd";
  transaction_id: string;
  sku_or_placement: string;
  gross_usd_cents: number;
  store_fee_usd_cents: number;
  net_usd_cents: number;
  is_refund: boolean;
  is_sandbox: boolean;
}
