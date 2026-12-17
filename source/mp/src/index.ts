// @paprika3d/mp — zero-dependency browser multiplayer client for published paprika3d games (`/__paprika3d/mp/*`).
import { HybridTransport, type RelayMode, type TransportKind } from "./transport.ts";

export type { RelayMode, TransportKind };

export const STARTING_RATING = 1000;
export const PLACEMENTS = 10;

export function eloDelta(us: number, them: number, games: number, outcome: 0 | 0.5 | 1): number {
  const expected = 1 / (1 + 10 ** ((them - us) / 400));
  const k = games < PLACEMENTS ? 40 : 20;
  const change = k * (outcome - expected);
  const rounded = Math.sign(change) * Math.round(Math.abs(change));
  return Math.max(-10_000 - us, Math.min(10_000 - us, rounded)) || 0;
}

export interface MpSession {
  token: string;
  playerId: string;
  name: string | null;
  rating: number;
  games: number;
  wins: number;
  losses: number;
  draws: number;
}

export interface LeaderboardEntry {
  player_id: string;
  name: string | null;
  rating: number;
  games: number;
  wins: number;
  losses: number;
  draws: number;
}

export interface PublicLobby {
  code: string;
  roomId: string;
  protocol: string;
  name: string | null;
  meta: Record<string, unknown> | null;
  players: number;
  maxPlayers: number;
  createdAt: number;
}

export interface RoomPlayer {
  id: string;
  seat: number;
  name: string | null;
  rating: number;
  games: number;
  seatState: Record<string, unknown>;
}

export interface QueueProgress {
  mode: "ranked" | "unranked";
  rating: number;
  games: number;
  band: number;
  nextWidenMs: number;
  queued: number;
}

export interface SettledEvent {
  round: number;
  reason: "consensus" | "forfeit" | "timeout";
  winner: -1 | 0 | 1;
  scores: [number, number] | null;
  ratings: Record<string, { rating: number; delta: number; games: number }>;
}

export interface ReportPendingEvent {
  round: number;
  from: string;
  winner: -1 | 0 | 1;
  scores: [number, number] | null;
}

export interface RoomMessageEvent {
  from: string;
  seat: number;
  kind: string;
  data: unknown;
  reliable: boolean;
  via: TransportKind;
}

export interface ConnectOptions {
  baseUrl?: string;
  storageKey?: string;
  name?: string;
  webrtcTimeoutMs?: number;
  fetch?: typeof globalThis.fetch;
  WebSocket?: typeof globalThis.WebSocket;
  RTCPeerConnection?: typeof globalThis.RTCPeerConnection;
  storage?: Pick<Storage, "getItem" | "setItem" | "removeItem"> | null;
}

export interface RoomClient {
  readonly id: string;
  readonly code: string;
  readonly mode: "private" | "public" | "unranked" | "ranked";
  readonly visibility: "private" | "public";
  readonly protocol: string;
  readonly maxPlayers: number;
  readonly seat: number;
  readonly playerId: string;
  readonly isHost: boolean;
  readonly hostId: string | null;
  readonly players: RoomPlayer[];
  readonly state: Record<string, unknown>;
  readonly seatState: Record<string, Record<string, unknown>>;
  readonly activeRound: number | null;
  readonly settledRound: number;
  readonly transport: TransportKind;
  send(kind: string, data: unknown, opts?: { reliable?: boolean; to?: string }): void;
  setState(patch: Record<string, unknown>): void;
  setSeatState(patch: Record<string, unknown>): void;
  startRound(round: number): void;
  reportResult(report: { round: number; winner: -1 | 0 | 1; scores?: [number, number] | null }): void;
  rejectReport(round: number): void;
  on(event: string, fn: (ev: any) => void): () => void;
  leave(): void;
}

export interface MpClient {
  session(opts?: { name?: string; refresh?: boolean }): Promise<MpSession>;
  leaderboard(limit?: number): Promise<LeaderboardEntry[]>;
  listLobbies(opts?: { protocol?: string }): Promise<PublicLobby[]>;
  createRoom(opts?: {
    visibility?: "private" | "public";
    protocol?: string;
    maxPlayers?: number;
    name?: string;
    meta?: Record<string, unknown>;
    relay?: RelayMode;
  }): Promise<RoomClient>;
  joinRoom(code: string, opts?: { protocol?: string; relay?: RelayMode }): Promise<RoomClient>;
  quickmatch(opts?: {
    mode?: "ranked" | "unranked";
    protocol?: string;
    size?: number;
    relay?: RelayMode;
    onProgress?: (progress: QueueProgress) => void;
  }): { promise: Promise<RoomClient>; cancel: () => void };
}

function toWsUrl(httpBase: string, path: string): string {
  const url = new URL(httpBase.replace(/\/$/, "") + path, typeof location !== "undefined" ? location.href : "http://localhost");
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.href;
}

function defaultStorage(): Pick<Storage, "getItem" | "setItem" | "removeItem"> | null {
  try { return typeof localStorage !== "undefined" ? localStorage : null; } catch { return null; }
}

export function connectMP(opts: ConnectOptions = {}): MpClient {
  const baseUrl = (opts.baseUrl ?? (typeof location !== "undefined" ? `${location.origin}/__paprika3d/mp` : "http://localhost:8787/__paprika3d/mp")).replace(/\/$/, "");
  const storageKey = opts.storageKey ?? "paprika3d.mp.token";
  const storage = opts.storage !== undefined ? opts.storage : defaultStorage();
  const doFetch = opts.fetch ?? globalThis.fetch.bind(globalThis);
  const WSCtor = opts.WebSocket ?? globalThis.WebSocket;
  const RTCCtor = opts.RTCPeerConnection ?? (typeof globalThis.RTCPeerConnection !== "undefined" ? globalThis.RTCPeerConnection : undefined);

  let cachedSession: MpSession | null = null;
  let memoryToken: string | null = null;

  const readToken = (): string | null => {
    if (memoryToken) return memoryToken;
    try { return storage?.getItem(storageKey) ?? null; } catch { return null; }
  };
  const writeToken = (tok: string | null) => {
    memoryToken = tok;
    try {
      if (tok) storage?.setItem(storageKey, tok);
      else storage?.removeItem(storageKey);
    } catch {}
  };

  async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
    const res = await doFetch(`${baseUrl}${path}`, init);
    const data = (await res.json().catch(() => ({}))) as T & { reason?: string };
    if (!res.ok) throw new Error(data.reason || `HTTP ${res.status}`);
    return data;
  }

  async function session(sOpts: { name?: string; refresh?: boolean } = {}): Promise<MpSession> {
    if (cachedSession && !sOpts.refresh && sOpts.name === undefined) return cachedSession;
    const existingToken = readToken();
    const body: Record<string, unknown> = {};
    if (existingToken) body.token = existingToken;
    const chosenName = sOpts.name ?? opts.name;
    if (chosenName !== undefined) body.name = chosenName;

    let res = await doFetch(`${baseUrl}/session`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    // If a stored token was invalidated (e.g. game changed owner), mint a fresh guest session automatically.
    if (res.status === 401 && existingToken) {
      writeToken(null);
      delete body.token;
      res = await doFetch(`${baseUrl}/session`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
    }
    const raw = (await res.json().catch(() => ({}))) as {
      token?: string; player_id?: string; name?: string | null;
      rating?: number; games?: number; wins?: number; losses?: number; draws?: number; reason?: string;
    };
    if (!res.ok || !raw.token || !raw.player_id) throw new Error(raw.reason || `session failed (${res.status})`);
    writeToken(raw.token);
    cachedSession = {
      token: raw.token,
      playerId: raw.player_id,
      name: raw.name ?? null,
      rating: raw.rating ?? STARTING_RATING,
      games: raw.games ?? 0,
      wins: raw.wins ?? 0,
      losses: raw.losses ?? 0,
      draws: raw.draws ?? 0,
    };
    return cachedSession;
  }

  async function fetchIce(token: string): Promise<RTCIceServer[]> {
    const data = await apiJson<{ iceServers: RTCIceServer[] }>("/ice", {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
      body: "{}",
    });
    return data.iceServers;
  }

  async function openRoomSocket(code: string, rOpts: { protocol?: string; relay?: RelayMode } = {}): Promise<RoomClient> {
    const sess = await session();
    const params = new URLSearchParams({ token: sess.token });
    if (rOpts.protocol) params.set("protocol", rOpts.protocol);
    const ws = new WSCtor(toWsUrl(baseUrl, `/rooms/${encodeURIComponent(code.toUpperCase())}?${params.toString()}`));

    return new Promise<RoomClient>((resolve, reject) => {
      const listeners = new Map<string, Set<(ev: any) => void>>();
      const emit = (event: string, payload: unknown) => {
        const set = listeners.get(event);
        if (!set) return;
        for (const fn of [...set]) {
          try { fn(payload); } catch {}
        }
      };

      let settledOpen = false;
      let transport: HybridTransport | null = null;
      let id = "";
      let roomCode = code.toUpperCase();
      let mode: RoomClient["mode"] = "private";
      let visibility: RoomClient["visibility"] = "private";
      let protocol = rOpts.protocol ?? "default";
      let maxPlayers = 2;
      let seat = 0;
      let playerId = sess.playerId;
      let hostId: string | null = null;
      let players: RoomPlayer[] = [];
      let state: Record<string, unknown> = {};
      let seatState: Record<string, Record<string, unknown>> = {};
      let activeRound: number | null = null;
      let settledRound = 0;

      const sendControl = (payload: unknown) => {
        if (ws.readyState !== 1) return;
        ws.send(JSON.stringify(payload));
      };

      const syncOneVOnePeer = () => {
        if (!transport || maxPlayers !== 2) return;
        const other = players.find(p => p.id !== playerId) ?? null;
        void transport.syncPeer(other ? { id: other.id, seat: other.seat } : null);
      };

      const room: RoomClient = {
        get id() { return id; },
        get code() { return roomCode; },
        get mode() { return mode; },
        get visibility() { return visibility; },
        get protocol() { return protocol; },
        get maxPlayers() { return maxPlayers; },
        get seat() { return seat; },
        get playerId() { return playerId; },
        get isHost() { return hostId === playerId; },
        get hostId() { return hostId; },
        get players() { return players; },
        get state() { return state; },
        get seatState() { return seatState; },
        get activeRound() { return activeRound; },
        get settledRound() { return settledRound; },
        get transport() { return transport?.transport ?? "ws"; },
        send(kind, data, sendOpts) {
          transport?.send(kind, data, sendOpts);
        },
        setState(patch) { sendControl({ type: "state", patch }); },
        setSeatState(patch) { sendControl({ type: "seatState", patch }); },
        startRound(round) { sendControl({ type: "start", round }); },
        reportResult(report) { sendControl({ type: "report", round: report.round, winner: report.winner, scores: report.scores ?? null }); },
        rejectReport(round) { sendControl({ type: "stillPlaying", round }); },
        on(event, fn) {
          let set = listeners.get(event);
          if (!set) { set = new Set(); listeners.set(event, set); }
          set.add(fn);
          return () => set!.delete(fn);
        },
        leave() {
          transport?.dispose();
          try { ws.close(1000, "left"); } catch {}
        },
      };

      ws.onmessage = (ev) => {
        if (typeof ev.data !== "string") return;
        let msg: Record<string, any>;
        try { msg = JSON.parse(ev.data); } catch { return; }

        if (msg.type === "welcome") {
          id = msg.roomId;
          roomCode = msg.code;
          mode = msg.mode;
          visibility = msg.visibility;
          protocol = msg.protocol;
          maxPlayers = msg.maxPlayers;
          seat = msg.seat;
          playerId = msg.playerId;
          hostId = msg.hostId;
          players = msg.players ?? [];
          state = msg.state ?? {};
          seatState = msg.seatState ?? {};
          activeRound = msg.activeRound ?? null;
          settledRound = msg.settledRound ?? 0;

          transport = new HybridTransport({
            ws,
            selfId: playerId,
            selfSeat: seat,
            maxPlayers,
            relay: rOpts.relay ?? "auto",
            webrtcTimeoutMs: opts.webrtcTimeoutMs,
            fetchIce: () => fetchIce(sess.token),
            RTCPeerConnectionCtor: RTCCtor,
            onMessage: (m) => emit("message", m),
            onTransportChange: (t) => emit("transport", { transport: t }),
          });
          syncOneVOnePeer();
          if (!settledOpen) {
            settledOpen = true;
            resolve(room);
          }
          return;
        }

        if (msg.type === "joined") {
          if (msg.player) {
            players = [...players.filter(p => p.id !== msg.player.id), msg.player].sort((a, b) => a.seat - b.seat);
          }
          hostId = msg.hostId ?? hostId;
          syncOneVOnePeer();
          emit("joined", { player: msg.player, hostId });
          return;
        }

        if (msg.type === "left") {
          players = players.filter(p => p.id !== msg.playerId);
          const prevHost = hostId;
          hostId = msg.hostId ?? null;
          syncOneVOnePeer();
          emit("left", { playerId: msg.playerId, seat: msg.seat, hostId });
          if (prevHost !== hostId) emit("host", { hostId });
          return;
        }

        if (msg.type === "host") {
          hostId = msg.hostId ?? null;
          emit("host", { hostId });
          return;
        }

        if (msg.type === "state") {
          state = msg.state ?? {};
          emit("state", { state, from: msg.from });
          return;
        }

        if (msg.type === "seatState") {
          seatState = { ...seatState, [msg.playerId]: msg.state ?? {} };
          players = players.map(p => p.id === msg.playerId ? { ...p, seatState: msg.state ?? {} } : p);
          emit("seatState", { playerId: msg.playerId, seat: msg.seat, state: msg.state ?? {} });
          return;
        }

        if (msg.type === "signal") {
          void transport?.handleSignal(msg.from, msg.data);
          return;
        }

        if (msg.type === "msg") {
          emit("message", {
            from: msg.from,
            seat: msg.seat,
            kind: msg.kind,
            data: msg.data,
            reliable: msg.reliable !== false,
            via: "ws" as TransportKind,
          });
          return;
        }

        if (msg.type === "roundStarted") {
          activeRound = msg.round;
          emit("roundStarted", { round: msg.round });
          return;
        }

        if (msg.type === "settled") {
          activeRound = null;
          settledRound = msg.round;
          const own = msg.ratings?.[playerId];
          if (own && cachedSession) {
            cachedSession = { ...cachedSession, rating: own.rating, games: own.games };
          }
          emit("settled", msg);
          return;
        }

        if (msg.type === "reportPending") {
          emit("reportPending", { round: msg.round, from: msg.from, winner: msg.winner, scores: msg.scores ?? null });
          return;
        }

        if (msg.type === "reportCancelled") {
          emit("reportCancelled", { round: msg.round, by: msg.by });
          return;
        }

        if (msg.type === "unsettled") {
          activeRound = null;
          settledRound = msg.round;
          emit("unsettled", { round: msg.round, reason: msg.reason });
          return;
        }

        if (msg.type === "error") {
          emit("error", { reason: msg.reason });
        }
      };

      ws.onerror = () => {
        if (!settledOpen) {
          settledOpen = true;
          reject(new Error("failed to connect to room"));
        } else {
          emit("error", { reason: "room socket error" });
        }
      };

      ws.onclose = (ev) => {
        transport?.dispose();
        if (!settledOpen) {
          settledOpen = true;
          reject(new Error(ev.reason || `room closed (${ev.code})`));
        } else {
          emit("closed", { code: ev.code, reason: ev.reason });
        }
      };
    });
  }

  return {
    session,
    async leaderboard(limit = 20) {
      const data = await apiJson<{ leaderboard: LeaderboardEntry[] }>(`/leaderboard?limit=${encodeURIComponent(String(limit))}`);
      return data.leaderboard;
    },
    async listLobbies(lOpts = {}) {
      const q = lOpts.protocol ? `?protocol=${encodeURIComponent(lOpts.protocol)}` : "";
      const data = await apiJson<{ lobbies: PublicLobby[] }>(`/lobbies${q}`);
      return data.lobbies;
    },
    async createRoom(cOpts = {}) {
      const sess = await session();
      const created = await apiJson<{ code: string }>("/rooms", {
        method: "POST",
        headers: { "content-type": "application/json", authorization: `Bearer ${sess.token}` },
        body: JSON.stringify({
          visibility: cOpts.visibility ?? "private",
          protocol: cOpts.protocol ?? "default",
          maxPlayers: cOpts.maxPlayers ?? 2,
          name: cOpts.name,
          meta: cOpts.meta,
        }),
      });
      return openRoomSocket(created.code, { protocol: cOpts.protocol, relay: cOpts.relay });
    },
    async joinRoom(code, jOpts = {}) {
      return openRoomSocket(code, jOpts);
    },
    quickmatch(qOpts = {}) {
      let ws: WebSocket | null = null;
      let cancelled = false;
      const promise = (async (): Promise<RoomClient> => {
        const sess = await session({ refresh: true });
        if (cancelled) throw new Error("matchmaking cancelled");
        const params = new URLSearchParams({
          token: sess.token,
          mode: qOpts.mode ?? "unranked",
          protocol: qOpts.protocol ?? "default",
          size: String(qOpts.size ?? 2),
        });
        const matched = await new Promise<{ code: string; protocol: string }>((resolve, reject) => {
          ws = new WSCtor(toWsUrl(baseUrl, `/queue?${params.toString()}`));
          let done = false;
          const finish = (err?: Error, val?: { code: string; protocol: string }) => {
            if (done) return;
            done = true;
            if (err) reject(err);
            else resolve(val!);
          };
          ws.onmessage = (ev) => {
            if (typeof ev.data !== "string") return;
            let msg: Record<string, any>;
            try { msg = JSON.parse(ev.data); } catch { return; }
            if (msg.type === "searching") {
              qOpts.onProgress?.({
                mode: msg.mode,
                rating: msg.rating,
                games: msg.games,
                band: msg.band,
                nextWidenMs: msg.nextWidenMs,
                queued: msg.queued,
              });
            } else if (msg.type === "matched") {
              finish(undefined, { code: msg.code, protocol: msg.protocol });
            } else if (msg.type === "timeout" || msg.type === "error") {
              finish(new Error(msg.reason || "matchmaking failed"));
            }
          };
          ws.onerror = () => finish(new Error("matchmaking connection failed"));
          ws.onclose = (ev) => {
            if (!done) finish(new Error(ev.reason || `queue closed (${ev.code})`));
          };
        });
        if (cancelled) throw new Error("matchmaking cancelled");
        return openRoomSocket(matched.code, { protocol: matched.protocol, relay: qOpts.relay });
      })();
      return {
        promise,
        cancel() {
          cancelled = true;
          try {
            if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: "cancel" }));
            ws?.close(1000, "cancelled");
          } catch {}
        },
      };
    },
  };
}
