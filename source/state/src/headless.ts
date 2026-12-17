// Browser-free fixed-timestep runner over shaped state: drives `tick(inputs)` and optional Rapier `physics` in Bun or
// Node without requestAnimationFrame, DOM listeners, reportError, or globalThis.__game. Shares the same `bridge()`
// observe/setState semantics and `rewind()` snapshot/replay core as `loop()`. Setting `capBytes: 0` bypasses rewind
// snapshotting and input logging for uncapped rollouts and balance sweeps.
import { bridge, type Game } from "./bridge.ts";
import { rewind, type Rewind } from "./rewind.ts";
import type { Physics } from "./physics.ts";
import type { Shape, State } from "./state.ts";

export type HeadlessLoop = {
  /** Queues an input for the next tick. */
  act(input: unknown): void;
  /** Runs `n` fixed 1/60 s ticks sequentially, awaiting physics settlement on each tick, and resolves to `now`. */
  step(n?: number): Promise<number>;
  /** Returns `state.toJSON()`. */
  observe(): Record<string, unknown>;
  /** Applies a partial state update immediately (teleporting moved bodies) and logs it for rewind when enabled. */
  setState(partial: Record<string, any>): void;
  /** Rewinds `n` ticks; throws if rewind was disabled (`capBytes: 0`). */
  back(n: number): Promise<number>;
  /** Stops accepting inputs or further ticks; does not close `physics` (caller owns it) or touch `globalThis.__game`. */
  stop(): void;
  /** Ticks run, minus ticks gone back. */
  readonly now: number;
  readonly game: Game;
  readonly rewind: Rewind<unknown> | undefined;
};

const SET = "$set";

/** Creates a browser-free simulation runner over shaped state and optional physics. */
export function headless<S extends Shape>({ state, physics, tick, describe = () => ({}), capBytes }: {
  state: State<S>;
  physics?: Physics;
  /** The game's rules for one 1/60 s tick; reads and writes only the state, physics and the inputs. */
  tick: (inputs: any[]) => void;
  describe?: () => unknown;
  /** Rewind history byte cap (default 4 MiB); pass `0` to disable snapshotting and input logging for fast rollouts. */
  capBytes?: number;
}): HeadlessLoop {
  const queue: unknown[] = [];
  let replaying = false, stopped = false, ticks = 0;
  const push = (i: unknown) => { if (!stopped) queue.push(i); };
  const game = bridge(state, { describe, act: push, physics, attach: false });
  const rawSetState = game.setState;
  const useRewind = capBytes !== 0;

  game.setState = partial => {
    rawSetState(partial);
    if (useRewind) push({ [SET]: structuredClone(partial) });
  };

  const runTick = (inputs: any[]) => {
    if (stopped) return;
    if (replaying) for (const i of inputs) if (i?.[SET]) rawSetState(i[SET]);
    if (physics && !physics.step()) throw new Error("a frame ran before its physics step came back");
    tick(inputs.filter(i => !i?.[SET]));
  };

  const rw = useRewind
    ? rewind<any>(state, {
      capBytes,
      extra: physics && {
        snapshot: () => physics.snapshot(),
        restore: (s: any) => physics.restore(s),
        settle: () => physics.settle(),
      },
      step: runTick,
    })
    : undefined;

  return {
    act: game.act,
    observe: () => game.observe(),
    setState: partial => game.setState(partial),
    async step(n = 1) {
      if (!Number.isInteger(n) || n < 0) throw new Error(`step(n) needs a whole number of ticks, not ${n}`);
      for (let i = 0; i < n && !stopped; i++) {
        const inputs = i === 0 ? queue.splice(0) : [];
        if (rw) {
          await rw.frame(inputs);
        } else {
          runTick(inputs);
          ticks++;
        }
        await physics?.settle();
      }
      return rw ? rw.now : ticks;
    },
    async back(n: number) {
      if (!rw) throw new Error("headless: back() requires rewind (omit capBytes or pass capBytes > 0)");
      replaying = true;
      try {
        if (stopped) return rw.now;
        queue.length = 0;
        return await rw.back(n);
      } finally {
        replaying = false;
      }
    },
    stop() {
      if (stopped) return;
      stopped = true;
      queue.length = 0;
    },
    get now() { return rw ? rw.now : ticks; },
    game,
    rewind: rw,
  };
}
