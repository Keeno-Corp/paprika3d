// Builds dist/paprika-mp.js (zero-dependency browser ESM client) and dist/paprika-mp.d.ts.
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { header, noteInputs } from "../fx/build.ts";

export async function buildMp(version?: string, inputs?: Set<string>): Promise<string> {
  const r = await Bun.build({
    entrypoints: [join(import.meta.dir, "src", "index.ts")],
    format: "esm",
    target: "browser",
    minify: false,
    metafile: !!inputs,
  });
  if (!r.success) throw new AggregateError(r.logs, "mp build failed");
  noteInputs(r, inputs);
  return header("@paprika3d/mp", version)
    + "// every export's signature and docs: paprika-mp.d.ts beside this file\n"
    + (await r.outputs[0]!.text()).replace(/^\/\/ .*\.ts\n/gm, "");
}

export function buildMpTypes(version?: string): string {
  return header("@paprika3d/mp", version) + `export declare const STARTING_RATING: number;
export declare const PLACEMENTS: number;
export declare function eloDelta(us: number, them: number, games: number, outcome: 0 | 0.5 | 1): number;

export type RelayMode = "auto" | "turn" | "ws";
export type TransportKind = "webrtc-direct" | "webrtc-turn" | "ws";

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

export interface RoomMessageEvent {
  from: string;
  seat: number;
  kind: string;
  data: unknown;
  reliable: boolean;
  via: TransportKind;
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
  on(event: "message", fn: (ev: RoomMessageEvent) => void): () => void;
  on(event: "joined", fn: (ev: { player: RoomPlayer; hostId: string | null }) => void): () => void;
  on(event: "left", fn: (ev: { playerId: string; seat: number; hostId: string | null }) => void): () => void;
  on(event: "host", fn: (ev: { hostId: string | null }) => void): () => void;
  on(event: "state", fn: (ev: { state: Record<string, unknown>; from: string }) => void): () => void;
  on(event: "seatState", fn: (ev: { playerId: string; seat: number; state: Record<string, unknown> }) => void): () => void;
  on(event: "roundStarted", fn: (ev: { round: number }) => void): () => void;
  on(event: "settled", fn: (ev: SettledEvent) => void): () => void;
  on(event: "unsettled", fn: (ev: { round: number; reason: string }) => void): () => void;
  on(event: "transport", fn: (ev: { transport: TransportKind }) => void): () => void;
  on(event: "closed", fn: (ev: { code: number; reason: string }) => void): () => void;
  on(event: "error", fn: (ev: { reason: string }) => void): () => void;
  on(event: string, fn: (ev: any) => void): () => void;
  leave(): void;
}

export interface ConnectOptions {
  baseUrl?: string;
  storageKey?: string;
  name?: string;
  fetch?: typeof globalThis.fetch;
  WebSocket?: typeof globalThis.WebSocket;
  RTCPeerConnection?: typeof globalThis.RTCPeerConnection;
  storage?: Pick<Storage, "getItem" | "setItem" | "removeItem"> | null;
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

export declare function connectMP(opts?: ConnectOptions): MpClient;
`;
}

if (import.meta.main) {
  const dist = join(import.meta.dir, "dist");
  mkdirSync(dist, { recursive: true });
  await Bun.write(join(dist, "paprika-mp.js"), await buildMp());
  await Bun.write(join(dist, "paprika-mp.d.ts"), buildMpTypes());
}
