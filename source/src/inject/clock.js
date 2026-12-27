// Fake clock and seeded Math.random, injected before any page script runs.
// The harness owns time so a check can step a game frame by frame and get the same result every run:
// requestAnimationFrame, performance.now, Date, timers, idle callbacks and event timestamps all run on one virtual time that only moves
// on (await) __clock.step(), or with real time (times a scale) after __clock.resume(). Paused unless
// window.__harnessConfig.paused is false. While a paused game boots, timers (one-shot and intervals) fire in due
// order on virtual time, one per real macrotask so the game's loads can interleave, but never past BOOT_MS of
// virtual time; later timers wait for a step. So react-three-fiber's debounced canvas measure and React's Suspense
// retries can finish, and a timer loop runs the same number of times on every load. No animation frame runs during boot.
// The harness polls endBoot(): boot ends once window.__game exists, or once a renderer or canvas context exists, the game has asked for a
// frame or drawn one, and the page has stayed idle (no boot timer, WebAssembly compile or request pending) across two
// polls; frame 0 then starts at FRAME0.
// Code that compiles WebAssembly in a worker reports it with __clock.compiling(+1) and (-1), since the wrapper here
// sees only the main thread. __clock.hold(p) makes a paused step wait for p (a worker's reply, a macrotask) before the
// next frame; a rejected hold, or one still pending after HOLD_MS of real time, is reported, not fatal. With resume()
// hold does nothing.
// Math.random is mulberry32 seeded from __harnessConfig.seed.
(() => {
  const cfg = window.__harnessConfig || {};
  const realRaf = window.requestAnimationFrame.bind(window);
  const realSetTimeout = window.setTimeout.bind(window);
  const realClearTimeout = window.clearTimeout.bind(window);
  const realSetInterval = window.setInterval.bind(window);
  const realClearInterval = window.clearInterval.bind(window);
  const RealDate = Date;
  const EPOCH = 1_800_000_000_000; // fixed wall-clock start, so Date.now() is the same on every run
  const FRAME0 = 60_000; // virtual time of frame 0, past any boot
  const BOOT_MS = 2_000; // virtual time boot may use; covers a debounced measure and Suspense retries

  let now = 0, scale = 1, running = false, last = 0, held = [], stepping = 0, pace = 0;

  // mulberry32. A draw takes its numbers from a stream of its own (drawing > 0, set by devtools.js around each top-level
  // render): three makes uuids from Math.random for what it creates while drawing, so a { wait, draw: false } run gave
  // the game other numbers and spawned its logs elsewhere
  let seed = 0, drawSeed = 0x2545f491, drawing = 0;
  const reseed = (n) => { seed = n >>> 0; };
  const mulberry = (s) => {
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  Math.random = () => drawing ? mulberry(drawSeed = (drawSeed + 0x6d2b79f5) >>> 0) : mulberry(seed = (seed + 0x6d2b79f5) >>> 0);
  reseed(cfg.seed ?? 1);

  performance.now = () => now;
  function FakeDate(...a) {
    if (!new.target) return new RealDate(EPOCH + now).toString();
    return new RealDate(...(a.length ? a : [EPOCH + now]));
  }
  FakeDate.prototype = RealDate.prototype;
  RealDate.prototype.constructor = FakeDate; // or new Date().constructor.now() is the real time
  FakeDate.now = () => Math.floor(EPOCH + now); // whole milliseconds, like the real one
  FakeDate.parse = RealDate.parse;
  FakeDate.UTC = RealDate.UTC;
  window.Date = FakeDate;

  // Animation frames: callbacks queued until the next virtual frame.
  let frames = new Map(), nextFrame = 1;
  window.requestAnimationFrame = (cb) => { frames.set(nextFrame, cb); return nextFrame++; };
  window.cancelAnimationFrame = (id) => { frames.delete(id); };

  // Timers: a binary heap on (due, id), fired in order as virtual time passes them. A cleared timer stays in the heap
  // until it reaches the top (`live` maps each id to its current entry): a sorted array with shift, splice and
  // findIndex took 16 ms a frame for 10,000 timers that re-arm, and 1.3 ms for 100 debounces among 10,000 pending.
  const timers = [], live = new Map(), realIds = new Map(); let nextTimer = 1, virtualTimers = 0;
  const before = (a, b) => a.due < b.due || (a.due === b.due && a.id < b.id);
  const swap = (i, j) => { const x = timers[i]; timers[i] = timers[j]; timers[j] = x; };
  const insert = (t) => {
    live.set(t.id, t);
    let i = timers.push(t) - 1;
    while (i > 0) { const p = (i - 1) >> 1; if (!before(timers[i], timers[p])) break; swap(i, p); i = p; }
    return t.id;
  };
  const drop = () => { // removes the top
    const last = timers.pop();
    if (!timers.length) return;
    timers[0] = last;
    for (let i = 0; ;) {
      const l = 2 * i + 1, r = l + 1;
      let m = i;
      if (l < timers.length && before(timers[l], timers[m])) m = l;
      if (r < timers.length && before(timers[r], timers[m])) m = r;
      if (m === i) break;
      swap(i, m); i = m;
    }
  };
  /** The next timer to fire, or undefined; cleared ones at the top are dropped on the way. */
  const next = () => { while (timers.length && live.get(timers[0].id) !== timers[0]) drop(); return timers[0]; };
  const VITE_STACK = /(?:\/@vite\/|@vite\/client)/;
  let devClient = false;
  const isViteCaller = (delay) => {
    const d = +delay || 0;
    if (d < 0 || d > 60_000) return false;
    const prev = Error.stackTraceLimit;
    let stack = "";
    try {
      if (typeof prev === "number") Error.stackTraceLimit = 8;
      stack = new Error().stack || "";
    } finally {
      if (typeof prev === "number") Error.stackTraceLimit = prev;
    }
    if (VITE_STACK.test(stack)) { devClient = true; return true; }
    return false;
  };
  let booting = true, pumping = false;
  const add = (cb, delay, args, repeat) => {
    virtualTimers++;
    const ms = Math.max(1, +delay || 0); // at least 1 ms, so a timer that re-arms itself cannot stall a step
    const t = { id: nextTimer++, due: now + ms, cb, args, every: repeat ? ms : 0 };
    insert(t);
    pump0();
    return t.id;
  };
  const addReal = (cb, delay, args, repeat) => {
    const id = nextTimer++;
    if (repeat) {
      realIds.set(id, [realSetInterval(cb, delay, ...args), true]);
    } else {
      const rid = realSetTimeout((...a) => {
        realIds.delete(id);
        typeof cb === "function" ? cb(...a) : (0, eval)(String(cb));
      }, delay, ...args);
      realIds.set(id, [rid, false]);
    }
    return id;
  };
  /** True while boot still has a timer due inside BOOT_MS to fire. */
  const bootPending = () => booting && !running && !window.__game && next()?.due <= BOOT_MS;
  // A MessageChannel macrotask, not setTimeout(0), which Chrome clamps to 4 ms once nested.
  const boot = new MessageChannel();
  boot.port1.onmessage = () => {
    pumping = false;
    if (!bootPending()) return;
    runTimers(next().due, 1);
    pump0();
  };
  const pump0 = () => { if (!pumping && bootPending()) { pumping = true; boot.port2.postMessage(0); } };
  // A WebAssembly compile (Rapier's init) finishes off-thread with no timer or request to show it is pending.
  let compiling = 0;
  const tell = (s) => { try { window.__paprika3dProgress?.(s); } catch {} };
  for (const k of ["compile", "compileStreaming", "instantiate", "instantiateStreaming"]) {
    const real = WebAssembly[k];
    if (!real) continue;
    WebAssembly[k] = function (...a) {
      const p = real.apply(WebAssembly, a);
      compiling++;
      tell("w" + compiling);
      const done = () => { compiling--; tell("w" + compiling); };
      p.then(done, done); // runs before the caller's own then, so a continuation never sees a stale count
      return p;
    };
  }
  // The server's watchdog hears these on its own session while the main thread is busy (src/browser.ts Game.progress):
  // a frame stepped is progress, and a WebGL link or WebGPU pipeline in flight in the GPU process holds the main thread
  // for as long as SwiftShader takes (a minute on a TSL page) without being a loop.
  let gpuCompiles = 0, told = -Infinity;
  const linking = new Map();
  const compileLog = [];
  let compileTotalMs = 0, compileCount = 0, compileDepth = 0;
  const recordCompile = (label, ms, topLevel) => {
    if (!(ms > 0)) return;
    compileCount++;
    if (topLevel) compileTotalMs += ms;
    const rounded = Math.round(ms);
    if (rounded >= 5) {
      const clean = String(label || "shader").replace(/\s+/g, " ").trim().slice(0, 80);
      compileLog.push({ label: clean, ms: rounded });
      if (compileLog.length > 200) {
        compileLog.sort((a, b) => b.ms - a.ms);
        compileLog.length = 100;
      }
      tell("d:" + rounded + ":" + clean.slice(0, 60));
    }
  };
  const compiles = (d) => { gpuCompiles = Math.max(0, gpuCompiles + d); tell("c" + (gpuCompiles + linking.size)); };
  for (const C of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    const P = C?.prototype;
    if (!P) continue;
    const link = P.linkProgram, param = P.getProgramParameter, use = P.useProgram, del = P.deleteProgram;
    const linked = (p) => {
      const t0 = linking.get(p);
      if (t0 === undefined) return;
      linking.delete(p);
      recordCompile("webgl-program", realNow() - t0, compileDepth === 0);
      compiles(0);
    };
    P.linkProgram = function (p) { if (!linking.has(p)) linking.set(p, realNow()); compiles(0); return link.apply(this, arguments); };
    P.getProgramParameter = function (p) { const r = param.apply(this, arguments); if (linking.size) linked(p); return r; };
    P.useProgram = function (p) { const r = use.apply(this, arguments); if (linking.size) linked(p); return r; };
    P.deleteProgram = function (p) { if (linking.size) linked(p); return del.apply(this, arguments); };
  }
  const D = window.GPUDevice?.prototype;
  if (D) for (const k of ["createRenderPipeline", "createComputePipeline", "createRenderPipelineAsync", "createComputePipelineAsync"]) {
    const real = D[k];
    if (!real) continue;
    D[k] = function () {
      const t0 = realNow(), label = (arguments[0] && typeof arguments[0].label === "string" && arguments[0].label) ? arguments[0].label : k;
      const top = compileDepth === 0;
      compiles(1);
      let r;
      try { r = real.apply(this, arguments); } catch (e) { compiles(-1); throw e; }
      // a pipeline made at once compiles on the GPU timeline: done when the queue's work is
      const done = () => { recordCompile(label, realNow() - t0, top); compiles(-1); };
      const p = k.endsWith("Async") ? r : this.queue.onSubmittedWorkDone();
      Promise.resolve(p).then(done, done);
      return r;
    };
  }
  // Track three.js renderer.compile / compileAsync durations so slow-load reports can name shader compile cost.
  const wrappedRenderers = new WeakSet();
  const wrapRendererCompile = (r) => {
    if (!r || wrappedRenderers.has(r)) return;
    if (typeof r.compile !== "function" && typeof r.compileAsync !== "function") return;
    wrappedRenderers.add(r);
    const labelOf = (obj, fallback) => {
      const mat = obj && !Array.isArray(obj.material) ? obj.material : null;
      return (mat && (mat.name || mat.type)) || (obj && (obj.name || obj.type)) || fallback;
    };
    if (typeof r.compile === "function") {
      const orig = r.compile;
      r.compile = function (obj) {
        const t0 = realNow(), top = compileDepth++ === 0;
        compiles(1);
        try { return orig.apply(this, arguments); }
        finally { compileDepth--; recordCompile(labelOf(obj, "compile"), realNow() - t0, top); compiles(-1); }
      };
    }
    if (typeof r.compileAsync === "function") {
      const orig = r.compileAsync;
      r.compileAsync = function (obj) {
        const t0 = realNow(), top = compileDepth++ === 0;
        compiles(1);
        let res;
        try { res = orig.apply(this, arguments); }
        catch (e) { compileDepth--; compiles(-1); throw e; }
        const done = () => { compileDepth--; recordCompile(labelOf(obj, "compileAsync"), realNow() - t0, top); compiles(-1); };
        return Promise.resolve(res).then(v => { done(); return v; }, e => { done(); throw e; });
      };
    }
  };
  if (window.__THREE_DEVTOOLS__?.addEventListener) {
    window.__THREE_DEVTOOLS__.addEventListener("observe", (e) => wrapRendererCompile(e?.detail));
  }
  for (const r of window.__harness?.renderers ?? []) wrapRendererCompile(r);
  const clear = (id) => {
    const real = realIds.get(id);
    if (real) {
      realIds.delete(id);
      (real[1] ? realClearInterval : realClearTimeout)(real[0]);
      return;
    }
    live.delete(id);
    // a far timer set and cleared every frame never reaches the top: rebuild once cleared ones outnumber live ones
    if (timers.length > 2 * live.size + 64) {
      const kept = timers.filter(t => live.get(t.id) === t).sort((a, b) => before(a, b) ? -1 : 1); // sorted is a heap
      timers.length = 0; timers.push(...kept);
    }
  };
  window.setTimeout = (cb, delay, ...args) => isViteCaller(delay) ? addReal(cb, delay, args, false) : add(cb, delay, args, false);
  window.setInterval = (cb, delay, ...args) => isViteCaller(delay) ? addReal(cb, delay, args, true) : add(cb, delay, args, true);
  window.clearTimeout = clear;
  window.clearInterval = clear;
  // Idle callbacks fired on real time, even while paused; here they are timers. The time they report left is real,
  // so a loop that works while time remains still ends. realNow is `eval`'s too: agents found in-page timing read 0
  // here and left for their own browser to profile.
  const realNow = () => Performance.prototype.now.call(performance);
  window.requestIdleCallback = (cb, opts) => add(() => { const end = realNow() + 10; cb({ didTimeout: false, timeRemaining: () => Math.max(0, end - realNow()) }); }, 1, [], false);
  window.cancelIdleCallback = clear;
  // An event's timeStamp is real time: a key held over stepped frames measured 52 ms one run and 402 ms the next.
  // It reads the virtual time the event was first looked at, which a handler does when it runs.
  const stamps = new WeakMap();
  Object.defineProperty(Event.prototype, "timeStamp", { configurable: true, get() {
    let t = stamps.get(this);
    if (t === undefined) stamps.set(this, t = now);
    return t;
  } });

  /** Fires timers due by `end` in order (at most `max`), moving virtual time to each. */
  function runTimers(end, max = Infinity) {
    while (max-- > 0 && next()?.due <= end) {
      const t = timers[0];
      drop(); live.delete(t.id);
      now = t.due;
      if (t.every) insert({ ...t, due: t.due + t.every });
      try { typeof t.cb === "function" ? t.cb(...t.args) : (0, eval)(String(t.cb)); } catch (e) { reportError(e); }
    }
  }

  // CSS animations and transitions (and element.animate()) ran on real time while the game was stepped, so a look caught
  // a loading veil part-way through its fade and a paused page never cleared it (AA-3D: agents patched their
  // overlays to display:none). Each frame pauses every running one and moves it on by the frame's time; one that reaches
  // its end is finished, so its transitionend or animationend still fires. One the page paused itself is left alone.
  const mine = new WeakSet();
  function animate(dt) {
    for (const a of document.getAnimations?.() ?? []) {
      if (typeof ScrollTimeline !== "undefined" && a.timeline instanceof ScrollTimeline) continue; // scroll-driven (and view()): follows the scroll, not time; its currentTime is a percentage, so setting a time threw
      if (a.playState === "running") { mine.add(a); a.pause(); }
      else if (a.playState !== "paused" || !mine.has(a)) continue;
      const rate = a.playbackRate, t = (a.currentTime ?? 0) + dt * rate, end = a.effect?.getComputedTiming().endTime ?? Infinity;
      if (rate >= 0 ? t >= end : t <= 0) a.finish(); else a.currentTime = t;
    }
  }

  // the longest one frame has held the main thread, told when it grows: the harness waits that kind of silence out
  // instead of closing the page as hung (a 40 s software frame after a 30 s bound, #335)
  let slowest = 0;
  const heldFor = (began) => { const ms = realNow() - began; if (ms > 1000 && ms > slowest) { slowest = ms; tell("h" + Math.round(ms)); } };

  /** Moves virtual time by dt: moves CSS animations on, fires due timers in order, then one animation frame. */
  function frame(dt) {
    const began = realNow();
    if (realNow() - told > 250) { told = realNow(); tell("f"); }
    animate(dt);
    const end = now + dt;
    runTimers(end);
    now = end;
    const cbs = frames; frames = new Map();
    for (const cb of cbs.values()) try { cb(now); } catch (e) { reportError(e); } // one throw must not skip the rest, as in a browser
    heldFor(began);
    if (realNow() - told > 250) { told = realNow(); tell("f"); }
  }

  // On a software renderer (cfg.software, set by the harness once it knows) every frame, stepped or real-time, ends with
  // a GPU sync: with --disable-frame-rate-limit and the compositor on SwiftShader nothing paces frames to the GPU, so 60
  // paused steps left 38 s of GPU work for the next call to pay and a running page's screenshot never came (#25). A GPU
  // pays nothing: there the sync cost 3% and slowed sheets.
  const sync = () => cfg.software ? window.__harness?.sync() : undefined;
  // when the main thread last ran a real task, as a step knows it: each step ends by posting one, so back-to-back steps
  // in one evaluate (feel's watch) count their frames together and separate calls start afresh
  let yielded = realNow();
  const realTick = () => new Promise(ok => { const c = new MessageChannel(); c.port1.onmessage = () => { c.port1.close(); ok(); }; c.port2.postMessage(0); });

  // One pump chain per resume: resume, pause and resume again within one real frame left the first chain's start
  // pending, and both ran (half the frames with dt 0).
  let chain = 0;
  // With a pace, a running clock asks for its next frame only once that many real ms have passed since this one began,
  // as a 60 Hz screen paces frames: Chrome here runs them uncapped (--disable-frame-rate-limit), 0.4 ms apart on a light
  // page (`interact` record). A frame asked for and skipped would not do: one that draws nothing waits a 16.7 ms tick of
  // its own, so frames came the work plus 16.7 ms apart (22 ms on a 4 ms page).
  const pump = (c) => (t) => {
    if (!running || c !== chain) return;
    const began = realNow();
    frame((t - last) * scale);
    last = t;
    const next = () => {
      heldFor(began);
      if (realNow() - told > 250) { told = realNow(); tell("f"); }
      const wait = pace - (realNow() - began);
      if (pace && wait > 1) realSetTimeout(() => realRaf(pump(c)), wait - 1); // the frame comes a little after the timer
      else realRaf(pump(c));
    };
    // WebGPU's sync is a promise: the next frame waits for it, or 0.9 ms frames queued 40 s of SwiftShader work for
    // perf's next sync to pay (#268); a lost device must not raise a page error
    const s = sync();
    if (s?.then) s.then(next, next); else next();
  };

  // real time, so a dead worker's reply cannot stall a step (and the harness's tool queue) until puppeteer gives up;
  // long enough for a worker's start-up, which compiles its WebAssembly inside a held promise
  const HOLD_MS = 30_000;
  const settle = p => new Promise(ok => {
    const t = realSetTimeout(() => { reportError(new Error(`__clock.hold: a held promise is still pending after ${HOLD_MS / 1000} s`)); ok(); }, HOLD_MS);
    Promise.resolve(p).catch(reportError).finally(() => { realClearTimeout(t); ok(); });
  });

  async function step(n = 1, dt = 1000 / 60) {
    booting = false;
    stepping++;
    try { for (let i = 0; i < n; i++) {
      const began = realNow();
      frame(dt);
      // a browser runs every microtask before the next frame; a callback that awaits an async function needs a few
      // turns, and with one it ran every other frame. 16 turns, still no task, so nothing from outside slips in.
      for (let k = 0; k < 16; k++) await null;
      const h = held; held = [];
      if (h.length) await Promise.all(h.map(settle));
      if (cfg.software) { await sync(); heldFor(began); if (realNow() - told > 250) { told = realNow(); tell("f"); } }
      // a step is one main-thread task as long as its frames: a real task each second lets guarded()'s ping answer,
      // which reads 30 s of silence as hung. The second counts across calls: feel's one-frame steps in one evaluate,
      // each just under a second on SwiftShader, never yielded and the page was closed
      if (realNow() - yielded > 1000) { await realTick(); yielded = realNow(); }
    } } finally { stepping--; realTick().then(() => { yielded = realNow(); }); }
    return now;
  }

  window.__clock = {
    /** Runs n frames of unscaled dt ms and resolves to the new time. Each frame is its own turn, as in a browser: microtasks
        the frame queued (promise callbacks, the runtime layer's end of frame) run before the next frame starts,
        and so do the promises held so far. */
    step,
    /** Runs n frames scaled by the current timescale (for interact and video stepping, leaving measurement callers unscaled). */
    stepScaled(n = 1, dt = 1000 / 60) { return step(n, dt * scale); },
    /** Awaits GPU work completion plus two real browser animation frames (bounded by a short real timeout) so Blink
        commits DOM and WebGL/WebGPU swap-chain updates before screenshot readback. */
    async present(timeoutMs = 250) {
      try { await window.__harness?.sync?.(); } catch {}
      await new Promise(ok => {
        let done = false;
        const finish = () => { if (done) return; done = true; realClearTimeout(t); ok(); };
        const t = realSetTimeout(finish, timeoutMs);
        realRaf(() => { if (!done) realRaf(finish); });
      });
    },
    hold(p) { if (!running) held.push(p); },
    compiling(delta) { compiling = Math.max(0, compiling + delta); tell("w" + compiling); },
    compiles: () => ({ count: compileCount, totalMs: Math.round(compileTotalMs), slowest: [...compileLog].sort((a, b) => b.ms - a.ms).slice(0, 5) }),
    progress: (phase) => { tell(phase ? "p:" + phase : "f"); },
    now: () => now,
    realNow,
    /** Resolves after ms of real time, paused or not. */
    realSleep: (ms) => new Promise(ok => realSetTimeout(ok, ms)),
    /** Resolves on the next real task: a MessageChannel message, which Chrome does not clamp as it does a nested setTimeout(0). */
    realTick,
    /** How many virtual timers and animation frames were ever scheduled: a change while paused means code waits on the clock. */
    scheduled: () => virtualTimers + nextFrame,
    paused: () => !running && !stepping, // a step in progress (the eval's own code stepping) is moving the clock
    booting: () => booting,
    devClient: () => devClient,
    pause() { running = false; },
    resume() { booting = false; if (running) return; running = true; const c = ++chain; realRaf(t => { if (c === chain) { last = t; realRaf(pump(c)); } }); },
    timescale(x) { if (x !== undefined) scale = x; return scale; },
    /** The least real ms between frames of a running clock (0: every real frame). */
    pace(ms) { pace = ms; },
    reseed,
    seed: () => seed,
    drawing(delta) { drawing += delta; },
    /** Ends boot when the game is ready and returns "booted"; otherwise returns "idle" or "busy". Ready means
        window.__game exists, or `quiet` (the harness saw "idle" on its last poll and has no request in flight)
        and a renderer or canvas context exists with no boot timer left inside BOOT_MS and no WebAssembly compiling, and the game has
        asked for a frame or drawn one, unless `late` (the harness has seen it quiet with neither for 3 s): a game still
        decoding its models (image decode, glTF parse) shows no request or timer, and booting then answered `open`
        with no __game and no frame (AA-3D colosseum). "unframed" is idle with no frame asked for or drawn. One call, so
        nothing the page schedules can slip between the check and the end of boot. */
    endBoot(quiet, late) {
      const h = window.__harness, idle = !!(h?.renderers.length || h?.rawCanvas()) && compiling === 0 && !bootPending(), framed = frames.size > 0 || h.views.size > 0;
      if (window.__game || (quiet && idle && (framed || late))) { booted(); return "booted"; }
      return idle ? framed ? "idle" : "unframed" : "busy";
    },
    booted,
  };
  /** Ends boot and moves to virtual time FRAME0, pending timers keeping their remaining delays (like a suspended tab),
      so frame 0 has the same now() on every load even when the game's own boot took a different path. */
  function booted() {
    booting = false;
    const gap = running ? 0 : FRAME0 - now; // boot stays inside BOOT_MS; a running clock already moves on real time
    for (const t of timers) t.due += gap;
    now += gap;
  }
  if (cfg.paused === false) window.__clock.resume();
})();
