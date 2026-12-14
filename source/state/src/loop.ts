// The game loop: owns requestAnimationFrame, the physics step, rewind and the bridge, so a game writes only its state,
// its bodies and `tick(inputs)`. A tick is 1/60 s of game time, and a display draws 30 to 144 frames a second, so each
// animation frame adds its elapsed time (at most 0.1 s) to what the game owes and runs one tick per 1/60 s owed, then
// renders once: two ticks a frame at 30 fps, one every other frame at 120, so `between` draws a pose between its last two
// ticks or a frame with no tick shows no move and it stutters. The rAF timestamp is the one read of time in
// the store code, and only here; the harness's fake clock passes its virtual time, 1/60 s a frame, so under it every
// frame is exactly one tick (half a millisecond of tolerance) and rewind, replay and `__clock.hold()` see no change.
// Each tick takes the last physics step into the state, then runs `tick` with the inputs act() and real key events
// ({ key, down }, `key` being the event.code) queued since the tick before, logged by rewind so back(n) replays them
// exactly; a frame's catch-up ticks after its first get no inputs, and each waits for its physics reply, so physics
// steps once per tick, in order.
// A frame's ticks start only when the last frame's are done and physics is ready: on a real clock a late worker reply,
// or a tick still taking a rewind snapshot, holds game logic off (the time stays owed) instead of running it without
// physics. Frames stay pipelined: the worker steps while the page renders. Time spent in back() is not owed.
// setState applies at once (a body's `x/y/z` through teleport) and is logged as an input, so a replay applies it again
// at the same point.
// stop() ends an instance, for a remount or a hot reload: its scheduled frame is cancelled, its two key listeners go,
// `window.__game` is released when it is still this loop's, and a tick still waiting on its physics reply or its
// snapshot does not run. Called from inside a tick, that tick is the last thing the loop runs: no pose is read and
// nothing is rendered after it. The physics client stays the caller's to close, before or after, in a tick too: left
// open, the step its last tick scheduled is still sent, so the client is ready for the loop mounted on it next; closed
// with a rewind snapshot of it still pending, that snapshot's cancellation is no error and reaches nobody as one.
import { bridge, release, type Game } from "./bridge.ts";
import { rewind, type Rewind } from "./rewind.ts";
import type { Physics } from "./physics.ts";
import type { Shape, State } from "./state.ts";

export type Loop = {
  /** Queues an input for the next tick, as a key event does. */
  act(input: unknown): void;
  /** Goes back n ticks (see rewind's back()); inputs not yet run are dropped. */
  back(n: number): Promise<number>;
  /** Ticks run, minus ticks gone back. */
  readonly now: number;
  /** A pose to draw: call the result in `render` each frame for `read()`'s numbers where they are at this frame's time,
      between their last two ticks; on the harness's clock, in step with the ticks, exactly the newest. */
  between(read: () => number[]): () => number[];
  /** Ends this loop: no frame, tick or key event reaches it again, and `window.__game` is released if it is still this
      loop's. Call it before mounting the game again; a second call does nothing. */
  stop(): void;
  readonly game: Game;
  readonly rewind: Rewind<unknown>;
};

const SET = "$set"; // a logged setState
const STEP = 1000 / 60; // ms of game time per tick

/** Starts the frame loop and sets `window.__game`. */
export function loop<S extends Shape>({ state, physics, tick, render, describe, capBytes }: {
  state: State<S>;
  physics?: Physics;
  /** The game's rules for one 1/60 s tick; reads and writes only the state, physics and the inputs. */
  tick: (inputs: any[]) => void;
  /** Draws the state; runs on every animation frame. */
  render?: () => void;
  describe: () => unknown;
  capBytes?: number;
}): Loop {
  const queue: unknown[] = [];
  let replaying = false, running: Promise<void> | null = null, last: number | null = null, owed = 0;
  let stopped = false, raf = 0;
  let alpha = 1; // where this frame draws, from the tick before the newest (0) to the newest (1); `between` reads it
  const poses: (() => void)[] = []; // `between`'s, read at every tick: a frame's later ticks run after its render
  const push = (i: unknown) => { if (!stopped) queue.push(i); };
  const game = bridge(state, { describe, act: push, physics });
  const setState = game.setState;
  game.setState = partial => { setState(partial); push({ [SET]: structuredClone(partial) }); };

  const rw = rewind<any>(state, {
    capBytes,
    // rewind hands its frame's promise to the harness clock, which reports a rejection as an error: a snapshot cancelled
    // by stop() and close() is none, so it resolves to nothing (a stopped loop reads no snapshot); any other rejects
    extra: physics && {
      snapshot: () => physics!.snapshot().catch((e: unknown) => { if (!stopped) throw e; }),
      restore: (s: any) => physics!.restore(s),
      settle: () => physics!.settle(),
    },
    step(inputs) {
      if (stopped) return; // a tick whose snapshot or physics reply came back after stop()
      if (replaying) for (const i of inputs) if (i?.[SET]) setState(i[SET]); // live, it was applied when called
      if (physics && !physics.step()) throw new Error("a frame ran before its physics step came back");
      // the game's own error is reported even from the tick that stopped the loop, whose frame reports nothing else
      try { tick(inputs.filter(i => !i?.[SET])); } catch (e) { if (stopped && !replaying) reportError(e); throw e; }
      if (stopped) return; // stopped from inside the tick: its pose readers may read what the game has just disposed of
      for (const note of poses) note();
    },
  });
  // A frame stays running until its last tick's physics reply is back, which ready() would wait for anyway; render() has
  // already run by then, so the worker still steps while the page draws. A paused clock holds the whole of it: holds made
  // after a frame's first await (a snapshot tick's step) would otherwise land after the clock moved on.
  const run = async (n: number) => {
    // an error ends the frame's ticks: its catch-up ticks would only report it again. The tick that stopped the loop
    // settles its physics step too: off the harness's clock nothing else sends the step it scheduled, and the client,
    // left open, was never ready again for the loop mounted on it next (a closed client has dropped that step: nothing
    // is sent). What a stopped loop's cancelled work rejects with is no error
    try { for (let i = 0; i < n && !stopped; i++) { await rw.frame(i ? [] : queue.splice(0)); await physics?.settle(); } } catch (e) { if (!stopped) reportError(e); } finally { running = null; }
  };
  const frame = (now: number) => {
    if (stopped) return; // a frame the browser had already taken off its queue
    raf = requestAnimationFrame(frame);
    const elapsed = last === null ? STEP : now - last;
    owed = replaying ? 0 : Math.min(owed + elapsed, 100); last = now;
    const clock = (globalThis as { __clock?: { hold?(p: Promise<unknown>): void } }).__clock;
    let n = 0;
    if (!running && !replaying && (physics?.ready ?? true) && owed >= STEP - 0.5) {
      n = Math.floor((owed + 0.5) / STEP); owed -= n * STEP; // ±0.5 ms: the fake clock's 16.667 ms is one tick, never none or two
      running = run(n);
      clock?.hold?.(running);
    }
    if (stopped) return; // stopped by this frame's own tick: the renderer may be disposed of
    // on the harness's clock the state as it is, so a look shows what observe says; else past 1 for the ticks still to run
    alpha = clock && n === 1 && Math.abs(elapsed - STEP) <= 0.5 ? 1 : Math.max(n - 1, 0) + Math.min(Math.max(owed / STEP, 0), 1);
    render?.();
  };
  raf = requestAnimationFrame(frame);
  // keys by event.code (`KeyW`, `Space`), which Shift and the layout leave alone; a held key's repeats are no new press
  type Key = Event & { key?: string; code?: string; repeat?: boolean };
  const down = (e: Key) => { if (!e.repeat) game.act({ key: e.code || e.key }); };
  const up = (e: Key) => game.act({ key: e.code || e.key, down: false });
  addEventListener("keydown", down);
  addEventListener("keyup", up);

  return {
    act: game.act,
    async back(n) {
      replaying = true;
      try { await running; if (stopped) return rw.now; queue.length = 0; return await rw.back(n); } finally { replaying = false; }
    },
    stop() {
      if (stopped) return;
      stopped = true;
      (globalThis as { cancelAnimationFrame?(id: number): void }).cancelAnimationFrame?.(raf); // absent off a browser: the frame's own check ends it
      removeEventListener("keydown", down);
      removeEventListener("keyup", up);
      queue.length = 0;
      release(game);
    },
    get now() { return rw.now; },
    between(read) {
      let cur = read(), was = cur;
      poses.push(() => { was = cur; cur = read(); });
      return () => cur.map((v, i) => { const a = was[i] ?? v; return a + (v - a) * alpha; });
    },
    game,
    rewind: rw,
  };
}
