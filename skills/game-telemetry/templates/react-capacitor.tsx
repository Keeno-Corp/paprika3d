// React + TypeScript + Capacitor telemetry and onboarding funnel hooks for 2D and App Store games.
// Uses duck-typed Capacitor plugin interfaces so the template drops into any React/Capacitor app
// without forcing optional native plugins at compile time.

import React, { createContext, useContext, useEffect, useRef } from "react";
import type { ExperimentManager } from "./experiments.ts";
import type { OnboardingFunnel } from "./onboarding-funnel.ts";
import type { StorageAdapter, TelemetryClient } from "./telemetry.ts";

export interface CapacitorPreferencesLike {
  get(opts: { key: string }): Promise<{ value: string | null }>;
  set(opts: { key: string; value: string }): Promise<void>;
  remove(opts: { key: string }): Promise<void>;
}

export interface CapacitorAppLike {
  addListener(
    eventName: "appStateChange",
    cb: (state: { isActive: boolean }) => void,
  ): Promise<{ remove: () => Promise<void> }>;
}

export interface CapacitorNetworkLike {
  addListener(
    eventName: "networkStatusChange",
    cb: (status: { connected: boolean }) => void,
  ): Promise<{ remove: () => Promise<void> }>;
}

/** Durable native key-value storage backed by @capacitor/preferences (iOS UserDefaults / Android SharedPreferences). */
export function createCapacitorStorage(preferences: CapacitorPreferencesLike): StorageAdapter {
  return {
    async getItem(key) {
      const { value } = await preferences.get({ key });
      return value;
    },
    async setItem(key, value) {
      await preferences.set({ key, value });
    },
    async removeItem(key) {
      await preferences.remove({ key });
    },
  };
}

/** Wires web (visibilitychange/pagehide) and optional Capacitor App/Network lifecycle hooks to flush & abandon cleanly. */
export function wireLifecycleHooks(opts: {
  client: TelemetryClient;
  funnel?: OnboardingFunnel;
  capApp?: CapacitorAppLike;
  capNetwork?: CapacitorNetworkLike;
}): () => void {
  const { client, funnel, capApp, capNetwork } = opts;
  const cleanups: Array<() => void> = [];
  let bgAtMs: number | null = null;

  const onBackground = (reason: string) => {
    bgAtMs = Date.now();
    funnel?.abandon(reason);
    client.track("app_background", { reason });
    void client.flush({ urgent: true });
  };

  const onForeground = () => {
    const backgroundMs = bgAtMs ? Math.max(0, Date.now() - bgAtMs) : 0;
    bgAtMs = null;
    client.track("app_foreground", { background_ms: backgroundMs });
    void client.flush();
  };

  if (typeof document !== "undefined") {
    const onVis = () => {
      if (document.visibilityState === "hidden") onBackground("visibility_hidden");
      else onForeground();
    };
    document.addEventListener("visibilitychange", onVis);
    cleanups.push(() => document.removeEventListener("visibilitychange", onVis));
  }

  if (typeof window !== "undefined") {
    const onPageHide = () => onBackground("pagehide");
    window.addEventListener("pagehide", onPageHide);
    cleanups.push(() => window.removeEventListener("pagehide", onPageHide));
  }

  if (capApp) {
    let handle: { remove: () => Promise<void> } | null = null;
    void capApp.addListener("appStateChange", ({ isActive }) => {
      if (!isActive) onBackground("capacitor_background");
      else onForeground();
    }).then((h) => { handle = h; });
    cleanups.push(() => { void handle?.remove(); });
  }

  if (capNetwork) {
    let handle: { remove: () => Promise<void> } | null = null;
    void capNetwork.addListener("networkStatusChange", ({ connected }) => {
      if (connected) void client.flush({ force: true });
    }).then((h) => { handle = h; });
    cleanups.push(() => { void handle?.remove(); });
  }

  return () => {
    for (const fn of cleanups) fn();
  };
}

interface TelemetryContextValue {
  client: TelemetryClient;
  funnel: OnboardingFunnel;
  experiments: ExperimentManager;
}

const TelemetryContext = createContext<TelemetryContextValue | null>(null);

export interface TelemetryProviderProps {
  client: TelemetryClient;
  funnel: OnboardingFunnel;
  experiments: ExperimentManager;
  capApp?: CapacitorAppLike;
  capNetwork?: CapacitorNetworkLike;
  children: React.ReactNode;
}

export function TelemetryProvider({
  client,
  funnel,
  experiments,
  capApp,
  capNetwork,
  children,
}: TelemetryProviderProps): React.ReactElement {
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      await client.init();
      await funnel.hydrate();
      if (cancelled) return;
      client.startAutoFlush();
    })();
    const unhook = wireLifecycleHooks({ client, funnel, capApp, capNetwork });
    return () => {
      cancelled = true;
      client.stopAutoFlush();
      unhook();
    };
  }, [client, funnel, capApp, capNetwork]);

  return (
    <TelemetryContext.Provider value={{ client, funnel, experiments }}>
      {children}
    </TelemetryContext.Provider>
  );
}

export function useTelemetry(): TelemetryClient {
  const ctx = useContext(TelemetryContext);
  if (!ctx) throw new Error("useTelemetry() must be used inside <TelemetryProvider>");
  return ctx.client;
}

export function useOnboardingFunnel(): OnboardingFunnel {
  const ctx = useContext(TelemetryContext);
  if (!ctx) throw new Error("useOnboardingFunnel() must be used inside <TelemetryProvider>");
  return ctx.funnel;
}

export function useExperiment(experimentId: string): string {
  const ctx = useContext(TelemetryContext);
  if (!ctx) throw new Error("useExperiment() must be used inside <TelemetryProvider>");
  return ctx.experiments.getVariant(experimentId);
}

export function useScreenView(screenName: string): void {
  const client = useTelemetry();
  const prevRef = useRef<string>("none");
  useEffect(() => {
    client.track("screen_view", {
      screen_name: screenName,
      prev_screen: prevRef.current,
    });
    prevRef.current = screenName;
  }, [client, screenName]);
}
