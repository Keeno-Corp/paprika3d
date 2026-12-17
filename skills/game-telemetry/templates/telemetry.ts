// Zero-dependency game telemetry client for three.js and React + TypeScript + Capacitor games.
// Features: strict emit-time schema & PII validation, durable offline queue, PostHog /batch/
// default transport, multi-transport fan-out (e.g. Cloudflare Worker -> R2 raw mirror),
// exponential backoff + jitter on 429/5xx, dead-letter on 4xx, and getHealth() diagnostics.

export type Platform = "web" | "ios" | "android";
export type ConsentState = "unknown" | "granted" | "denied";

export interface TelemetryEvent {
  event_id: string;
  event_name: string;
  schema_version: number;
  ts_utc: string;
  client_ts_ms: number;
  install_id: string;
  user_id: string | null;
  cohort_day_utc: string;
  days_since_install: number;
  session_id: string;
  session_number: number;
  seq: number;
  platform: Platform;
  app_version: string;
  build_number: string;
  funnel_version: string;
  consent_state: ConsentState;
  experiments: Record<string, string>;
  props: Record<string, unknown>;
}

export interface EventBatch {
  batch_id: string;
  sent_at_utc: string;
  events: TelemetryEvent[];
}

export interface TransportResult {
  ok: boolean;
  status: number;
  retryable: boolean;
  error?: string;
}

export interface TelemetryTransport {
  send(batch: EventBatch, opts?: { urgent?: boolean }): Promise<TransportResult>;
}

export interface StorageAdapter {
  getItem(key: string): string | null | Promise<string | null>;
  setItem(key: string, value: string): void | Promise<void>;
  removeItem(key: string): void | Promise<void>;
}

export class MemoryStorage implements StorageAdapter {
  private map = new Map<string, string>();
  getItem(key: string): string | null { return this.map.get(key) ?? null; }
  setItem(key: string, value: string): void { this.map.set(key, value); }
  removeItem(key: string): void { this.map.delete(key); }
}

export function createWebStorage(storage?: Storage): StorageAdapter {
  let target: Storage | undefined = storage;
  if (!target) {
    try { target = globalThis.localStorage; } catch { target = undefined; }
  }
  if (!target) return new MemoryStorage();
  const s = target;
  return {
    getItem: (k) => { try { return s.getItem(k); } catch { return null; } },
    setItem: (k, v) => { try { s.setItem(k, v); } catch {} },
    removeItem: (k) => { try { s.removeItem(k); } catch {} },
  };
}

export interface TelemetryConfig {
  transport: TelemetryTransport;
  storage?: StorageAdapter;
  storagePrefix?: string;
  identity?: {
    getSnapshot(): { readonly playerId: string; readonly accountId: string | null };
    getLinkedAccountId?(): string | null;
  };
  platform: Platform;
  appVersion: string;
  buildNumber?: string;
  funnelVersion?: string;
  schemaVersion?: number;
  consentState?: ConsentState;
  strict?: boolean;
  batchSize?: number;
  maxQueueSize?: number;
  maxPayloadBytes?: number;
  flushIntervalMs?: number;
  baseBackoffMs?: number;
  maxBackoffMs?: number;
  now?: () => number;
  random?: () => number;
  idFactory?: () => string;
}

export interface TelemetryHealth {
  queued: number;
  sent: number;
  failed: number;
  schemaErrors: number;
  droppedEvents: number;
  retries: number;
  lastEvent: string | null;
  eventNames: string[];
  installId: string;
  cohortDayUtc: string;
  sessionId: string;
  sessionNumber: number;
  experiments: Record<string, string>;
}

const EVENT_NAME_RE = /^[a-z][a-z0-9_]{1,63}$/;
const POSTHOG_IDENTIFY = "$identify";
const PII_KEY_RE = /^(e_?mail|phone(_number)?|(full|first|last)_name|address|ip(_address)?|pass(word|wd)|secret|token|api_?key|auth(orization)?|cookie|ssn|credit_?card|card_?number|idfa|gaid|advertising_id)$/i;
const CRITICAL_EVENTS = new Set([
  POSTHOG_IDENTIFY,
  "app_install",
  "onboarding_complete",
  "first_core_loop_complete",
  "purchase_completed",
  "subscription_event",
]);

const DAY_MS = 86_400_000;

export function utcDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

export function daysBetweenUtcDays(cohortDay: string, currentDay: string): number {
  const a = Date.parse(`${cohortDay}T00:00:00.000Z`);
  const b = Date.parse(`${currentDay}T00:00:00.000Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 0;
  return Math.max(0, Math.floor((b - a) / DAY_MS));
}

function defaultUuid(random: () => number): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function" && random === Math.random) {
    return crypto.randomUUID();
  }
  const hex = (n: number) => Math.floor(random() * n).toString(16);
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = Math.floor(random() * 16);
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16) || hex(16);
  });
}

export function validateProps(
  props: Record<string, unknown>,
  maxBytes = 16_384,
): string | null {
  const seen = new WeakSet<object>();
  const walk = (val: unknown, path: string): string | null => {
    if (val === null || val === undefined) return null;
    const t = typeof val;
    if (t === "number") {
      if (!Number.isFinite(val)) return `non-finite number at ${path}`;
      return null;
    }
    if (t === "string" || t === "boolean") return null;
    if (t === "function" || t === "symbol" || t === "bigint") {
      return `unsupported value type ${t} at ${path}`;
    }
    if (typeof val === "object") {
      if (seen.has(val as object)) return `circular reference at ${path}`;
      seen.add(val as object);
      if (Array.isArray(val)) {
        for (let i = 0; i < val.length; i++) {
          const err = walk(val[i], `${path}[${i}]`);
          if (err) return err;
        }
        return null;
      }
      for (const [k, v] of Object.entries(val as Record<string, unknown>)) {
        if (PII_KEY_RE.test(k)) return `disallowed PII key "${k}" at ${path ? `${path}.${k}` : k}`;
        const err = walk(v, path ? `${path}.${k}` : k);
        if (err) return err;
      }
    }
    return null;
  };
  const err = walk(props, "");
  if (err) return err;
  const serialized = JSON.stringify(props);
  if (serialized.length > maxBytes) {
    return `payload size ${serialized.length} exceeds limit ${maxBytes}`;
  }
  return null;
}

export class TelemetryClient {
  private readonly transport: TelemetryTransport;
  private readonly storage: StorageAdapter;
  private readonly prefix: string;
  private readonly platform: Platform;
  private readonly appVersion: string;
  private readonly buildNumber: string;
  private funnelVersion: string;
  private readonly schemaVersion: number;
  private consentState: ConsentState;
  private readonly strict: boolean;
  private readonly batchSize: number;
  private readonly maxQueueSize: number;
  private readonly maxPayloadBytes: number;
  private readonly flushIntervalMs: number;
  private readonly baseBackoffMs: number;
  private readonly maxBackoffMs: number;
  private readonly now: () => number;
  private readonly random: () => number;
  private readonly idFactory: () => string;
  private readonly identity: TelemetryConfig["identity"];

  private installId = "";
  private cohortDayUtc = "";
  private userId: string | null = null;
  private sessionId = "";
  private sessionNumber = 0;
  private seq = 0;
  private enabled = true;
  private initialized = false;
  private linkHandled = false;
  private experiments: Record<string, string> = {};
  private queue: TelemetryEvent[] = [];
  private sentCount = 0;
  private failedCount = 0;
  private schemaErrorsCount = 0;
  private droppedEventsCount = 0;
  private retryCount = 0;
  private consecutiveFailures = 0;
  private nextRetryAtMs = 0;
  private lastEventName: string | null = null;
  private recentEventNames: string[] = [];
  private flushing: Promise<void> | null = null;
  private timer: ReturnType<typeof setInterval> | null = null;

  constructor(config: TelemetryConfig) {
    this.transport = config.transport;
    this.storage = config.storage ?? new MemoryStorage();
    this.prefix = config.storagePrefix ?? "paprika_telemetry_v1";
    this.platform = config.platform;
    this.appVersion = config.appVersion;
    this.buildNumber = config.buildNumber ?? "dev";
    this.funnelVersion = config.funnelVersion ?? "v1";
    this.schemaVersion = config.schemaVersion ?? 1;
    this.consentState = config.consentState ?? "unknown";
    this.strict = config.strict ?? false;
    this.batchSize = config.batchSize ?? 20;
    this.maxQueueSize = config.maxQueueSize ?? 500;
    this.maxPayloadBytes = config.maxPayloadBytes ?? 16_384;
    this.flushIntervalMs = config.flushIntervalMs ?? 10_000;
    this.baseBackoffMs = config.baseBackoffMs ?? 1_000;
    this.maxBackoffMs = config.maxBackoffMs ?? 60_000;
    this.now = config.now ?? (() => Date.now());
    this.random = config.random ?? Math.random;
    this.idFactory = config.idFactory ?? (() => defaultUuid(this.random));
    this.identity = config.identity;
  }

  async init(installProps?: Record<string, unknown>): Promise<{ isFirstLaunch: boolean }> {
    if (this.initialized) return { isFirstLaunch: false };
    const nowMs = this.now();
    const storedInstall = await this.storage.getItem(`${this.prefix}:install_id`);
    const storedCohort = await this.storage.getItem(`${this.prefix}:cohort_day_utc`);
    const storedSessionNum = Number((await this.storage.getItem(`${this.prefix}:session_number`)) ?? "0");
    const storedQueue = await this.storage.getItem(`${this.prefix}:queue`);

    const isFirstLaunch = !storedInstall;
    const playerId = this.identity?.getSnapshot().playerId;
    if (storedInstall && playerId && storedInstall !== playerId) {
      throw new Error("Player identity must adopt the existing telemetry install ID before initialization");
    }
    this.installId = playerId ?? (storedInstall || this.idFactory());
    if (this.identity?.getLinkedAccountId) {
      this.linkHandled = (await this.storage.getItem(`${this.prefix}:linked_install`)) === this.installId;
    }
    this.cohortDayUtc = storedCohort || utcDay(nowMs);
    this.sessionNumber = (Number.isFinite(storedSessionNum) ? storedSessionNum : 0) + 1;
    this.sessionId = this.idFactory();
    this.seq = 0;

    if (storedQueue) {
      try {
        const parsed = JSON.parse(storedQueue);
        if (Array.isArray(parsed)) this.queue = parsed as TelemetryEvent[];
      } catch {}
    }

    await this.storage.setItem(`${this.prefix}:install_id`, this.installId);
    await this.storage.setItem(`${this.prefix}:cohort_day_utc`, this.cohortDayUtc);
    await this.storage.setItem(`${this.prefix}:session_number`, String(this.sessionNumber));
    this.initialized = true;

    if (isFirstLaunch) {
      this.track("app_install", {
        referrer: "",
        source: "organic",
        campaign: "",
        ...installProps,
      });
    }
    this.track("session_start", {
      is_first_session: isFirstLaunch,
      session_number: this.sessionNumber,
    });
    return { isFirstLaunch };
  }

  startAutoFlush(): void {
    if (this.timer || this.flushIntervalMs <= 0) return;
    this.timer = setInterval(() => {
      void this.flush();
    }, this.flushIntervalMs);
  }

  stopAutoFlush(): void {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  setEnabled(enabled: boolean): void {
    this.enabled = enabled;
    if (!enabled) {
      this.queue = [];
      void this.persistQueue();
    }
  }

  setConsentState(state: ConsentState): void {
    this.consentState = state;
  }

  setFunnelVersion(version: string): void {
    this.funnelVersion = version;
  }

  identify(userId: string | null): void {
    this.userId = userId;
  }

  setExperiments(map: Record<string, string>): void {
    this.experiments = { ...map };
  }

  getInstallId(): string {
    return this.installId;
  }

  getCohortDayUtc(): string {
    return this.cohortDayUtc;
  }

  getSessionId(): string {
    return this.sessionId;
  }

  track(eventName: string, props: Record<string, unknown> = {}): TelemetryEvent | null {
    if (!this.enabled) return null;
    if (!this.initialized) {
      const err = "TelemetryClient.track() called before init()";
      if (this.strict) throw new Error(err);
      this.schemaErrorsCount++;
      return null;
    }
    if (!EVENT_NAME_RE.test(eventName)) {
      const err = `Invalid event name "${eventName}" (must match ${EVENT_NAME_RE})`;
      this.schemaErrorsCount++;
      if (this.strict) throw new Error(err);
      return null;
    }
    const propErr = validateProps(props, this.maxPayloadBytes);
    if (propErr) {
      this.schemaErrorsCount++;
      if (this.strict) throw new Error(`Invalid props for "${eventName}": ${propErr}`);
      return null;
    }

    this.enqueueIdentityLink();
    if (this.identity) this.identify(this.identity.getSnapshot().accountId);
    const event = this.enqueueEvent(eventName, props, this.userId, this.idFactory());

    if (this.queue.length >= this.batchSize) {
      void this.flush();
    }
    return event;
  }

  private enqueueIdentityLink(): void {
    if (this.linkHandled || !this.identity?.getLinkedAccountId || this.queue.some(e => e.event_name === POSTHOG_IDENTIFY)) return;
    const accountId = this.identity.getLinkedAccountId();
    if (!accountId) return;
    this.enqueueEvent(POSTHOG_IDENTIFY, { $anon_distinct_id: this.installId, $process_person_profile: true }, accountId, this.installId);
  }

  private enqueueEvent(eventName: string, props: Record<string, unknown>, userId: string | null, eventId: string): TelemetryEvent {
    const nowMs = this.now();
    const today = utcDay(nowMs);
    const event: TelemetryEvent = {
      event_id: eventId,
      event_name: eventName,
      schema_version: this.schemaVersion,
      ts_utc: new Date(nowMs).toISOString(),
      client_ts_ms: nowMs,
      install_id: this.installId,
      user_id: userId,
      cohort_day_utc: this.cohortDayUtc,
      days_since_install: daysBetweenUtcDays(this.cohortDayUtc, today),
      session_id: this.sessionId,
      session_number: this.sessionNumber,
      seq: ++this.seq,
      platform: this.platform,
      app_version: this.appVersion,
      build_number: this.buildNumber,
      funnel_version: this.funnelVersion,
      consent_state: this.consentState,
      experiments: { ...this.experiments },
      props: { ...props },
    };

    this.enqueue(event);
    this.lastEventName = eventName;
    this.recentEventNames.push(eventName);
    if (this.recentEventNames.length > 50) this.recentEventNames.shift();

    return event;
  }

  private enqueue(event: TelemetryEvent): void {
    if (this.queue.length >= this.maxQueueSize) {
      const dropIdx = this.queue.findIndex((e) => !CRITICAL_EVENTS.has(e.event_name));
      this.queue.splice(dropIdx >= 0 ? dropIdx : 0, 1);
      this.droppedEventsCount += 1;
    }
    this.queue.push(event);
    void this.persistQueue();
  }

  private async persistQueue(): Promise<void> {
    await this.storage.setItem(`${this.prefix}:queue`, JSON.stringify(this.queue));
  }

  async flush(opts?: { urgent?: boolean; force?: boolean }): Promise<void> {
    if (this.flushing) return this.flushing;
    this.flushing = this.flushInternal(opts).finally(() => {
      this.flushing = null;
    });
    return this.flushing;
  }

  private async flushInternal(opts?: { urgent?: boolean; force?: boolean }): Promise<void> {
    if (!this.enabled || !this.initialized) return;
    this.enqueueIdentityLink();
    if (this.queue.length === 0) return;
    const nowMs = this.now();
    if (!opts?.force && !opts?.urgent && nowMs < this.nextRetryAtMs) return;

    while (this.queue.length > 0) {
      const slice = this.queue.slice(0, this.batchSize);
      const batch: EventBatch = {
        batch_id: this.idFactory(),
        sent_at_utc: new Date(this.now()).toISOString(),
        events: slice,
      };
      let res: TransportResult;
      try {
        res = await this.transport.send(batch, { urgent: opts?.urgent });
      } catch (e) {
        res = { ok: false, status: 0, retryable: true, error: String(e) };
      }

      if ((res.ok || !res.retryable) && slice.some(e => e.event_name === POSTHOG_IDENTIFY)) {
        await this.storage.setItem(`${this.prefix}:linked_install`, this.installId);
        this.linkHandled = true;
      }

      if (res.ok) {
        this.queue.splice(0, slice.length);
        this.sentCount += slice.length;
        this.consecutiveFailures = 0;
        this.nextRetryAtMs = 0;
        await this.persistQueue();
        continue;
      }

      if (!res.retryable) {
        // Permanent 4xx rejection: dead-letter this batch so it never stalls the queue.
        this.queue.splice(0, slice.length);
        this.failedCount += slice.length;
        await this.persistQueue();
        continue;
      }

      this.consecutiveFailures += 1;
      this.retryCount += 1;
      const exp = Math.min(this.maxBackoffMs, this.baseBackoffMs * 2 ** (this.consecutiveFailures - 1));
      const jitter = 0.5 + this.random();
      this.nextRetryAtMs = this.now() + Math.round(exp * jitter);
      await this.persistQueue();
      break;
    }
  }

  getHealth(): TelemetryHealth {
    return {
      queued: this.queue.length,
      sent: this.sentCount,
      failed: this.failedCount,
      schemaErrors: this.schemaErrorsCount,
      droppedEvents: this.droppedEventsCount,
      retries: this.retryCount,
      lastEvent: this.lastEventName,
      eventNames: [...this.recentEventNames],
      installId: this.installId,
      cohortDayUtc: this.cohortDayUtc,
      sessionId: this.sessionId,
      sessionNumber: this.sessionNumber,
      experiments: { ...this.experiments },
    };
  }
}

export interface PostHogTransportOptions {
  apiKey: string;
  host?: string;
  fetchImpl?: typeof fetch;
  sendBeaconImpl?: (url: string, data: BodyInit) => boolean;
}

/** Default primary transport: posts batches directly to PostHog /batch/ with uuid deduplication. */
export function createPostHogTransport(opts: PostHogTransportOptions): TelemetryTransport {
  const host = (opts.host ?? "https://us.i.posthog.com").replace(/\/+$/, "");
  const url = `${host}/batch/`;
  const fetchFn = opts.fetchImpl ?? globalThis.fetch;

  return {
    async send(batch, sendOpts) {
      const payload = JSON.stringify({
        api_key: opts.apiKey,
        historical_migration: false,
        batch: batch.events.map((e) => ({
          event: e.event_name,
          distinct_id: e.user_id ?? e.install_id,
          timestamp: e.ts_utc,
          uuid: e.event_id,
          properties: {
            ...e.props,
            schema_version: e.schema_version,
            client_ts_ms: e.client_ts_ms,
            install_id: e.install_id,
            cohort_day_utc: e.cohort_day_utc,
            days_since_install: e.days_since_install,
            session_id: e.session_id,
            session_number: e.session_number,
            seq: e.seq,
            platform: e.platform,
            app_version: e.app_version,
            build_number: e.build_number,
            funnel_version: e.funnel_version,
            consent_state: e.consent_state,
            experiments: e.experiments,
          },
        })),
      });

      if (sendOpts?.urgent && opts.sendBeaconImpl) {
        const queued = opts.sendBeaconImpl(url, payload);
        if (queued) return { ok: true, status: 200, retryable: false };
      }

      const res = await fetchFn(url, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: payload,
        keepalive: Boolean(sendOpts?.urgent),
      });
      const retryable = res.status === 408 || res.status === 429 || res.status >= 500;
      return { ok: res.ok, status: res.status, retryable };
    },
  };
}

export interface HttpTransportOptions {
  endpoint: string;
  writeKey?: string;
  fetchImpl?: typeof fetch;
}

/** Generic JSON batch transport (e.g. Cloudflare Worker -> R2 raw mirror, ClickHouse, BigQuery). */
export function createHttpTransport(opts: HttpTransportOptions): TelemetryTransport {
  const fetchFn = opts.fetchImpl ?? globalThis.fetch;
  return {
    async send(batch, sendOpts) {
      const headers: Record<string, string> = { "content-type": "application/json" };
      if (opts.writeKey) headers["x-ingest-key"] = opts.writeKey;
      const res = await fetchFn(opts.endpoint, {
        method: "POST",
        headers,
        body: JSON.stringify(batch),
        keepalive: Boolean(sendOpts?.urgent),
      });
      const retryable = res.status === 408 || res.status === 429 || res.status >= 500;
      return { ok: res.ok, status: res.status, retryable };
    },
  };
}

/** Fan-out transport: mirrors are best-effort unless requireMirrors is set. */
export function createMultiTransport(
  primary: TelemetryTransport,
  mirrors: TelemetryTransport[],
  config: { requireMirrors?: boolean } = {},
): TelemetryTransport {
  return {
    async send(batch, opts) {
      const [primaryRes, ...mirrorResults] = await Promise.all([
        primary.send(batch, opts),
        ...mirrors.map((m) => m.send(batch, opts).catch(() => ({ ok: false, status: 0, retryable: true }))),
      ]);
      if (!primaryRes.ok || !config.requireMirrors) return primaryRes;
      return mirrorResults.find(result => !result.ok && !result.retryable)
        ?? mirrorResults.find(result => !result.ok)
        ?? primaryRes;
    },
  };
}

/** In-memory transport for unit and E2E tests with injectable HTTP status failures. */
export class TestTransport implements TelemetryTransport {
  public batches: EventBatch[] = [];
  public events: TelemetryEvent[] = [];
  public seenIds = new Set<string>();
  public duplicateIds: string[] = [];
  private nextStatuses: number[] = [];

  queueStatus(...statuses: number[]): void {
    this.nextStatuses.push(...statuses);
  }

  async send(batch: EventBatch): Promise<TransportResult> {
    const status = this.nextStatuses.length > 0 ? this.nextStatuses.shift()! : 200;
    if (status >= 200 && status < 300) {
      this.batches.push(batch);
      for (const ev of batch.events) {
        if (this.seenIds.has(ev.event_id)) this.duplicateIds.push(ev.event_id);
        this.seenIds.add(ev.event_id);
        this.events.push(ev);
      }
      return { ok: true, status, retryable: false };
    }
    const retryable = status === 0 || status === 408 || status === 429 || status >= 500;
    return { ok: false, status, retryable };
  }
}
