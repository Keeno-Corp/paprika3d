// Hybrid transport for @paprika3d/mp:
// - 3-16 player rooms (or relay: "ws"): Room WebSocket relay directly (seamless host migration & guest-to-guest routing).
// - 1v1 rooms (maxPlayers === 2, relay: "auto" | "turn"): negotiates one RTCPeerConnection with two DataChannels:
//   `reliable` (ordered SCTP) and `fast` (unordered, maxRetransmits: 0, drops on >48 KB buffer).
//   Falls back transparently to Room WebSocket if WebRTC fails within 4s OR drops mid-match, preserving reliable sends.

export type RelayMode = "auto" | "turn" | "ws";
export type TransportKind = "webrtc-direct" | "webrtc-turn" | "ws";

export interface SocketLike {
  readonly readyState: number;
  send(data: string): void;
  close(code?: number, reason?: string): void;
}

export interface TransportConfig {
  ws: SocketLike;
  selfId: string;
  selfSeat: number;
  maxPlayers: number;
  relay: RelayMode;
  webrtcTimeoutMs?: number;
  fetchIce: () => Promise<RTCIceServer[]>;
  RTCPeerConnectionCtor?: typeof globalThis.RTCPeerConnection;
  onMessage: (ev: { from: string; seat: number; kind: string; data: unknown; reliable: boolean; via: TransportKind }) => void;
  onTransportChange: (transport: TransportKind) => void;
}

const FAST_BACKPRESSURE_BYTES = 48_000;
const WEBRTC_CONNECT_TIMEOUT_MS = 4_000;

export class HybridTransport {
  private mode: TransportKind = "ws";
  private pc: RTCPeerConnection | null = null;
  private reliableCh: RTCDataChannel | null = null;
  private fastCh: RTCDataChannel | null = null;
  private peerId: string | null = null;
  private peerSeat = -1;
  private pendingCandidates: RTCIceCandidateInit[] = [];
  private remoteDescSet = false;
  private connectTimer: ReturnType<typeof setTimeout> | null = null;
  private disposed = false;
  private wsFallbackLocked = false;

  constructor(private cfg: TransportConfig) {
    if (cfg.maxPlayers > 2 || cfg.relay === "ws" || !cfg.RTCPeerConnectionCtor) {
      this.wsFallbackLocked = true;
    }
  }

  get transport(): TransportKind {
    return this.mode;
  }

  private setMode(next: TransportKind): void {
    if (this.mode === next) return;
    this.mode = next;
    this.cfg.onTransportChange(next);
  }

  /** Called when 1v1 peer presence changes so WebRTC can start automatically between the two seats. */
  async syncPeer(peer: { id: string; seat: number } | null): Promise<void> {
    if (this.disposed || this.wsFallbackLocked) return;
    if (!peer) {
      this.teardownWebRTC(false);
      return;
    }
    if (this.peerId === peer.id && this.pc) return;
    this.teardownWebRTC(false);
    this.peerId = peer.id;
    this.peerSeat = peer.seat;
    const isOfferer = this.cfg.selfSeat < peer.seat;
    await this.setupPeerConnection(isOfferer);
  }

  private async setupPeerConnection(isOfferer: boolean): Promise<void> {
    const Ctor = this.cfg.RTCPeerConnectionCtor;
    if (!Ctor || !this.peerId || this.disposed) return;
    const targetPeer = this.peerId;
    let iceServers: RTCIceServer[] = [{ urls: ["stun:stun.cloudflare.com:3478"] }];
    try {
      iceServers = await this.cfg.fetchIce();
    } catch {
      // Fall back to default STUN if /ice temporarily fails.
    }
    if (this.disposed || this.peerId !== targetPeer) return;

    const rtcConfig: RTCConfiguration = {
      iceServers,
      ...(this.cfg.relay === "turn" ? { iceTransportPolicy: "relay" } : {}),
    };
    const pc = new Ctor(rtcConfig);
    this.pc = pc;
    this.remoteDescSet = false;
    this.pendingCandidates = [];

    const fallback = () => {
      if (this.pc !== pc) return;
      this.teardownWebRTC(true);
    };

    this.connectTimer = setTimeout(() => {
      if (this.pc === pc && this.mode === "ws") fallback();
    }, this.cfg.webrtcTimeoutMs ?? WEBRTC_CONNECT_TIMEOUT_MS);

    pc.onicecandidate = (ev) => {
      if (this.pc !== pc || !ev.candidate || !this.peerId) return;
      this.sendWs({ type: "signal", to: this.peerId, data: { candidate: ev.candidate.toJSON ? ev.candidate.toJSON() : ev.candidate } });
    };

    pc.onconnectionstatechange = () => {
      if (this.pc !== pc) return;
      if (pc.connectionState === "failed" || pc.connectionState === "closed") fallback();
      else if (pc.connectionState === "disconnected" && this.mode !== "ws") fallback();
    };

    const bindChannel = (ch: RTCDataChannel) => {
      if (ch.label === "reliable") this.reliableCh = ch;
      else if (ch.label === "fast") this.fastCh = ch;
      else return;

      const onOpen = () => {
        if (this.pc !== pc) return;
        if (this.reliableCh?.readyState === "open" && this.fastCh?.readyState === "open") {
          if (this.connectTimer) { clearTimeout(this.connectTimer); this.connectTimer = null; }
          this.setMode(this.cfg.relay === "turn" ? "webrtc-turn" : "webrtc-direct");
          this.detectRoute(pc);
        }
      };
      const onDrop = () => {
        if (this.pc !== pc) return;
        if (this.mode !== "ws") fallback();
      };
      ch.onopen = onOpen;
      ch.onclose = onDrop;
      ch.onerror = onDrop;
      ch.onmessage = (ev) => {
        if (this.pc !== pc || typeof ev.data !== "string") return;
        let parsed: unknown;
        try { parsed = JSON.parse(ev.data); } catch { return; }
        if (!Array.isArray(parsed) || parsed.length !== 2 || typeof parsed[0] !== "string") return;
        this.cfg.onMessage({
          from: targetPeer,
          seat: this.peerSeat,
          kind: parsed[0],
          data: parsed[1],
          reliable: ch.label === "reliable",
          via: this.mode,
        });
      };
      if (ch.readyState === "open") onOpen();
    };

    if (isOfferer) {
      bindChannel(pc.createDataChannel("reliable", { ordered: true }));
      bindChannel(pc.createDataChannel("fast", { ordered: false, maxRetransmits: 0 }));
      try {
        const offer = await pc.createOffer();
        if (this.pc !== pc) return;
        await pc.setLocalDescription(offer);
        this.sendWs({ type: "signal", to: targetPeer, data: { sdp: pc.localDescription ?? offer } });
      } catch {
        fallback();
      }
    } else {
      pc.ondatachannel = (ev) => {
        if (this.pc !== pc) return;
        bindChannel(ev.channel);
      };
    }
  }

  async handleSignal(from: string, data: unknown): Promise<void> {
    if (this.disposed || this.wsFallbackLocked || !data || typeof data !== "object") return;
    const payload = data as { sdp?: RTCSessionDescriptionInit; candidate?: RTCIceCandidateInit };
    if (!this.pc && payload.sdp?.type === "offer") {
      this.peerId = from;
      await this.setupPeerConnection(false);
    }
    const pc = this.pc;
    if (!pc || this.peerId !== from) return;

    try {
      if (payload.sdp) {
        await pc.setRemoteDescription(payload.sdp);
        this.remoteDescSet = true;
        for (const c of this.pendingCandidates.splice(0)) {
          await pc.addIceCandidate(c).catch(() => {});
        }
        if (payload.sdp.type === "offer") {
          const answer = await pc.createAnswer();
          if (this.pc !== pc) return;
          await pc.setLocalDescription(answer);
          this.sendWs({ type: "signal", to: from, data: { sdp: pc.localDescription ?? answer } });
        }
      } else if (payload.candidate) {
        if (this.remoteDescSet) {
          await pc.addIceCandidate(payload.candidate).catch(() => {});
        } else {
          this.pendingCandidates.push(payload.candidate);
        }
      }
    } catch {
      this.teardownWebRTC(true);
    }
  }

  private async detectRoute(pc: RTCPeerConnection): Promise<void> {
    if (!pc.getStats) return;
    try {
      const stats = await pc.getStats();
      if (this.pc !== pc || this.mode === "ws") return;
      for (const row of stats.values() as Iterable<Record<string, unknown>>) {
        if (row.type !== "transport" || typeof row.selectedCandidatePairId !== "string") continue;
        const pair = stats.get(row.selectedCandidatePairId) as Record<string, unknown> | undefined;
        if (!pair) continue;
        const local = stats.get(pair.localCandidateId as string) as Record<string, unknown> | undefined;
        const remote = stats.get(pair.remoteCandidateId as string) as Record<string, unknown> | undefined;
        if (local?.candidateType === "relay" || remote?.candidateType === "relay") {
          this.setMode("webrtc-turn");
          return;
        }
        if (local?.candidateType && remote?.candidateType) {
          this.setMode("webrtc-direct");
          return;
        }
      }
    } catch {
      // Route diagnostics are optional.
    }
  }

  send(kind: string, data: unknown, opts: { reliable?: boolean; to?: string } = {}): void {
    if (this.disposed) return;
    const reliable = opts.reliable !== false;

    if (this.mode !== "ws" && (!opts.to || opts.to === this.peerId)) {
      const ch = reliable ? this.reliableCh : this.fastCh;
      if (ch && ch.readyState === "open") {
        if (!reliable && (ch.bufferedAmount ?? 0) > FAST_BACKPRESSURE_BYTES) return;
        try {
          ch.send(JSON.stringify([kind, data]));
          return;
        } catch {
          // Mid-match DataChannel failure: fall back to WebSocket immediately and resend reliable messages.
          this.teardownWebRTC(true);
          if (!reliable) return;
        }
      } else {
        this.teardownWebRTC(true);
        if (!reliable) return;
      }
    }

    this.sendWs({
      type: "msg",
      kind,
      data,
      reliable,
      ...(opts.to ? { to: opts.to } : {}),
    });
  }

  private sendWs(payload: unknown): void {
    if (this.cfg.ws.readyState !== 1) return;
    try { this.cfg.ws.send(JSON.stringify(payload)); } catch {}
  }

  private teardownWebRTC(lockWsFallback: boolean): void {
    if (this.connectTimer) { clearTimeout(this.connectTimer); this.connectTimer = null; }
    try { this.reliableCh?.close(); } catch {}
    try { this.fastCh?.close(); } catch {}
    try { this.pc?.close(); } catch {}
    this.reliableCh = null;
    this.fastCh = null;
    this.pc = null;
    this.pendingCandidates = [];
    this.remoteDescSet = false;
    if (lockWsFallback) this.wsFallbackLocked = true;
    this.setMode("ws");
  }

  dispose(): void {
    this.disposed = true;
    this.teardownWebRTC(true);
  }
}
