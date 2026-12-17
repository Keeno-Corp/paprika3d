// @paprika3d/mp 0.8.0, written by paprika3d's open tool: ship it with the page; each open rewrites it unless it is newer
// every export's signature and docs: paprika-mp.d.ts beside this file
var FAST_BACKPRESSURE_BYTES = 48000;
var WEBRTC_CONNECT_TIMEOUT_MS = 4000;

class HybridTransport {
  cfg;
  mode = "ws";
  pc = null;
  reliableCh = null;
  fastCh = null;
  peerId = null;
  peerSeat = -1;
  pendingCandidates = [];
  remoteDescSet = false;
  connectTimer = null;
  disposed = false;
  wsFallbackLocked = false;
  constructor(cfg) {
    this.cfg = cfg;
    if (cfg.maxPlayers > 2 || cfg.relay === "ws" || !cfg.RTCPeerConnectionCtor) {
      this.wsFallbackLocked = true;
    }
  }
  get transport() {
    return this.mode;
  }
  setMode(next) {
    if (this.mode === next)
      return;
    this.mode = next;
    this.cfg.onTransportChange(next);
  }
  async syncPeer(peer) {
    if (this.disposed || this.wsFallbackLocked)
      return;
    if (!peer) {
      this.teardownWebRTC(false);
      return;
    }
    if (this.peerId === peer.id && this.pc)
      return;
    this.teardownWebRTC(false);
    this.peerId = peer.id;
    this.peerSeat = peer.seat;
    const isOfferer = this.cfg.selfSeat < peer.seat;
    await this.setupPeerConnection(isOfferer);
  }
  async setupPeerConnection(isOfferer) {
    const Ctor = this.cfg.RTCPeerConnectionCtor;
    if (!Ctor || !this.peerId || this.disposed)
      return;
    const targetPeer = this.peerId;
    let iceServers = [{ urls: ["stun:stun.cloudflare.com:3478"] }];
    try {
      iceServers = await this.cfg.fetchIce();
    } catch {}
    if (this.disposed || this.peerId !== targetPeer)
      return;
    const rtcConfig = {
      iceServers,
      ...this.cfg.relay === "turn" ? { iceTransportPolicy: "relay" } : {}
    };
    const pc = new Ctor(rtcConfig);
    this.pc = pc;
    this.remoteDescSet = false;
    this.pendingCandidates = [];
    const fallback = () => {
      if (this.pc !== pc)
        return;
      this.teardownWebRTC(true);
    };
    this.connectTimer = setTimeout(() => {
      if (this.pc === pc && this.mode === "ws")
        fallback();
    }, this.cfg.webrtcTimeoutMs ?? WEBRTC_CONNECT_TIMEOUT_MS);
    pc.onicecandidate = (ev) => {
      if (this.pc !== pc || !ev.candidate || !this.peerId)
        return;
      this.sendWs({ type: "signal", to: this.peerId, data: { candidate: ev.candidate.toJSON ? ev.candidate.toJSON() : ev.candidate } });
    };
    pc.onconnectionstatechange = () => {
      if (this.pc !== pc)
        return;
      if (pc.connectionState === "failed" || pc.connectionState === "closed")
        fallback();
      else if (pc.connectionState === "disconnected" && this.mode !== "ws")
        fallback();
    };
    const bindChannel = (ch) => {
      if (ch.label === "reliable")
        this.reliableCh = ch;
      else if (ch.label === "fast")
        this.fastCh = ch;
      else
        return;
      const onOpen = () => {
        if (this.pc !== pc)
          return;
        if (this.reliableCh?.readyState === "open" && this.fastCh?.readyState === "open") {
          if (this.connectTimer) {
            clearTimeout(this.connectTimer);
            this.connectTimer = null;
          }
          this.setMode(this.cfg.relay === "turn" ? "webrtc-turn" : "webrtc-direct");
          this.detectRoute(pc);
        }
      };
      const onDrop = () => {
        if (this.pc !== pc)
          return;
        if (this.mode !== "ws")
          fallback();
      };
      ch.onopen = onOpen;
      ch.onclose = onDrop;
      ch.onerror = onDrop;
      ch.onmessage = (ev) => {
        if (this.pc !== pc || typeof ev.data !== "string")
          return;
        let parsed;
        try {
          parsed = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (!Array.isArray(parsed) || parsed.length !== 2 || typeof parsed[0] !== "string")
          return;
        this.cfg.onMessage({
          from: targetPeer,
          seat: this.peerSeat,
          kind: parsed[0],
          data: parsed[1],
          reliable: ch.label === "reliable",
          via: this.mode
        });
      };
      if (ch.readyState === "open")
        onOpen();
    };
    if (isOfferer) {
      bindChannel(pc.createDataChannel("reliable", { ordered: true }));
      bindChannel(pc.createDataChannel("fast", { ordered: false, maxRetransmits: 0 }));
      try {
        const offer = await pc.createOffer();
        if (this.pc !== pc)
          return;
        await pc.setLocalDescription(offer);
        this.sendWs({ type: "signal", to: targetPeer, data: { sdp: pc.localDescription ?? offer } });
      } catch {
        fallback();
      }
    } else {
      pc.ondatachannel = (ev) => {
        if (this.pc !== pc)
          return;
        bindChannel(ev.channel);
      };
    }
  }
  async handleSignal(from, data) {
    if (this.disposed || this.wsFallbackLocked || !data || typeof data !== "object")
      return;
    const payload = data;
    if (!this.pc && payload.sdp?.type === "offer") {
      this.peerId = from;
      await this.setupPeerConnection(false);
    }
    const pc = this.pc;
    if (!pc || this.peerId !== from)
      return;
    try {
      if (payload.sdp) {
        await pc.setRemoteDescription(payload.sdp);
        this.remoteDescSet = true;
        for (const c of this.pendingCandidates.splice(0)) {
          await pc.addIceCandidate(c).catch(() => {});
        }
        if (payload.sdp.type === "offer") {
          const answer = await pc.createAnswer();
          if (this.pc !== pc)
            return;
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
  async detectRoute(pc) {
    if (!pc.getStats)
      return;
    try {
      const stats = await pc.getStats();
      if (this.pc !== pc || this.mode === "ws")
        return;
      for (const row of stats.values()) {
        if (row.type !== "transport" || typeof row.selectedCandidatePairId !== "string")
          continue;
        const pair = stats.get(row.selectedCandidatePairId);
        if (!pair)
          continue;
        const local = stats.get(pair.localCandidateId);
        const remote = stats.get(pair.remoteCandidateId);
        if (local?.candidateType === "relay" || remote?.candidateType === "relay") {
          this.setMode("webrtc-turn");
          return;
        }
        if (local?.candidateType && remote?.candidateType) {
          this.setMode("webrtc-direct");
          return;
        }
      }
    } catch {}
  }
  send(kind, data, opts = {}) {
    if (this.disposed)
      return;
    const reliable = opts.reliable !== false;
    if (this.mode !== "ws" && (!opts.to || opts.to === this.peerId)) {
      const ch = reliable ? this.reliableCh : this.fastCh;
      if (ch && ch.readyState === "open") {
        if (!reliable && (ch.bufferedAmount ?? 0) > FAST_BACKPRESSURE_BYTES)
          return;
        try {
          ch.send(JSON.stringify([kind, data]));
          return;
        } catch {
          this.teardownWebRTC(true);
          if (!reliable)
            return;
        }
      } else {
        this.teardownWebRTC(true);
        if (!reliable)
          return;
      }
    }
    this.sendWs({
      type: "msg",
      kind,
      data,
      reliable,
      ...opts.to ? { to: opts.to } : {}
    });
  }
  sendWs(payload) {
    if (this.cfg.ws.readyState !== 1)
      return;
    try {
      this.cfg.ws.send(JSON.stringify(payload));
    } catch {}
  }
  teardownWebRTC(lockWsFallback) {
    if (this.connectTimer) {
      clearTimeout(this.connectTimer);
      this.connectTimer = null;
    }
    try {
      this.reliableCh?.close();
    } catch {}
    try {
      this.fastCh?.close();
    } catch {}
    try {
      this.pc?.close();
    } catch {}
    this.reliableCh = null;
    this.fastCh = null;
    this.pc = null;
    this.pendingCandidates = [];
    this.remoteDescSet = false;
    if (lockWsFallback)
      this.wsFallbackLocked = true;
    this.setMode("ws");
  }
  dispose() {
    this.disposed = true;
    this.teardownWebRTC(true);
  }
}

var STARTING_RATING = 1000;
var PLACEMENTS = 10;
function eloDelta(us, them, games, outcome) {
  const expected = 1 / (1 + 10 ** ((them - us) / 400));
  const k = games < PLACEMENTS ? 40 : 20;
  const change = k * (outcome - expected);
  const rounded = Math.sign(change) * Math.round(Math.abs(change));
  return Math.max(-1e4 - us, Math.min(1e4 - us, rounded)) || 0;
}
function toWsUrl(httpBase, path) {
  const url = new URL(httpBase.replace(/\/$/, "") + path, typeof location !== "undefined" ? location.href : "http://localhost");
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.href;
}
function defaultStorage() {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}
function connectMP(opts = {}) {
  const baseUrl = (opts.baseUrl ?? (typeof location !== "undefined" ? `${location.origin}/__paprika3d/mp` : "http://localhost:8787/__paprika3d/mp")).replace(/\/$/, "");
  const storageKey = opts.storageKey ?? "paprika3d.mp.token";
  const storage = opts.storage !== undefined ? opts.storage : defaultStorage();
  const doFetch = opts.fetch ?? globalThis.fetch.bind(globalThis);
  const WSCtor = opts.WebSocket ?? globalThis.WebSocket;
  const RTCCtor = opts.RTCPeerConnection ?? (typeof globalThis.RTCPeerConnection !== "undefined" ? globalThis.RTCPeerConnection : undefined);
  let cachedSession = null;
  let memoryToken = null;
  const readToken = () => {
    if (memoryToken)
      return memoryToken;
    try {
      return storage?.getItem(storageKey) ?? null;
    } catch {
      return null;
    }
  };
  const writeToken = (tok) => {
    memoryToken = tok;
    try {
      if (tok)
        storage?.setItem(storageKey, tok);
      else
        storage?.removeItem(storageKey);
    } catch {}
  };
  async function apiJson(path, init = {}) {
    const res = await doFetch(`${baseUrl}${path}`, init);
    const data = await res.json().catch(() => ({}));
    if (!res.ok)
      throw new Error(data.reason || `HTTP ${res.status}`);
    return data;
  }
  async function session(sOpts = {}) {
    if (cachedSession && !sOpts.refresh && sOpts.name === undefined)
      return cachedSession;
    const existingToken = readToken();
    const body = {};
    if (existingToken)
      body.token = existingToken;
    const chosenName = sOpts.name ?? opts.name;
    if (chosenName !== undefined)
      body.name = chosenName;
    let res = await doFetch(`${baseUrl}/session`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body)
    });
    if (res.status === 401 && existingToken) {
      writeToken(null);
      delete body.token;
      res = await doFetch(`${baseUrl}/session`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body)
      });
    }
    const raw = await res.json().catch(() => ({}));
    if (!res.ok || !raw.token || !raw.player_id)
      throw new Error(raw.reason || `session failed (${res.status})`);
    writeToken(raw.token);
    cachedSession = {
      token: raw.token,
      playerId: raw.player_id,
      name: raw.name ?? null,
      rating: raw.rating ?? STARTING_RATING,
      games: raw.games ?? 0,
      wins: raw.wins ?? 0,
      losses: raw.losses ?? 0,
      draws: raw.draws ?? 0
    };
    return cachedSession;
  }
  async function fetchIce(token) {
    const data = await apiJson("/ice", {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
      body: "{}"
    });
    return data.iceServers;
  }
  async function openRoomSocket(code, rOpts = {}) {
    const sess = await session();
    const params = new URLSearchParams({ token: sess.token });
    if (rOpts.protocol)
      params.set("protocol", rOpts.protocol);
    const ws = new WSCtor(toWsUrl(baseUrl, `/rooms/${encodeURIComponent(code.toUpperCase())}?${params.toString()}`));
    return new Promise((resolve, reject) => {
      const listeners = new Map;
      const emit = (event, payload) => {
        const set = listeners.get(event);
        if (!set)
          return;
        for (const fn of [...set]) {
          try {
            fn(payload);
          } catch {}
        }
      };
      let settledOpen = false;
      let transport = null;
      let id = "";
      let roomCode = code.toUpperCase();
      let mode = "private";
      let visibility = "private";
      let protocol = rOpts.protocol ?? "default";
      let maxPlayers = 2;
      let seat = 0;
      let playerId = sess.playerId;
      let hostId = null;
      let players = [];
      let state = {};
      let seatState = {};
      let activeRound = null;
      let settledRound = 0;
      const sendControl = (payload) => {
        if (ws.readyState !== 1)
          return;
        ws.send(JSON.stringify(payload));
      };
      const syncOneVOnePeer = () => {
        if (!transport || maxPlayers !== 2)
          return;
        const other = players.find((p) => p.id !== playerId) ?? null;
        transport.syncPeer(other ? { id: other.id, seat: other.seat } : null);
      };
      const room = {
        get id() {
          return id;
        },
        get code() {
          return roomCode;
        },
        get mode() {
          return mode;
        },
        get visibility() {
          return visibility;
        },
        get protocol() {
          return protocol;
        },
        get maxPlayers() {
          return maxPlayers;
        },
        get seat() {
          return seat;
        },
        get playerId() {
          return playerId;
        },
        get isHost() {
          return hostId === playerId;
        },
        get hostId() {
          return hostId;
        },
        get players() {
          return players;
        },
        get state() {
          return state;
        },
        get seatState() {
          return seatState;
        },
        get activeRound() {
          return activeRound;
        },
        get settledRound() {
          return settledRound;
        },
        get transport() {
          return transport?.transport ?? "ws";
        },
        send(kind, data, sendOpts) {
          transport?.send(kind, data, sendOpts);
        },
        setState(patch) {
          sendControl({ type: "state", patch });
        },
        setSeatState(patch) {
          sendControl({ type: "seatState", patch });
        },
        startRound(round) {
          sendControl({ type: "start", round });
        },
        reportResult(report) {
          sendControl({ type: "report", round: report.round, winner: report.winner, scores: report.scores ?? null });
        },
        rejectReport(round) {
          sendControl({ type: "stillPlaying", round });
        },
        on(event, fn) {
          let set = listeners.get(event);
          if (!set) {
            set = new Set;
            listeners.set(event, set);
          }
          set.add(fn);
          return () => set.delete(fn);
        },
        leave() {
          transport?.dispose();
          try {
            ws.close(1000, "left");
          } catch {}
        }
      };
      ws.onmessage = (ev) => {
        if (typeof ev.data !== "string")
          return;
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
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
            onTransportChange: (t) => emit("transport", { transport: t })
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
            players = [...players.filter((p) => p.id !== msg.player.id), msg.player].sort((a, b) => a.seat - b.seat);
          }
          hostId = msg.hostId ?? hostId;
          syncOneVOnePeer();
          emit("joined", { player: msg.player, hostId });
          return;
        }
        if (msg.type === "left") {
          players = players.filter((p) => p.id !== msg.playerId);
          const prevHost = hostId;
          hostId = msg.hostId ?? null;
          syncOneVOnePeer();
          emit("left", { playerId: msg.playerId, seat: msg.seat, hostId });
          if (prevHost !== hostId)
            emit("host", { hostId });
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
          players = players.map((p) => p.id === msg.playerId ? { ...p, seatState: msg.state ?? {} } : p);
          emit("seatState", { playerId: msg.playerId, seat: msg.seat, state: msg.state ?? {} });
          return;
        }
        if (msg.type === "signal") {
          transport?.handleSignal(msg.from, msg.data);
          return;
        }
        if (msg.type === "msg") {
          emit("message", {
            from: msg.from,
            seat: msg.seat,
            kind: msg.kind,
            data: msg.data,
            reliable: msg.reliable !== false,
            via: "ws"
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
      const data = await apiJson(`/leaderboard?limit=${encodeURIComponent(String(limit))}`);
      return data.leaderboard;
    },
    async listLobbies(lOpts = {}) {
      const q = lOpts.protocol ? `?protocol=${encodeURIComponent(lOpts.protocol)}` : "";
      const data = await apiJson(`/lobbies${q}`);
      return data.lobbies;
    },
    async createRoom(cOpts = {}) {
      const sess = await session();
      const created = await apiJson("/rooms", {
        method: "POST",
        headers: { "content-type": "application/json", authorization: `Bearer ${sess.token}` },
        body: JSON.stringify({
          visibility: cOpts.visibility ?? "private",
          protocol: cOpts.protocol ?? "default",
          maxPlayers: cOpts.maxPlayers ?? 2,
          name: cOpts.name,
          meta: cOpts.meta
        })
      });
      return openRoomSocket(created.code, { protocol: cOpts.protocol, relay: cOpts.relay });
    },
    async joinRoom(code, jOpts = {}) {
      return openRoomSocket(code, jOpts);
    },
    quickmatch(qOpts = {}) {
      let ws = null;
      let cancelled = false;
      const promise = (async () => {
        const sess = await session({ refresh: true });
        if (cancelled)
          throw new Error("matchmaking cancelled");
        const params = new URLSearchParams({
          token: sess.token,
          mode: qOpts.mode ?? "unranked",
          protocol: qOpts.protocol ?? "default",
          size: String(qOpts.size ?? 2)
        });
        const matched = await new Promise((resolve, reject) => {
          ws = new WSCtor(toWsUrl(baseUrl, `/queue?${params.toString()}`));
          let done = false;
          const finish = (err, val) => {
            if (done)
              return;
            done = true;
            if (err)
              reject(err);
            else
              resolve(val);
          };
          ws.onmessage = (ev) => {
            if (typeof ev.data !== "string")
              return;
            let msg;
            try {
              msg = JSON.parse(ev.data);
            } catch {
              return;
            }
            if (msg.type === "searching") {
              qOpts.onProgress?.({
                mode: msg.mode,
                rating: msg.rating,
                games: msg.games,
                band: msg.band,
                nextWidenMs: msg.nextWidenMs,
                queued: msg.queued
              });
            } else if (msg.type === "matched") {
              finish(undefined, { code: msg.code, protocol: msg.protocol });
            } else if (msg.type === "timeout" || msg.type === "error") {
              finish(new Error(msg.reason || "matchmaking failed"));
            }
          };
          ws.onerror = () => finish(new Error("matchmaking connection failed"));
          ws.onclose = (ev) => {
            if (!done)
              finish(new Error(ev.reason || `queue closed (${ev.code})`));
          };
        });
        if (cancelled)
          throw new Error("matchmaking cancelled");
        return openRoomSocket(matched.code, { protocol: matched.protocol, relay: qOpts.relay });
      })();
      return {
        promise,
        cancel() {
          cancelled = true;
          try {
            if (ws && ws.readyState === 1)
              ws.send(JSON.stringify({ type: "cancel" }));
            ws?.close(1000, "cancelled");
          } catch {}
        }
      };
    }
  };
}
export {
  PLACEMENTS,
  STARTING_RATING,
  connectMP,
  eloDelta
};
