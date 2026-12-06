// Requests the page has in flight, for `eval` (src/eval.ts): code that polls a real load with setTimeout(0) or a frame
// (a canvas built once a model loads) had the clock stepped as fast as the page allows, so 3,600 frames went by in
// 1.3-2.5 s of real time and the eval stopped before the load came (14 of 34 cap hits). While a request is in flight,
// eval paces its steps to real frames. fetch, XMLHttpRequest and an <img>'s src are counted: three's FileLoader,
// ImageBitmapLoader and ImageLoader load through them. `inflight()` lists each with its real age in ms.
(() => {
  const h = window.__harness;
  if (!h) return;
  const realNow = () => Performance.prototype.now.call(performance), live = new Map();
  let id = 0;
  const begin = (url) => { const k = ++id; let u = String(url); try { u = new URL(u, location.href).href; } catch {} live.set(k, { url: u, at: realNow() }); return () => live.delete(k); };
  h.inflight = () => [...live.values()].map(r => ({ url: r.url, age: realNow() - r.at }));
  const fetch0 = window.fetch;
  if (fetch0) window.fetch = function (input, init) {
    const end = begin(input?.url ?? input);
    try { const p = fetch0.call(this, input, init); p.then(end, end); return p; } catch (e) { end(); throw e; }
  };
  const X = window.XMLHttpRequest?.prototype;
  if (X) {
    const open = X.open, send = X.send;
    X.open = function (method, url) { this.__paprika3dUrl = url; return open.apply(this, arguments); };
    X.send = function () {
      const end = begin(this.__paprika3dUrl);
      this.addEventListener("loadend", end, { once: true });
      try { return send.apply(this, arguments); } catch (e) { end(); throw e; }
    };
  }
  const I = window.HTMLImageElement?.prototype, src = I && Object.getOwnPropertyDescriptor(I, "src");
  const imgs = new WeakMap(); // an image's load in flight: a new src ends the old one's, whose load never fires
  if (src?.set) Object.defineProperty(I, "src", { ...src, set(v) {
    imgs.get(this)?.();
    src.set.call(this, v);
    if (/^(?:data|blob):/.test(String(v)) || !String(v)) return;
    const end = begin(v), done = () => { end(); imgs.delete(this); this.removeEventListener("load", done); this.removeEventListener("error", done); };
    imgs.set(this, done);
    this.addEventListener("load", done); this.addEventListener("error", done);
  } });
})();
