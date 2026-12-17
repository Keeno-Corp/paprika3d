// Deterministic experiment assignment and once-per-session exposure logging for live agent hillclimbing.

import type { TelemetryClient } from "./telemetry.ts";

export interface ExperimentVariant {
  id: string;
  weight: number;
}

export interface ExperimentSpec {
  id: string;
  variants: readonly ExperimentVariant[];
  salt?: string;
}

/** Deterministic FNV-1a 32-bit hash mapped to [0, 1). */
export function hashBucket(input: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0) / 0x1_0000_0000;
}

export class ExperimentManager {
  private readonly client: TelemetryClient;
  private readonly specs = new Map<string, ExperimentSpec>();
  private readonly overrides = new Map<string, string>();
  private readonly assigned = new Map<string, { variantId: string; bucket: number; source: "local_hash" | "remote_config" | "override" }>();
  private readonly exposedInSession = new Set<string>();

  constructor(client: TelemetryClient, specs: readonly ExperimentSpec[] = []) {
    this.client = client;
    for (const s of specs) this.specs.set(s.id, s);
  }

  register(spec: ExperimentSpec): void {
    this.specs.set(spec.id, spec);
  }

  /** Apply remote config or dev/test overrides (e.g. ?exp_override=exp_id:treatment). */
  setOverrides(overrides: Record<string, string>, source: "remote_config" | "override" = "override"): void {
    for (const [expId, variantId] of Object.entries(overrides)) {
      this.overrides.set(expId, variantId);
      this.assigned.set(expId, { variantId, bucket: -1, source });
    }
    this.syncClient();
  }

  /** Parse ?exp_override=exp1:treatment,exp2:control from a URL search string. */
  applyUrlOverrides(search: string): void {
    const params = new URLSearchParams(search);
    const raw = params.get("exp_override");
    if (!raw) return;
    const map: Record<string, string> = {};
    for (const pair of raw.split(",")) {
      const [id, variant] = pair.split(":").map((s) => s.trim());
      if (id && variant) map[id] = variant;
    }
    this.setOverrides(map, "override");
  }

  /**
   * Returns the deterministic variant for this install_id and emits `experiment_exposure`
   * once per session when called at the decision point.
   */
  getVariant(experimentId: string, opts?: { expose?: boolean }): string {
    const expose = opts?.expose ?? true;
    let entry = this.assigned.get(experimentId);

    if (!entry) {
      const override = this.overrides.get(experimentId);
      if (override) {
        entry = { variantId: override, bucket: -1, source: "override" };
      } else {
        const spec = this.specs.get(experimentId);
        if (!spec || spec.variants.length === 0) return "control";
        const totalWeight = spec.variants.reduce((acc, v) => acc + Math.max(0, v.weight), 0);
        const key = `${this.client.getInstallId()}:${spec.id}:${spec.salt ?? "v1"}`;
        const bucket = hashBucket(key);
        let cursor = 0;
        let chosen = spec.variants[spec.variants.length - 1]!.id;
        for (const v of spec.variants) {
          cursor += Math.max(0, v.weight) / (totalWeight || 1);
          if (bucket < cursor) {
            chosen = v.id;
            break;
          }
        }
        entry = { variantId: chosen, bucket, source: "local_hash" };
      }
      this.assigned.set(experimentId, entry);
      this.syncClient();
    }

    if (expose && !this.exposedInSession.has(experimentId)) {
      this.exposedInSession.add(experimentId);
      this.client.track("experiment_exposure", {
        experiment_id: experimentId,
        variant_id: entry.variantId,
        assignment_source: entry.source,
        bucket: entry.bucket,
      });
    }
    return entry.variantId;
  }

  getActiveMap(): Record<string, string> {
    const out: Record<string, string> = {};
    for (const [id, entry] of this.assigned) out[id] = entry.variantId;
    return out;
  }

  private syncClient(): void {
    this.client.setExperiments(this.getActiveMap());
  }
}
