// Bounded, schema-validated agent-tunable parameter surfaces for live hillclimbing.
// Contains no hardcoded game presets: each game declares its own real parameters and hard safety bounds.

import type { ExperimentManager } from "./experiments.ts";
import type { TelemetryClient } from "./telemetry.ts";

export type TunableSurface =
  | "onboarding"
  | "core_loop"
  | "difficulty"
  | "economy"
  | "monetization"
  | "ads"
  | "reengagement"
  | "social";

export type TunableValue = number | boolean | string;

export interface NumberTunableDef {
  key: string;
  kind: "number";
  surface: TunableSurface;
  defaultValue: number;
  min: number;
  max: number;
  step?: number;
  description: string;
  guardrailHint?: string;
}

export interface BooleanTunableDef {
  key: string;
  kind: "boolean";
  surface: TunableSurface;
  defaultValue: boolean;
  description: string;
  guardrailHint?: string;
}

export interface EnumTunableDef {
  key: string;
  kind: "enum";
  surface: TunableSurface;
  defaultValue: string;
  allowedValues: readonly string[];
  description: string;
  guardrailHint?: string;
}

export type TunableDef = NumberTunableDef | BooleanTunableDef | EnumTunableDef;
export type TunablePatch = Record<string, TunableValue>;

export interface PatchValidationError {
  key: string;
  reason: string;
}

export interface AgentTunableManifest {
  version: string;
  surfaces: TunableSurface[];
  tunables: TunableDef[];
}

export class TunableRegistry {
  private readonly defs = new Map<string, TunableDef>();
  private readonly values = new Map<string, TunableValue>();
  private readonly version: string;
  private readonly client?: TelemetryClient;
  private snapshotEmitted = false;

  constructor(opts: {
    /** Game-defined parameter declarations and hard safety bounds (required; no hardcoded presets). */
    defs: readonly TunableDef[];
    version?: string;
    client?: TelemetryClient;
  }) {
    if (!opts.defs || opts.defs.length === 0) {
      throw new Error("TunableRegistry requires at least one game-defined TunableDef");
    }
    this.version = opts.version ?? "v1";
    this.client = opts.client;
    for (const def of opts.defs) {
      if (this.defs.has(def.key)) {
        throw new Error(`Duplicate tunable key "${def.key}"`);
      }
      if (def.kind === "number" && (def.min > def.max || def.defaultValue < def.min || def.defaultValue > def.max)) {
        throw new Error(`Invalid number bounds for tunable "${def.key}"`);
      }
      if (def.kind === "enum" && !def.allowedValues.includes(def.defaultValue)) {
        throw new Error(`Default value for enum tunable "${def.key}" must be in allowedValues`);
      }
      this.defs.set(def.key, def);
      this.values.set(def.key, def.defaultValue);
    }
  }

  /** Validate a candidate patch from an optimization agent or remote config without mutating state. */
  validatePatch(patch: TunablePatch): PatchValidationError[] {
    const errors: PatchValidationError[] = [];
    for (const [key, val] of Object.entries(patch)) {
      const def = this.defs.get(key);
      if (!def) {
        errors.push({ key, reason: `unknown tunable "${key}"` });
        continue;
      }
      if (def.kind === "number") {
        if (typeof val !== "number" || !Number.isFinite(val)) {
          errors.push({ key, reason: "must be a finite number" });
        } else if (val < def.min || val > def.max) {
          errors.push({ key, reason: `value ${val} outside bounds [${def.min}, ${def.max}]` });
        }
      } else if (def.kind === "boolean") {
        if (typeof val !== "boolean") errors.push({ key, reason: "must be a boolean" });
      } else if (def.kind === "enum") {
        if (typeof val !== "string" || !def.allowedValues.includes(val)) {
          errors.push({ key, reason: `value "${String(val)}" not in [${def.allowedValues.join(", ")}]` });
        }
      }
    }
    return errors;
  }

  /** Apply a validated patch. Rejects out-of-bounds patches when strict=true (default). */
  applyPatch(
    patch: TunablePatch,
    opts: { source?: string; strict?: boolean } = {},
  ): PatchValidationError[] {
    const strict = opts.strict ?? true;
    const errors = this.validatePatch(patch);
    if (errors.length > 0 && strict) {
      throw new Error(`Invalid tunable patch: ${errors.map((err) => `${err.key}: ${err.reason}`).join("; ")}`);
    }
    const changed: string[] = [];
    for (const [key, val] of Object.entries(patch)) {
      const def = this.defs.get(key);
      if (!def) continue;
      if (errors.some((err) => err.key === key)) continue;
      const prev = this.values.get(key);
      if (prev !== val) {
        this.values.set(key, val);
        changed.push(key);
      }
    }
    if (changed.length > 0 && this.client) {
      this.client.track("tunable_applied", {
        tunables_version: this.version,
        source: opts.source ?? "remote_config",
        changed_count: changed.length,
        changed_keys: changed.slice(0, 12).join(","),
      });
    }
    return errors;
  }

  /** Bind an experiment's assigned variant to its bounded tunable patch and apply it. */
  applyExperimentArm(
    experiments: ExperimentManager,
    experimentId: string,
    armPatches: Record<string, TunablePatch>,
  ): string {
    const variant = experiments.getVariant(experimentId);
    const patch = armPatches[variant];
    if (patch && Object.keys(patch).length > 0) {
      this.applyPatch(patch, { source: `exp:${experimentId}:${variant}`, strict: true });
    }
    return variant;
  }

  /** Emit a single compact tunable snapshot per session so warehouse queries can join metrics to config. */
  emitSnapshotOnce(): void {
    if (this.snapshotEmitted || !this.client) return;
    this.snapshotEmitted = true;
    const flat: Record<string, TunableValue> = { tunables_version: this.version };
    for (const [key, val] of this.values.entries()) {
      flat[key.replace(/\./g, "_")] = val;
    }
    this.client.track("tunable_snapshot", flat);
  }

  getNumber(key: string): number {
    const def = this.defs.get(key);
    if (!def || def.kind !== "number") throw new Error(`Unknown number tunable "${key}"`);
    return this.values.get(key) as number;
  }

  getBoolean(key: string): boolean {
    const def = this.defs.get(key);
    if (!def || def.kind !== "boolean") throw new Error(`Unknown boolean tunable "${key}"`);
    return this.values.get(key) as boolean;
  }

  getEnum(key: string): string {
    const def = this.defs.get(key);
    if (!def || def.kind !== "enum") throw new Error(`Unknown enum tunable "${key}"`);
    return this.values.get(key) as string;
  }

  getAll(): Record<string, TunableValue> {
    return Object.fromEntries(this.values.entries());
  }

  /** Machine-readable manifest so an optimization agent knows every legal surface and hard bound. */
  toAgentManifest(): AgentTunableManifest {
    const surfaces = Array.from(new Set(Array.from(this.defs.values()).map((d) => d.surface)));
    return {
      version: this.version,
      surfaces,
      tunables: Array.from(this.defs.values()),
    };
  }
}
