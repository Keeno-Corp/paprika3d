import type { ExperimentManager } from "../../game-telemetry/templates/experiments.ts";
import type { TelemetryClient } from "../../game-telemetry/templates/telemetry.ts";

type Tracker = Pick<TelemetryClient, "track">;
type SurfaceKind = "paywall" | "surfaced_offer" | "reengagement_modal" | "push_notification";

export interface SurfaceOpportunity<K extends SurfaceKind> {
  kind: K;
  surface_id: string;
  opportunity_id: string;
  placement: string;
  trigger: string;
  experiment_id: string;
}

export interface SurfaceAttribution<K extends SurfaceKind> extends SurfaceOpportunity<K> {
  variant: string;
}

function properties<K extends SurfaceKind>(surface: SurfaceAttribution<K>) {
  const { kind, surface_id, opportunity_id, placement, trigger, experiment_id, variant } = surface;
  return { surface_kind: kind, surface_id, opportunity_id, placement, trigger, experiment_id, variant };
}

export function beginSurface<K extends SurfaceKind>(
  telemetry: Tracker,
  experiments: Pick<ExperimentManager, "getVariant">,
  opportunity: SurfaceOpportunity<K>,
): SurfaceAttribution<K> {
  const surface = { ...opportunity, variant: experiments.getVariant(opportunity.experiment_id) };
  telemetry.track("surface_opportunity", properties(surface));
  return surface;
}

export function paywallEvents(telemetry: Tracker, surface: SurfaceAttribution<"paywall">, offerId: string) {
  const props = { ...properties(surface), offer_id: offerId };
  return {
    shown: (skus: readonly string[]) => telemetry.track("paywall_view", { ...props, sku_list: [...skus] }),
    dismissed: (durationMs: number) => telemetry.track("paywall_dismiss", { ...props, view_duration_ms: durationMs }),
    checkoutStarted: (sku: string, priceMicros: number, currency: string) =>
      telemetry.track("purchase_initiated", { ...props, sku, price_micros: priceMicros, currency }),
  };
}

export function surfacedOfferEvents(telemetry: Tracker, surface: SurfaceAttribution<"surfaced_offer">, offerId: string) {
  const props = { ...properties(surface), offer_id: offerId };
  return {
    shown: () => telemetry.track("surfaced_offer_view", props),
    selected: () => telemetry.track("surfaced_offer_select", props),
    dismissed: () => telemetry.track("surfaced_offer_dismiss", props),
  };
}

export function reengagementModalEvents(telemetry: Tracker, surface: SurfaceAttribution<"reengagement_modal">) {
  const props = properties(surface);
  return {
    shown: () => telemetry.track("reengagement_modal_view", props),
    accepted: () => telemetry.track("reengagement_modal_accept", props),
    dismissed: () => telemetry.track("reengagement_modal_dismiss", props),
  };
}

export function pushEvents(telemetry: Tracker, surface: SurfaceAttribution<"push_notification">) {
  const props = properties(surface);
  return {
    acceptedByProvider: () => telemetry.track("push_notification_send", props),
    delivered: () => telemetry.track("push_notification_deliver", props),
    opened: () => telemetry.track("push_notification_open", props),
  };
}
