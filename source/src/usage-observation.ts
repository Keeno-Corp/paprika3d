import { basic, basicBit, bit, dateUTC, detailBit, empty, toolBit, type Basic, type Detail, type Flags, type OpenWhy } from "./public-usage.ts";

type Failure = "refused" | "noPage" | "timeout" | "browser" | "cancelled" | "otherError" | "evalThrow" | "openLoad" | "noGame" | "navigated" | "slotFull";
type Retry = { day: string; pending: number; page?: WeakRef<object> | null; observed?: boolean; overlap?: boolean };
const retries = { open: new WeakMap<object, Retry>(), look: new WeakMap<object, Retry>() };
const opened = new WeakMap<object, string>(), saved = new WeakMap<object, string>();

/** One explicit RPC. Keep only typed facts and local object identity. Never hold a request, reply or project name. */
export class UsageCall {
  readonly day = dateUTC();
  private flags = empty();
  private retry?: Retry;
  private slot?: { game: object | null };
  private failure: Failure = "otherError";
  private why?: OpenWhy;
  private pageTypes = 0;
  private openedPage?: object;

  constructor(private tool: string, private start: number, private diagnostic: boolean) {
    this.flags.tried = toolBit(tool);
  }

  started(at: number) { this.start = at; }

  options(args: Record<string, unknown>) {
    if (this.tool === "look" && !args.at) this.flags.basic |= bit(basic, "imageRequest");
    if (!this.diagnostic) return;
    if (this.tool === "look") {
      if (args.compare) this.note("compare");
      if (args.cameras || args.viewports || args.sheet || args.scroll) this.note("multiView");
    }
    if (this.tool === "interact") {
      if (args.save !== undefined) this.note("saveRequested");
      if (args.expectVisual) this.note("visual");
      if (args.record) this.note("record");
      if (args.look) this.note("playWithLook");
    }
    if (this.tool === "perf" && args.optimize) this.note("optimize");
    if (this.tool === "asset_search" && args.pick) this.note("assetPicked");
  }

  track(slot: { game: object | null }) {
    if (this.tool !== "look" && this.tool !== "open") return;
    this.slot = slot;
    const map = retries[this.tool];
    let r = map.get(slot);
    if (r?.day !== this.day) { r = { day: this.day, pending: 0 }; map.set(slot, r); }
    if (++r.pending > 1) r.overlap = true;
    this.retry = r;
  }

  page(game: object, three: boolean, fiber: boolean, gpu: boolean) {
    this.openedPage = game;
    this.pageTypes = (three ? bit(basic, "three") : 0) | (fiber ? bit(basic, "r3f") : 0) | (gpu ? bit(basic, "webgpu") : 0);
  }

  saved(game: object) {
    if (this.diagnostic) { this.note("saved"); saved.set(game, this.day); }
  }
  testing(game: object) {
    if (saved.get(game) === this.day) this.note("testAfterSave");
  }
  inspected(game: object) {
    if (opened.get(game) === this.day) this.note("lookAfterOpen");
  }

  note(flag: Detail) { if (this.diagnostic) this.flags.details |= detailBit(flag); }
  private noteOutcome(flag: Basic) {
    this.flags.basic |= basicBit(flag);
    if (this.diagnostic && detailBit(flag as Detail)) this.flags.details |= detailBit(flag as Detail);
  }
  fail(flag: Exclude<Failure, "refused" | "cancelled" | "otherError">, why?: OpenWhy) { this.failure = flag; this.why = why; }

  finish(reply: { isError?: boolean; content: { type: string; data?: string }[] } | undefined,
    cancelled: boolean, refused: boolean, now = Date.now(), diagnostics = this.diagnostic): Flags {
    const f = this.flags, ok = !!reply && !reply.isError && !cancelled;
    if (now - this.start >= 1000) f.slow = f.tried;
    if (now - this.start >= 10000) f.verySlow = f.tried;
    if (ok) {
      f.ok = f.tried;
      if (this.tool === "open") {
        f.basic |= this.pageTypes;
        // Settings can finish loading while the first open is in flight.
        if (diagnostics && this.openedPage) opened.set(this.openedPage, this.day);
      }
      if (f.basic & bit(basic, "imageRequest")) {
        f.basic |= bit(basic, reply.content.some(c => c.type === "image" && !!c.data) ? "image" : "textOnly");
      }
    } else {
      f.errors = f.tried;
      this.noteOutcome(cancelled ? "cancelled" : refused ? "refused" : this.failure);
      if (this.why && this.failure === "openLoad" && !cancelled && !refused) this.noteOutcome(this.why);
      if (this.tool === "test" && !(f.details & detailBit("testEmpty"))) {
        f.details &= ~(detailBit("testPassed") | detailBit("testFailed"));
        this.note("testIncomplete");
      }
    }
    const r = this.retry;
    if (r && (this.tool === "open" || this.tool === "look")) {
      r.pending--;
      if (!ok) this.noteOutcome(`${this.tool}Error`);
      // Ambiguous overlaps and replaced pages cannot establish a follow-up.
      if (r.overlap) { if (!r.pending) { r.overlap = false; r.page = undefined; } }
      else if (!r.observed && r.page !== undefined) {
        if (this.tool === "open" || (r.page === null ? this.slot?.game === null : r.page.deref() === this.slot?.game)) this.noteOutcome(ok ? `${this.tool}Recovered` : `${this.tool}Repeated`);
        r.observed = true;
      } else if (!ok && !r.observed) r.page = this.slot?.game ? new WeakRef(this.slot.game) : null;
    }
    return f;
  }
}
