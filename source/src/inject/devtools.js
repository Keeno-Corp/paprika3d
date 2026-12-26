// three.js's own devtools hook, injected before any page script runs.
// Every three build announces itself (register: revision) and each Scene and renderer it creates (observe)
// to window.__THREE_DEVTOOLS__ when that exists. Collecting them into window.__harness lets the harness
// find and inspect a game's scene without the game exporting anything.
// Each renderer's render (WebGLRenderer and WebGPURenderer) is wrapped to remember, per scene, the renderer and camera that last drew it
// (`views`; a render to the screen wins over one to a render target), and render and clear are wrapped to keep the
// last frame's top-level calls in order (`frame`: scene, camera, target, autoClear flags, tone mapping and output colour space, or a clear), so look()
// can draw that frame again, HUD and overlay scenes included. `raw` keeps the unwrapped render, so that redraw skips
// the runtime layer's switches; anything the harness draws itself runs with `depth` raised so it is not recorded.
// `audio` counts sounds started (Web Audio sources and media play()), for feel(); `sounds` holds the names fx.js's sfx
// pushes for those it started, in play order (#85).
// `loads` records the fetches three's FileLoader makes: models, textures and sounds by extension, and every failure, so
// a model that silently fails to load (no onError) is still reported by `open`.
// `gl` holds every canvas given a WebGL context, so a page drawing with raw WebGL (no three.js) can boot and be pictured.
// Each `frame` entry also keeps its virtual time (`t`) and whether its render returned (`ok`). Only while a visual check
// is armed (window.__harnessEvidence, which look.ts's withVisualEvidence sets and removes) and only for a WebGLRenderer, a
// draw to the screen also keeps `ev` (evidence(): its viewport, scissor and sizes, and what the camera drew with all that
// places and shapes it), a clear of the screen whether it cleared all of it (`full`), and `skipped` holds the same for the
// latest frame run without drawing. measureVisual (look.ts) reads them to tell whether the frame the game ran last is
// one plain draw of its scene, and whether the scene is still the one drawn; unarmed, none of it is read or kept.
(() => {
  const h = window.__harness = { revision: null, scenes: [], renderers: [], views: new Map(), raw: new Map(), frame: [], skipped: [], depth: 0, audio: 0, sounds: [], loads: [], gl: new Set(), cleared: new WeakSet() };
  // `perf` sizes the assets from Resource Timing, which keeps 250 entries by default: a Vite dev page's modules fill that first (#131)
  performance.setResourceTimingBufferSize?.(100_000);
  const canvas2d = new WeakSet();
  h.canvas2d = () => Array.from(document.querySelectorAll("canvas")).find(c => canvas2d.has(c));
  h.rawCanvas = () => !h.renderers.length && (h.gl.size > 0 || !!h.canvas2d());
  for (const C of [window.HTMLCanvasElement, window.OffscreenCanvas]) {
    const f = C?.prototype?.getContext;
    if (f) C.prototype.getContext = function (type) {
      const c = f.apply(this, arguments);
      if (c && /webgl/i.test(type)) h.gl.add(this);
      if (c && type === "2d" && this instanceof HTMLCanvasElement) canvas2d.add(this);
      return c;
    };
  }
  const ASSET = /\.(glb|gltf|usd[acz]?|bin|hdr|exr|ktx2|png|jpe?g|webp|mp3|ogg|wav)$/i, fetch0 = window.fetch;
  window.fetch = function (input, init) {
    const url = String(input?.url ?? input), path = url.split(/[?#]/)[0], name = path.split("/").pop();
    return fetch0.call(this, input, init).then(res => {
      if (!res.ok || ASSET.test(path)) h.loads.push({ name, status: res.status, bytes: +res.headers.get("content-length") || null });
      return res;
    }, err => { h.loads.push({ name, status: 0, error: String(err?.message ?? err) }); throw err; });
  };
  // A dev server's reload (Vite's client gets a `full-reload` message and calls location.reload() on a 20 ms timer) sits on
  // the paused clock until a later call steps a frame, so a reload sent after one call landed under the next, which ran
  // twice on a fresh page; noted here, the server reloads the page before that call and says why.
  h.devReload = null;
  // The harness freezes a page idle 10 s (browser.ts), and freezing closes its WebSockets; Vite's client reloads the page
  // when its HMR socket closes, so the next call ran on a fresh page (1,874 reruns) and perf's goto was cancelled
  // (net::ERR_ABORTED). A close that follows a freeze is the harness's own doing: Vite never hears of it. HMR is then off
  // for this page (`hmrLost`): the harness reloads on a source change anyway, and reads the dev server's log for the rest.
  let freezes = 0;
  document.addEventListener("freeze", () => { freezes++; }, true);
  const WS = window.WebSocket;
  if (WS) window.WebSocket = class WebSocket extends WS {
    constructor(url, protocols) {
      super(url, protocols);
      if (protocols === "vite-hmr" || Array.isArray(protocols) && protocols.includes("vite-hmr")) {
        const born = freezes;
        // added before the page's own listeners, so it runs first
        this.addEventListener("close", e => { if (freezes > born) { e.stopImmediatePropagation(); h.hmrLost = true; } });
        this.addEventListener("message", e => {
          try {
            const m = JSON.parse(e.data);
            if (m?.type === "full-reload" && !(m.ifFallback && !globalThis.__vite_is_fallback_page__)) h.devReload = { path: typeof m.path === "string" ? m.path : null };
          } catch {}
        });
      }
    }
  };
  for (const [C, m] of [[window.AudioBufferSourceNode, "start"], [window.OscillatorNode, "start"], [window.HTMLMediaElement, "play"]]) {
    const f = C?.prototype?.[m];
    if (f) C.prototype[m] = function () { h.audio++; return f.apply(this, arguments); };
  }
  // A new frame starts at the first top-level call after a microtask boundary (a new task) or once the clock has
  // moved (__clock.step(n) runs n frames in one task, each at its own virtual time).
  let open = false, at;
  const record = (e) => {
    const t = performance.now();
    if (!open || t !== at) { open = true; at = t; h.frame = []; if (h.skipped.length) h.skipped = []; h.frameInfo = { calls: 0, triangles: 0, screenDraws: 0, screenCalls: 0, t }; h.frameNo = (h.frameNo ?? 0) + 1; queueMicrotask(() => { open = false; }); }
    e.t = t;
    h.frame.push(e);
    // `open` / `perf` `network`: real ms after navigation of the first render to the screen (not to a target)
    if (h.firstFrameAt === undefined && e.target === null) h.firstFrameAt = realNow();
    // a scene or quad drawn to the screen, not just a clear: until then the game is still loading (look's FIRST)
    if (e.target === null && !e.clear) h.shown = true;
  };
  // The top-level calls of the latest frame a step ran without drawing (`skip`), as record() would have kept them, kept
  // only for an armed visual check: a later frame replaces them and a drawn frame empties them, while `frame` stays the
  // last frame drawn, for look's redraw.
  let skipAt;
  const skipped = (e) => { const t = performance.now(); if (t !== skipAt || !h.skipped.length) { skipAt = t; h.skipped = []; } e.t = t; e.skipped = true; h.skipped.push(e); };
  // A visual check is on and this renderer is one it can read: nothing below runs for any other call.
  const armed = (r) => window.__harnessEvidence === true && r.isWebGLRenderer === true;
  // Whether a clear now clears the whole buffer, colour and depth: a scissor test or a write mask left off cuts it short.
  const whole = (r) => { try { const gl = r.getContext(); return !gl.isEnabled(gl.SCISSOR_TEST) && gl.getParameter(gl.DEPTH_WRITEMASK) === true && gl.getParameter(gl.COLOR_WRITEMASK).every(Boolean); } catch { return false; } };
  // What the id image can stand for: a plain mesh in a built-in opaque material, with no code of the game's run in its draw.
  const idle = (f) => f === undefined || /^[^{]*\{\s*\}$/.test(String(f)); // three's own hook, which does nothing
  const MATS = ["isMeshBasicMaterial", "isMeshLambertMaterial", "isMeshPhongMaterial", "isMeshStandardMaterial", "isMeshToonMaterial", "isMeshMatcapMaterial", "isMeshNormalMaterial"];
  const paint = (m) => !!m && MATS.some(k => m[k] === true) && idle(m.onBeforeCompile) && idle(m.onBeforeRender) && m.allowOverride !== false && m.visible === true && !m.transparent && m.opacity === 1 && !m.alphaTest && !m.alphaHash && !m.alphaToCoverage
    && m.blending === 1 && m.depthTest === true && m.depthWrite === true && m.depthFunc === 3 && m.colorWrite === true && !m.polygonOffset && !m.wireframe && !m.displacementMap && !m.transmission && !m.clippingPlanes?.length && !m.stencilWrite;
  // A buffer's upload hook (onUpload; an interleaved attribute's is on its `data`) is the game's code too: three runs it in
  // whichever draw sends the buffer, and the count's would be that draw for one new or changed since the game's.
  const sends = (g) => [g.index, ...Object.values(g.attributes ?? {})].every(a => !a || idle((a.data ?? a).onUploadCallback));
  h.plain = (o) => o.isMesh === true && !o.isSkinnedMesh && !o.isInstancedMesh && !o.isBatchedMesh && idle(o.onBeforeRender) && idle(o.onAfterRender) && idle(o.onBeforeShadow) && idle(o.onAfterShadow)
    && !!o.geometry?.isBufferGeometry && !o.geometry.isInstancedBufferGeometry && !Object.keys(o.geometry.morphAttributes ?? {}).length && sends(o.geometry) && [o.material].flat().every(paint);
  // A draw of `scene` by `camera` to the screen as a visual check needs it, taken at the draw and again at the check: the
  // two must be equal for the scene to be the one in the picture. `view`: the viewport and scissor in the renderer's own
  // (CSS) pixels, its size, pixel ratio and scissor test, the canvas's buffer and the context's (three hands them out only
  // into a vector of its own class, so `box` stands in for one). `refs` and `nums`: the camera with its parents and every
  // shown object as three walks them (a hidden object hides its subtree, layers are each object's own), each with its
  // name and what its world matrix is made from, and each mesh drawn with its geometry's and materials' identity, versions,
  // ranges (its groups' too) and side; positions interleaved in a buffer keep their version on that buffer (`data`).
  // `drawn`: those meshes in order. `bad`: the draw has something the id image cannot stand for, and the walk stops
  // there; so has any draw of a renderer with effects set (`fx`: three r186's setEffects draws the screen from them in
  // renders nested in the one recorded, whatever the scene holds; an array setEffects refused counts too).
  // null when anything of it cannot be read (never a throw into the game's frame).
  // shortcut: any see-through, shader-placed, skinned, instanced (the runtime's instancing groups too), LOD, line, point or
  // sprite object the camera draws makes the frame unsupported, wherever it is; count where it cannot reach when real scenes need it.
  // Whether a material's WebGL shader program linked cleanly (true when not WebGL, not yet compiled, or LINK_STATUS is true).
  h.linked = (r, m) => {
    if (!r?.isWebGLRenderer || !m) return true;
    try {
      const gl = r.getContext?.(), p = r.properties?.get?.(m)?.currentProgram?.program;
      return !gl || !p || gl.getProgramParameter(p, gl.LINK_STATUS) !== false;
    } catch { return true; }
  };
  const box = { copy: (v) => [v.x, v.y, v.z, v.w], set: (x, y) => [x, y] }, fx = new WeakSet();
  h.evidence = (r, scene, camera) => { try {
    const gl = r.getContext(), refs = [], nums = [], drawn = [];
    const view = { size: r.getSize(box), ratio: r.getPixelRatio(), viewport: r.getViewport(box), scissor: r.getScissor(box), test: r.getScissorTest(),
      buffer: [r.domElement.width, r.domElement.height], gl: [gl.drawingBufferWidth, gl.drawingBufferHeight] };
    let bad = fx.has(r) || !!scene.overrideMaterial || !!r.clippingPlanes?.length || !idle(scene.onBeforeRender) || !idle(scene.onAfterRender);
    const place = (o) => { refs.push(o, o.name, o.matrixAutoUpdate, o.matrixWorldAutoUpdate); nums.push(...o.position.toArray(), ...o.quaternion.toArray(), ...o.scale.toArray(), ...o.matrix.elements, ...o.matrixWorld.elements); };
    for (let o = camera; o; o = o.parent) place(o); // three places the camera whether or not it or a parent is shown
    nums.push(camera.layers.mask, ...camera.projectionMatrix.elements, ...camera.matrixWorldInverse.elements);
    (function walk(o) {
      if (bad || !o.visible) return;
      place(o);
      if (o.isLOD) bad = true;
      if ((o.isMesh || o.isLine || o.isPoints || o.isSprite) && o.layers.test(camera.layers)) {
        if (!h.plain(o)) { bad = true; return; }
        const g = o.geometry, p = g.attributes?.position, mats = [o.material].flat();
        drawn.push(o); refs.push(g, p, p?.data, g.index, ...mats);
        nums.push((p?.data ?? p)?.version ?? -1, g.index?.version ?? -1, g.drawRange.start, g.drawRange.count, g.groups.length, ...g.groups.flatMap(x => [x.start, x.count, x.materialIndex]), ...mats.map(m => m.side));
      }
      for (const c of o.children) walk(c);
    })(scene);
    return { view, bad, refs, nums, drawn };
  } catch { return null; } };
  // Real time (performance.now is the harness's clock) and a GPU sync: a 1-pixel clear and read of a framebuffer of the
  // harness's own waits for all the work queued before it. A read of the bound framebuffer did not: after a multisampled
  // target's resolve three binds none, and the canvas, unwritten yet, read at once, so the next pass took the scene's GPU
  // time (a 7.7 ms pass read 0.3, the 64×32 pass after it 7.8: #191); a multisampled or float one refused the read.
  const realNow = () => Performance.prototype.now.call(performance);
  const own = new WeakMap(), px = new Uint8Array(4);
  const sync = (r) => {
    const gl = r.getContext?.();
    if (typeof gl?.readPixels !== "function" || gl.isContextLost()) return;
    const two = typeof WebGL2RenderingContext !== "undefined" && gl instanceof WebGL2RenderingContext;
    const binds = two ? [[gl.DRAW_FRAMEBUFFER, gl.DRAW_FRAMEBUFFER_BINDING], [gl.READ_FRAMEBUFFER, gl.READ_FRAMEBUFFER_BINDING]] : [[gl.FRAMEBUFFER, gl.FRAMEBUFFER_BINDING]];
    const was = binds.map(([, b]) => gl.getParameter(b)), scissor = gl.isEnabled(gl.SCISSOR_TEST), discard = two && gl.isEnabled(gl.RASTERIZER_DISCARD);
    const mask = gl.getParameter(gl.COLOR_WRITEMASK), colour = gl.getParameter(gl.COLOR_CLEAR_VALUE);
    let fb = own.get(gl);
    if (!fb || !gl.isFramebuffer(fb)) {
      const rb = gl.createRenderbuffer(), rb0 = gl.getParameter(gl.RENDERBUFFER_BINDING);
      gl.bindRenderbuffer(gl.RENDERBUFFER, rb); gl.renderbufferStorage(gl.RENDERBUFFER, two ? gl.RGBA8 : gl.RGBA4, 1, 1); gl.bindRenderbuffer(gl.RENDERBUFFER, rb0);
      own.set(gl, fb = gl.createFramebuffer()); gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb);
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.disable(gl.SCISSOR_TEST); if (discard) gl.disable(gl.RASTERIZER_DISCARD);
    gl.colorMask(true, true, true, true); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
    gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    // the page's state as it was: three's state cache holds these and does not read them back
    binds.forEach(([t], i) => gl.bindFramebuffer(t, was[i])); if (scissor) gl.enable(gl.SCISSOR_TEST); if (discard) gl.enable(gl.RASTERIZER_DISCARD);
    gl.colorMask(...mask); gl.clearColor(...colour);
  };
  // A WebGPU device has no blocking read: sync() waits on its queue (a promise), and passes are timed by timestamp queries.
  // A WebGPURenderer not initialised yet (a second one for thumbnails) has no device, and nothing to wait for: it threw,
  // which stopped `perf`'s frame stamps and its work.
  h.sync = () => Promise.all(h.renderers.map(r => r.backend?.isWebGPUBackend ? r.backend.device?.queue.onSubmittedWorkDone() : sync(r)));
  // `perf`'s passes on WebGPU: three writes a pair of timestamps per render pass once its backend tracks them (the
  // device asks for every feature the adapter has), keyed by uid in the order the passes ran; a top-level call keeps the
  // uids it added (a shadow map is a pass of its own), and gpuTimes() resolves them into each call's ms after the frames.
  const pool = (r) => r.backend?.isWebGPUBackend ? r.backend.timestampQueryPool?.render ?? null : null;
  const tracked = new Map(); // a game that tracks timestamps itself keeps them on
  // shader programs a renderer holds: WebGLRenderer lists them in info.programs, WebGPURenderer keeps none there, so its
  // render and compute pipelines (one per shader pair) are counted instead (perf read 0 shader programs)
  h.programs = (r) => r?.info.programs?.length ?? r?._pipelines?.caches?.size ?? 0;
  h.track = (on) => {
    for (const r of h.renderers) if (r.backend?.isWebGPUBackend && r.hasFeature?.("timestamp-query")) {
      if (on) { tracked.set(r, r.backend.trackTimestamp); r.backend.trackTimestamp = true; }
      else if (tracked.has(r)) { r.backend.trackTimestamp = tracked.get(r); tracked.delete(r); }
    }
  };
  h.gpuTimes = async () => {
    for (const r of h.renderers) if (pool(r)) await r.resolveTimestampsAsync("render");
    for (const t of h.timing ?? []) if (t.uids) { t.ms = t.uids.reduce((s, [r, u]) => s + (pool(r)?.timestamps.get(u) ?? 0), 0); delete t.uids; }
  };
  // What a pass drew, for `perf`: the scene's name, "main scene", or the first object of a small scene (a
  // full-screen quad) or the object drawn alone (EffectComposer's quad) by its material's name or type. A ShaderPass
  // whose shader has no name is three's "unspecified": named by its uniforms, as five passes of the 2026-10-28 demo read alike.
  const matName = (m) => m.name && m.name !== "unspecified" ? m.name
    : [m.type, ...(m.uniforms ? [Object.keys(m.uniforms).filter(k => k !== "tDiffuse").slice(0, 3).join(", ")].filter(Boolean) : [])].join(" with uniforms ");
  const what = (o) => {
    if (o?.name) return o.name;
    if (o?.isScene && h.main()?.[0] === o) return "main scene";
    const one = o?.isScene ? (o.children.length <= 2 ? o.children[0] : null) : o;
    if (!one) return o?.isScene ? `scene of ${o.children.length} objects` : "object";
    const m = [one.material].flat()[0];
    return `${o?.isScene ? "scene: " : ""}${one.name || one.type}${m ? ` (${matName(m)})` : ""}`;
  };
  // Scenes a render call is drawing now: a call nested in one for the same scene is a view of it the game never shows,
  // so it is no view: three's WebGPU ShadowNode draws the scene again with the light's shadow camera, and on a page drawn
  // through a RenderPipeline (bloom) no call reaches the screen, so the shadow camera was look's and eval's.
  const drawing = new Set();
  const within = (scene, f) => {
    if (!scene?.isScene || drawing.has(scene)) return f();
    drawing.add(scene);
    try { return f(); } finally { drawing.delete(scene); }
  };
  // Track which renderers drew each scene, and wrap each renderer's instance-level dispose() idempotently so
  // disposed renderers (and views, scenes, frame entries and canvases belonging only to them) are pruned while
  // live detached or offscreen canvases stay tracked until actually disposed.
  const sceneRenderers = new WeakMap(), rawRenders = new WeakMap(), disposeWrappers = new WeakSet();
  const prune = (r) => {
    for (let i = h.renderers.length - 1; i >= 0; i--) if (h.renderers[i] === r) h.renderers.splice(i, 1);
    h.raw.delete(r);
    h.cleared.delete(r);
    tracked.delete(r);
    const touched = new Set();
    for (const [scene, view] of h.views) if (view.renderer === r) { h.views.delete(scene); touched.add(scene); }
    for (const e of h.frame) if (e.r === r && e.scene) touched.add(e.scene);
    for (const s of h.scenes) {
      const used = sceneRenderers.get(s);
      if (used?.delete(r)) touched.add(s);
    }
    const live = new Set(h.renderers), pruned = new Set();
    for (let i = h.scenes.length - 1; i >= 0; i--) {
      const s = h.scenes[i];
      if (!touched.has(s) || h.views.has(s)) continue;
      const used = sceneRenderers.get(s);
      let alive = false;
      if (used) for (const other of used) { if (live.has(other)) { alive = true; break; } else used.delete(other); }
      if (!alive) { h.scenes.splice(i, 1); pruned.add(s); }
    }
    h.frame = h.frame.filter(e => e.r !== r && !pruned.has(e.scene));
    h.skipped = h.skipped.filter(e => e.r !== r && !pruned.has(e.scene));
    if (!h.frame.length) open = false;
    if (r.domElement && !h.renderers.some(other => other.domElement === r.domElement)) h.gl.delete(r.domElement);
  };
  const watch = (r) => {
    if (!rawRenders.has(r)) {
      const render = r.render, clear = r.clear;
      let curVp = null, curSc = null, curSct = null;
      rawRenders.set(r, function (scene) { return within(scene, () => render.apply(this, arguments)); });
      r.render = function (scene, camera) { const nested = drawing.has(scene); return within(scene, () => {
        if (scene?.isScene && h.raw.has(r)) {
          let used = sceneRenderers.get(scene);
          if (!used) sceneRenderers.set(scene, used = new Set());
          used.add(r);
        }
      const target = r.getRenderTarget(), screen = target === null;
      // Off screen, a draw into a target smaller than the last view's (and than the canvas) is a side view of the scene,
      // not the game's: a planar reflection's mirrored camera drawn after a post-processed frame was eval's camera
      const last = h.views.get(scene), full = (r.domElement?.width * r.domElement?.height) || Infinity,
        area = screen ? full : Math.min(target.width * target.height || full, full),
        side = !screen && last && last.camera !== camera && area < Math.min(last.area, full);
      if (scene?.isScene && !nested && (screen || !last?.screen) && !side) h.views.set(scene, { renderer: r, camera, screen, area });
      const clearCol = () => { if (typeof r.getClearColor !== "function") return null; let hex = 0; try { r.getClearColor({ copy(c) { hex = c.getHex(); return this; } }); } catch { return null; } return [hex, r.getClearAlpha?.() ?? 1]; };
      const quadState = (o) => {
        if (!o?.isMesh) return {};
        const m = o.material, out = { mat: m };
        if (m && !Array.isArray(m)) {
          if (typeof m.blending === "number") out.qb = m.blending;
          if (m.uniforms && typeof m.uniforms === "object") {
            const qu = [];
            for (const [k, u] of Object.entries(m.uniforms)) {
              if (!u || typeof u !== "object" || !("value" in u)) continue;
              const v = u.value;
              const snap = v && typeof v === "object" && (v.isVector2 || v.isVector3 || v.isVector4 || v.isColor || v.isMatrix3 || v.isMatrix4) && typeof v.clone === "function" ? v.clone() : v;
              qu.push([k, snap]);
            }
            if (qu.length) out.qu = qu;
          }
        }
        return out;
      };
      const screenView = (isScreen) => isScreen ? { ...(curVp ? { vp: curVp } : {}), ...(curSc ? { sc: curSc } : {}), ...(curSct !== null ? { sct: curSct } : {}) } : {};
      const entry = () => ({ r, target, scene, camera, auto: [r.autoClear, r.autoClearColor, r.autoClearDepth, r.autoClearStencil], out: [r.toneMapping, r.outputColorSpace], cc: clearCol(), ...screenView(screen), ...(scene?.isScene ? { override: scene.overrideMaterial } : {}), ...quadState(scene) });
      const kept = h.skip && !h.depth && armed(r) ? entry() : null; // a skipped frame's call, kept only for a visual check
      if (kept) skipped(kept);
      if (h.skip && !h.depth && r.domElement && !r.domElement.isConnected) { // a renderer whose canvas is not in the document
        // (a hidden thumbnail renderer the page reads back with toDataURL or readPixels, or an OffscreenCanvas) still draws
        // in a skipped frame, or its read-back is the previous picture; unrecorded, so look's redraw keeps the last drawn frame
        h.depth++; window.__clock?.drawing(1);
        try { return render.apply(this, arguments); } finally { h.depth--; window.__clock?.drawing(-1); }
      }
      if (h.skip && !h.depth) { // a frame `interact` or `eval` runs without drawing: what render does besides drawing,
        // except info.reset(), so info keeps the last drawn frame's counts (an observe() that reads them read 0 after an until)
        if (scene?.matrixWorldAutoUpdate) scene.updateMatrixWorld();
        if (camera?.parent === null && camera.matrixWorldAutoUpdate) camera.updateMatrixWorld();
        if (r.info?.render.frame !== undefined) r.info.render.frame++;
        if (kept && screen) kept.ev = h.evidence(r, scene, camera); // after the updates, as a draw would have had them
        return;
      }
      // A RenderPipeline's scene pass keeps the game camera and renders inside its output quad's redraw.
      if (h.depth) return render.call(this, scene, camera && h.lookCam?.from === camera ? h.lookCam.to : camera);
      // `out`: a RenderPipeline draws its output quad with tone mapping off and the working colour space, and puts the
      // renderer's back after, so look's redraw of that quad encoded it to sRGB a second time
      const e = entry();
      record(e);
      const t = h.timing ? realNow() : null;
      // three's WebGL info counts one render call at a time (autoReset), so a frame drawn in passes (bloom into render
      // targets, then a full-screen quad) would read as its last pass alone: frameInfo adds up the frame's top-level calls.
      // WebGPU's info is a running total over the animation frame, and its `calls` counts render calls since start.
      const i = r.info?.render, key = r.isWebGPURenderer ? "drawCalls" : "calls", c0 = i?.[key] ?? 0, t0 = i?.triangles ?? 0;
      const q = t !== null ? pool(r) : null, q0 = q?.queryOffsets.size ?? 0;
      // read before the draw too, for its `bad` alone: a hook of the game's can hide its own object as it runs (an
      // occluder's onAfterRender), and no walk after the draw meets that object or its hook
      const pre = screen && armed(r) ? h.evidence(r, scene, camera) : undefined;
      h.depth++; window.__clock?.drawing(1); // what three makes while drawing takes no number from the game's Math.random
      try { // `ok` stays unset when the render threw; `ev` is the scene as this draw left it
        const out = render.apply(this, arguments); e.ok = true;
        if (pre !== undefined && (e.ev = h.evidence(r, scene, camera)) && pre?.bad !== false) e.ev.bad = true;
        return out;
      } finally {
        h.depth--; window.__clock?.drawing(-1);
        const reset = r.isWebGLRenderer && r.info?.autoReset !== false; // info holds this call alone; otherwise a running total
        const calls = i ? (reset ? i[key] : i[key] - c0) : 0, triangles = i ? (reset ? i.triangles : i.triangles - t0) : 0;
        e.calls = calls;
        if (i && h.frameInfo) { h.frameInfo.calls += calls; h.frameInfo.triangles += triangles; }
        if (screen && e.ok) {
          h.cleared.delete(r);
          if (h.frameInfo) { h.frameInfo.screenDraws++; h.frameInfo.screenCalls += calls; }
          h.lastScreen = { t: e.t, frameNo: h.frameNo, calls, r };
        }
        if (t !== null) { // `perf`'s passes: each top-level call timed to the end of its GPU work, or by its GPU timestamps
          sync(r);
          const p = pool(r), uids = p ? [...p.queryOffsets.keys()].slice(q ? q0 : 0).map(u => [r, u]) : null;
          h.timing.push({ frame: h.frameNo, pass: `${what(scene)} → ${target ? `${target.width}×${target.height}` : "screen"}`, ms: realNow() - t,
            calls, triangles, ...(uids ? { uids } : {}) });
        }
      }
    }); };
      r.clear = function (color = true, depth = true, stencil = true) {
        const keep = armed(r), target = r.getRenderTarget();
        if (!h.depth && !h.skip && target === null && color) h.cleared.add(r);
        if (!h.depth && (!h.skip || keep)) { // a skipped frame records nothing in `frame`, and in `skipped` only for a visual check
          let cc = null;
          if (typeof r.getClearColor === "function") { let hex = 0; try { r.getClearColor({ copy(c) { hex = c.getHex(); return this; } }); cc = [hex, r.getClearAlpha?.() ?? 1]; } catch {} }
          const e = { r, target, clear: [color, depth, stencil], cc, ...(target === null ? { ...(curVp ? { vp: curVp } : {}), ...(curSc ? { sc: curSc } : {}), ...(curSct !== null ? { sct: curSct } : {}) } : {}) };
          if (keep && !e.target) e.full = whole(r);
          (h.skip ? skipped : record)(e);
        }
        return clear.apply(this, arguments);
      };
      if (typeof r.setViewport === "function") {
        const orig = r.setViewport;
        r.setViewport = function (x, y, w, ht) { if (!h.depth) curVp = typeof x === "object" && x ? [x.x, x.y, x.z, x.w] : [x, y, w, ht]; return orig.apply(this, arguments); };
      }
      if (typeof r.setScissor === "function") {
        const orig = r.setScissor;
        r.setScissor = function (x, y, w, ht) { if (!h.depth) curSc = typeof x === "object" && x ? [x.x, x.y, x.z, x.w] : [x, y, w, ht]; return orig.apply(this, arguments); };
      }
      if (typeof r.setScissorTest === "function") {
        const orig = r.setScissorTest;
        r.setScissorTest = function (on) { if (!h.depth) curSct = !!on; return orig.apply(this, arguments); };
      }
      for (const fn of ["setSize", "setPixelRatio"]) if (typeof r[fn] === "function") {
        const orig = r[fn];
        r[fn] = function () { const out = orig.apply(this, arguments); if (!h.depth) { h.cleared.add(r); if (fn === "setSize") { curVp = null; curSc = null; } } return out; };
      }
      if (typeof r.setEffects === "function") { // kept whether or not a check is armed: effects are set once, long before one
        const set = r.setEffects;
        r.setEffects = function (effects) { if (effects?.length) fx.add(r); else fx.delete(r); return set.apply(this, arguments); };
      }
    }
    h.raw.set(r, rawRenders.get(r));
    if (typeof r.dispose === "function" && !disposeWrappers.has(r.dispose)) {
      const dispose = r.dispose;
      const wrapped = function () {
        try { return dispose.apply(this, arguments); }
        finally { prune(r); }
      };
      disposeWrappers.add(wrapped);
      r.dispose = wrapped;
    }
  };
  // The game's main scene and the view that last drew it: a scene drawn to the screen beats one drawn only into a render
  // target (a RoomEnvironment baked by PMREMGenerator), then the scene with the most objects in its whole tree (a game
  // that groups everything under one root has few top-level children; an environment scene has many).
  const size = (s) => { let n = 0; s.traverse(() => { n++; }); return n; };
  const biggest = (list, scene) => { if (list.length < 2) return list[0]; let top, n = -1; for (const x of list) { const m = size(scene(x)); if (m > n) { n = m; top = x; } } return top; }; // one traversal each; the first of equals wins, as in a stable sort
  h.main = () => {
    const views = [...h.views], drawn = views.filter(([, v]) => v.screen);
    return biggest(drawn.length ? drawn : views, v => v[0]) ?? null;
  };
  // a view that never drew to the screen (stage()'s environment bake, before the game's first frame) is not the game's
  // scene: `eval`'s scene and find read it after every open and reload (#50)
  h.mainScene = () => { const m = h.main(); return m?.[1].screen ? m[0] : biggest(h.scenes, s => s) ?? m?.[0]; };
  // Page elements over the game's canvas, which looks of the 3D scene never showed: a loading veil or title card dimming
  // the first frame lost 4 of 5 AA-3D votes, and an opacity-0 #loading div took an atlantis agent's clicks for 50 calls.
  // An 8 × 8 grid of points over the canvas: at each, the elements painted above it (pointer-events forced on for that
  // read, so a veil that lets clicks through still counts) that show something, and the element a click there reaches.
  h.canvas = () => h.main()?.[1].renderer.domElement ?? h.renderers[0]?.domElement ?? h.canvas2d() ?? document.querySelector("canvas");
  const tag = (e) => `${e.tagName.toLowerCase()}${e.id ? "#" + e.id : e.classList[0] ? "." + e.classList[0] : ""}`;
  const label = (e) => {
    const text = (e.innerText || "").trim().replace(/\s+/g, " ").slice(0, 40);
    return `${tag(e)}${text ? ` "${text}"` : ""}`;
  };
  const opacity = (e) => { let o = 1; for (let x = e; x instanceof Element; x = x.parentElement) o *= +getComputedStyle(x).opacity; return o; };
  // only rgba() has an alpha: rgb(0, 0, 0)'s last number is its blue, and a black loading veil read as transparent
  const alpha = (c) => c.startsWith("rgba(") ? +(c.match(/,\s*([\d.]+)\)$/)?.[1] ?? 1) : c.startsWith("rgb(") ? 1 : 0;
  const shows = (e) => {
    const s = getComputedStyle(e);
    return s.visibility !== "hidden" && (alpha(s.backgroundColor) > 0.05 || s.backgroundImage !== "none" || s.backdropFilter !== "none"
      || (s.webkitBackdropFilter ?? "none") !== "none" || ["IMG", "VIDEO", "CANVAS", "svg"].includes(e.tagName));
  };
  // A phone can scale a desktop layout into its viewport. Pictures use visible pixels, events use layout CSS pixels.
  h.pictureRect = (rect) => {
    const v = window.visualViewport;
    if (!v || (v.scale === 1 && !v.offsetLeft && !v.offsetTop)) return rect;
    return new DOMRect((rect.left - v.offsetLeft) * v.scale, (rect.top - v.offsetTop) * v.scale, rect.width * v.scale, rect.height * v.scale);
  };
  h.layoutPoint = (x, y) => {
    const v = window.visualViewport;
    return v ? [x / v.scale + v.offsetLeft, y / v.scale + v.offsetTop] : [x, y];
  };
  h.hit = (x, y) => { // the element a pointer event at x, y reaches when it is not the canvas
    const c = h.canvas(), e = document.elementFromPoint(x, y);
    if (!c || !e || e === c || c.contains(e)) return null;
    // "" for a visible control the click was aimed at (a swatch button read as a failure four times); an
    // invisible one is the trap this catches (an opacity-0 #loading div)
    const o = opacity(e);
    return o >= 0.1 && e.closest("button, a[href], input, select, textarea, label, [role=button]") ? "" : `${label(e)} (opacity ${+o.toFixed(2)})`;
  };
  // What a pointer at x, y (page pixels) is over in the scene: the nearest shown object the main view's camera sees there,
  // by its own name or its nearest named parent's, picked by the runtime layer's Raycaster, else one from `url` (look's three).
  // With `within`, whether that object is one named `within` or inside one (hover on a group's name).
  h.pick = async (x, y, url, within) => {
    const [scene, v] = h.main() ?? [];
    if (!v?.screen) return null; // before the game's first frame the only view is stage's bake: "an unnamed Mesh"
    const T = scene && (window.__threeRuntime?.THREE ?? await import(url).catch(() => null));
    if (!T) return null;
    const b = v.renderer.domElement.getBoundingClientRect(), ray = new T.Raycaster();
    ray.setFromCamera({ x: (x - b.left) / b.width * 2 - 1, y: 1 - (y - b.top) / b.height * 2 }, v.camera);
    const shown = (o) => { for (; o; o = o.parent) if (!o.visible) return false; return true; };
    const hit = ray.intersectObject(scene).find(i => shown(i.object));
    if (within !== undefined) { for (let a = hit?.object; a; a = a.parent) if (a.name === within) return true; return false; }
    if (!hit) return "nothing in the scene";
    let o = hit.object, d = +hit.distance.toFixed(1);
    while (!o.name && o.parent && o.parent !== scene) o = o.parent;
    return o.name ? `${o.name} (${o.type}, ${d} units)` : `an unnamed ${hit.object.type} (${d} units)`;
  };
  // An N × M grid of points over the part of rect `b` inside the window, and a read with pointer-events forced on.
  const grid = (b, N = 8, M = N) => {
    const x0 = Math.max(0, b.left), y0 = Math.max(0, b.top), x1 = Math.min(innerWidth, b.right), y1 = Math.min(innerHeight, b.bottom), pts = [];
    if (x1 > x0 && y1 > y0) for (let i = 0; i < N; i++) for (let j = 0; j < M; j++) pts.push([x0 + (i + 0.5) * (x1 - x0) / N, y0 + (j + 0.5) * (y1 - y0) / M]);
    return pts;
  };
  const forced = (f) => {
    const force = document.createElement("style");
    force.textContent = "* { pointer-events: auto !important }";
    document.head.append(force);
    try { return f(); } finally { force.remove(); }
  };
  h.covers = (n = 3) => {
    const c = h.canvas();
    if (!c?.isConnected) return [];
    const pts = grid(c.getBoundingClientRect());
    if (!pts.length) return [];
    const found = new Map(), at = (e) => found.get(e) ?? found.set(e, { over: 0, clicks: 0 }).get(e);
    for (const [x, y] of pts) { const e = document.elementFromPoint(x, y); if (e && e !== c && !c.contains(e)) at(e).clicks++; }
    forced(() => {
      for (const [x, y] of pts) {
        const stack = document.elementsFromPoint(x, y), k = stack.indexOf(c);
        for (const e of k < 0 ? [] : stack.slice(0, k)) if (shows(e) && opacity(e) > 0.05) at(e).over++;
      }
    });
    return [...found].map(([e, n]) => ({ e, over: n.over / pts.length, clicks: n.clicks / pts.length }))
      .filter(f => f.over >= 0.25 || f.clicks >= 0.25).sort((a, b) => b.over - a.over || b.clicks - a.clicks).slice(0, n)
      .map(({ e, over, clicks }) => {
        const s = getComputedStyle(e);
        return { key: tag(e), what: label(e), over: +over.toFixed(2), clicks: +clicks.toFixed(2), opacity: +opacity(e).toFixed(2),
          background: alpha(s.backgroundColor) > 0.05 ? s.backgroundColor : s.backgroundImage !== "none" ? "an image" : s.backdropFilter !== "none" ? `backdrop-filter ${s.backdropFilter}` : null };
      });
  };
  // The boxes (layout pixels: left, top, right, bottom) of the page elements painted over the canvas, whatever their size,
  // for look's Surface sample: the ID image names the object behind a footer or a HUD label, while the screenshot's
  // pixels there are the element's (#388). An element counts when it paints (a background, a border, an image, text of
  // its own) and sits above the canvas at the middle of where their boxes meet.
  h.occluders = () => {
    const c = h.canvas();
    if (!c?.isConnected) return [];
    const b = c.getBoundingClientRect(), out = [];
    forced(() => {
      for (const e of document.querySelectorAll("body *")) {
        if (e === c || e.contains(c) || c.contains(e) || ["SCRIPT", "STYLE"].includes(e.tagName) || !e.getClientRects().length) continue;
        const q = e.getBoundingClientRect(), x0 = Math.max(q.left, b.left), y0 = Math.max(q.top, b.top), x1 = Math.min(q.right, b.right), y1 = Math.min(q.bottom, b.bottom);
        if (x1 <= x0 || y1 <= y0) continue;
        const s = getComputedStyle(e);
        if (s.visibility !== "visible" || opacity(e) <= 0.05) continue;
        if (!shows(e) && !["Top", "Right", "Bottom", "Left"].some(k => parseFloat(s[`border${k}Width`]) && alpha(s[`border${k}Color`]) > 0.05) && ![...e.childNodes].some(n => n.nodeType === 3 && n.data.trim())
          && !["::before", "::after"].some(p => !["none", "normal"].includes(getComputedStyle(e, p).content))) continue;
        const stack = document.elementsFromPoint((x0 + x1) / 2, (y0 + y1) / 2), i = stack.indexOf(e), k = stack.indexOf(c);
        if (i >= 0 && (k < 0 || i < k)) out.push([x0, y0, x1, y1]);
      }
    });
    return out;
  };
  // Whether a page element may show over the canvas inside `b` (page pixels: left, top, right, bottom), for measureVisual:
  // every element whose own box meets it and that is painted above the canvas at the middle of where they meet, whether or
  // not it takes clicks. covers() reads 8 × 8 points of the whole canvas, and a small cover falls between them. true
  // whenever it cannot be told: the canvas dimmed or hidden, a pseudo-element of one of its ancestors, a modal's backdrop,
  // a box that reaches past the window, a canvas CSS turns, scales, filters, blends, masks, rounds or cuts with an
  // ancestor's overflow, a canvas under CSS `zoom` (its own or an ancestor's, any value but the default: the boxes read
  // here are not known to be in the page's pixels under one), and paint an element's box does not bound.
  // shortcut: a pseudo-element that is placed, moved or on an empty box makes every count unavailable, wherever it is (and
  // one of a display: contents element is not seen); work its box out from its used left, top, width and height when real pages need it.
  h.over = (b) => {
    const c = h.canvas(), top = document.querySelector(":modal, :fullscreen");
    if (!c?.isConnected || opacity(c) < 1 || getComputedStyle(c).visibility !== "visible" || (top && !top.contains(c))
      || b[0] < -0.01 || b[1] < -0.01 || b[2] > innerWidth + 0.01 || b[3] > innerHeight + 0.01) return true;
    for (let a = c; a instanceof Element; a = a.parentElement) {
      const s = getComputedStyle(a), q = a.getBoundingClientRect();
      if ([s.transform, s.rotate, s.scale, s.filter, s.clipPath, s.maskImage ?? s.webkitMaskImage].some(v => v && v !== "none") || s.mixBlendMode !== "normal"
        || ![undefined, "1", "normal"].includes(s.zoom)) return true; // undefined: a browser with no CSS zoom
      if (a === c ? ["TopLeft", "TopRight", "BottomLeft", "BottomRight"].some(k => parseFloat(s[`border${k}Radius`]))
        // the root's and the body's overflow is the window's, which the box is inside
        : a !== document.body && a !== document.documentElement && (s.overflowX !== "visible" || s.overflowY !== "visible") && (b[0] < q.left || b[1] < q.top || b[2] > q.right || b[3] > q.bottom)) return true;
    }
    const pseudo = (e) => ["::before", "::after"].some(p => !["none", "normal"].includes(getComputedStyle(e, p).content));
    const loose = (e, q) => ["::before", "::after"].some(p => { const s = getComputedStyle(e, p);
      return !["none", "normal"].includes(s.content) && s.display !== "none" && s.visibility === "visible" && +s.opacity > 0 && (s.position !== "static" || s.transform !== "none" || !(q.width && q.height)); });
    // a shadow, an outline or a blur reaches no further past the box than its lengths added up
    const px = (v) => (String(v).match(/-?[\d.]+px/g) ?? []).reduce((n, x) => n + Math.abs(parseFloat(x)), 0);
    // anything it could draw: a missed kind of paint would let a covered object count as seen
    const paints = (e, s) => shows(e) || !/^rgba\(.*, 0\)$/.test(s.backgroundColor) || pseudo(e) || !!e.shadowRoot || e.tagName.includes("-") || ["IFRAME", "OBJECT", "EMBED"].includes(e.tagName)
      || ["Top", "Right", "Bottom", "Left"].some(k => parseFloat(s[`border${k}Width`])) || s.boxShadow !== "none" || s.outlineStyle !== "none" || [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim());
    return forced(() => {
      // an element the canvas is inside paints behind it, unless the canvas sits under it (a negative z-index)
      const mid = document.elementsFromPoint((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), at = mid.indexOf(c);
      if (at < 0 || mid.slice(0, at).some(e => e.contains(c))) return true;
      for (let a = c.parentElement; a; a = a.parentElement) if (pseudo(a)) return true;
      for (const e of document.querySelectorAll("body *")) {
        if (e === c || e.contains(c) || c.contains(e) || ["SCRIPT", "STYLE"].includes(e.tagName) || !e.getClientRects().length) continue;
        const q = e.getBoundingClientRect(), s = getComputedStyle(e);
        if ((loose(e, q) || s.filter.includes("url(")) && opacity(e)) return true; // it may paint anywhere
        const pad = s.boxShadow === "none" && s.textShadow === "none" && s.filter === "none" && s.outlineStyle === "none" ? 0
          : px(s.boxShadow) + px(s.textShadow) + 3 * px(s.filter) + px(s.outlineWidth) + px(s.outlineOffset);
        const x0 = Math.max(q.left - pad, b[0]), y0 = Math.max(q.top - pad, b[1]), x1 = Math.min(q.right + pad, b[2]), y1 = Math.min(q.bottom + pad, b[3]);
        if (x1 <= x0 || y1 <= y0) continue;
        if (s.visibility !== "visible" || !opacity(e) || !paints(e, s)) continue;
        const stack = document.elementsFromPoint((x0 + x1) / 2, (y0 + y1) / 2), i = stack.indexOf(e), k = stack.indexOf(c);
        if (i < 0 || k < 0 || i < k) return true;
      }
      return false;
    });
  };
  // `look`'s seam, the page-canvas boundary both ways (`free(x, y)`: the look's ID image has no object at page point x, y).
  // Behind: only when the page shows through the canvas: a context with alpha, a clear alpha under 1, no scene background
  // (nor a WebGPU backgroundNode) and no CSS background on the canvas. Then, of an 8 × 8 grid over the canvas, the share where the scene draws nothing,
  // the background most of those points show (the first element behind the canvas with one, else the root's), and for
  // each text behind the canvas, the share of a 6 × 3 grid over its glyphs' box where it is behind the canvas and the scene
  // draws nothing there. Labels: every CSS2DObject's element (CSS2DRenderer), drei Html's (an absolute div positioned
  // by an inline translate3d, beside the canvas of a scene React Three Fiber made), and the page's own UI over the canvas
  // (below); off-screen is hidden by its renderer (behind the camera) or outside the canvas, cut off is partly past the
  // screen edge, and a label overlaps when its box meets another's. Boxes are page pixels, the picture's.
  h.seam = (free = () => true) => {
    const c = h.canvas(), [scene, v] = h.main() ?? [];
    if (!c?.isConnected || !v) return { behind: null, labels: null };
    const b = c.getBoundingClientRect(), r = v.renderer, ctx = r.getContext?.();
    const hex = (col) => col.startsWith("rgb") ? "#" + col.match(/[\d.]+/g).slice(0, 3).map(n => (+n).toString(16).padStart(2, "0")).join("") : col;
    const box = (q) => [Math.round(q.left), Math.round(q.top), Math.round(q.right) - 1, Math.round(q.bottom) - 1];
    let behind = null;
    if (ctx?.getContextAttributes?.()?.alpha && r.getClearAlpha() < 1 && !scene.background && !scene.backgroundNode && alpha(getComputedStyle(c).backgroundColor) <= 0.05) behind = forced(() => {
      const pts = grid(b), bgs = new Map(), page = (e) => { const s = getComputedStyle(e); return alpha(s.backgroundColor) > 0.05 ? hex(s.backgroundColor) : s.backgroundImage !== "none" ? "an image" : null; };
      const root = [document.documentElement, document.body].find(e => e && page(e)), dflt = root ? `${page(root)} (${tag(root)})` : "#ffffff (the browser's default)";
      let open = 0;
      for (const [x, y] of pts) {
        if (!free(x, y)) continue;
        open++;
        const stack = document.elementsFromPoint(x, y), e = stack.slice(stack.indexOf(c) + 1).find(page), k = e ? `${page(e)} (${tag(e)})` : dflt;
        bgs.set(k, (bgs.get(k) ?? 0) + 1);
      }
      const texts = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), range = document.createRange();
      for (let t, n = 0; (t = walk.nextNode()) && n < 500; n++) {
        const e = t.parentElement;
        if (!t.data.trim() || !e || c.contains(e) || ["SCRIPT", "STYLE"].includes(e.tagName) || opacity(e) <= 0.05 || getComputedStyle(e).visibility === "hidden") continue;
        range.selectNodeContents(t);
        let under = 0, shown = 0;
        for (const [x, y] of grid(range.getBoundingClientRect(), 6, 3)) {
          const stack = document.elementsFromPoint(x, y), i = stack.indexOf(c);
          if (i < 0 || stack.indexOf(e) <= i) continue;
          under++;
          if (free(x, y)) shown++;
        }
        if (under) texts.push({ what: label(e), shows: +(shown / under).toFixed(2) });
      }
      return { clear: +r.getClearAlpha().toFixed(2), open: +(open / pts.length).toFixed(2), background: [...bgs].sort((a, b) => b[1] - a[1])[0]?.[0] ?? dflt, texts: texts.slice(0, 3), more: Math.max(0, texts.length - 3) };
    });
    if (behind && !behind.open) behind = null; // the scene covers every point: a clear-0 canvas under a sky dome shows nothing
    const els = new Map(), shown = (o) => { for (; o; o = o.parent) if (!o.visible) return false; return true; };
    for (const s of h.scenes) s.traverse(o => { if (o.isCSS2DObject && o.element && shown(o)) els.set(o.element, "CSS2DRenderer"); });
    if (scene.__r3f) for (const e of (c.parentElement?.parentElement ?? c.parentElement)?.querySelectorAll("div") ?? [])
      if (!els.has(e) && e.style.position === "absolute" && e.style.transform.startsWith("translate3d(") && !e.contains(c)) els.set(e, "drei Html");
    // the page's own HUD, menus and controls over the canvas: the outermost fixed or absolute elements with text or a control
    // in them that meet the canvas and show, under a quarter of it (a bigger one is a veil, `covers`); a label's renderer
    // layer holds labels, not UI
    const area = Math.max(1, b.width * b.height), ctl = "button, a[href], input, select, textarea, [role=button]";
    for (const e of document.body.querySelectorAll("*")) {
      if (els.has(e) || e === c || e.contains(c) || c.contains(e) || ["SCRIPT", "STYLE"].includes(e.tagName)) continue;
      const s = getComputedStyle(e);
      if (!["fixed", "absolute"].includes(s.position) || s.display === "none" || s.visibility === "hidden" || opacity(e) <= 0.1) continue;
      const q = e.getBoundingClientRect();
      if (q.right <= b.left || q.left >= b.right || q.bottom <= b.top || q.top >= b.bottom || q.width * q.height >= area / 4) continue;
      if (!(e.innerText || "").trim() && !e.matches(ctl) && !e.querySelector(ctl) && !e.onclick) continue;
      let inside = false;
      for (let a = e.parentElement; a && !inside; a = a.parentElement) inside = els.get(a) === "page";
      if (inside || [...els.keys()].some(l => e.contains(l))) continue;
      els.set(e, "page");
    }
    if (!els.size) return { behind, labels: null };
    const all = [...els].map(([e, via]) => {
      const q = e.getBoundingClientRect(), off = getComputedStyle(e).display === "none" || q.right <= b.left || q.left >= b.right || q.bottom <= b.top || q.top >= b.bottom;
      const cut = !off && (q.left < 0 || q.top < 0 || q.right > innerWidth || q.bottom > innerHeight); // part of it past the screen edge
      return { e, q, via, off, cut, overlaps: false };
    });
    const on = all.filter(l => !l.off);
    for (let i = 0; i < on.length && i < 300; i++) for (let j = i + 1; j < on.length && j < 300; j++) {
      const p = on[i].q, q = on[j].q;
      if (p.left < q.right && q.left < p.right && p.top < q.bottom && q.top < p.bottom) on[i].overlaps = on[j].overlaps = true;
    }
    const kinds = [...new Set(all.map(l => `${l.e.classList[0] ? "." + l.e.classList[0] : l.e.tagName.toLowerCase()} via ${l.via}`))];
    return { behind, labels: { count: all.length, kinds: kinds.slice(0, 3), overlap: on.filter(l => l.overlaps).length, off: all.length - on.length, cut: on.filter(l => l.cut).length,
      list: all.slice(0, 12).map(l => ({ what: label(l.e), box: l.off ? null : box(h.pictureRect(l.q)), overlaps: l.overlaps, cut: l.cut })) } };
  };
  // Fault-only page-level DOM/CSS QA checks independent of three.js scenes: horizontal overflow, broken <img>/<video>
  // (ignoring source-less <img> controls), and errored document.fonts entries. Returns null when clean.
  h.pageQA = () => {
    const vw = document.documentElement?.clientWidth ?? 0, sw = document.documentElement?.scrollWidth ?? 0;
    let overflow = null;
    if (vw > 0 && sw > vw + 1) {
      const elements = [];
      for (const e of document.body?.querySelectorAll("*") ?? []) {
        if (elements.length >= 5) break;
        const s = getComputedStyle(e);
        if (s.position === "fixed" || s.display === "none" || s.visibility === "hidden") continue;
        const r = e.getBoundingClientRect();
        if (r.width > 0 && r.right > vw + 1) elements.push(tag(e));
      }
      overflow = { scrollWidth: Math.round(sw), clientWidth: Math.round(vw), elements };
    }
    const brokenMedia = [];
    for (const img of document.images ?? []) {
      if (brokenMedia.length >= 5) break;
      const src = img.currentSrc || img.getAttribute("src") || "";
      if (src && img.complete && img.naturalWidth === 0) brokenMedia.push(`img "${src.slice(0, 80)}"`);
    }
    for (const vid of document.querySelectorAll("video")) {
      if (brokenMedia.length >= 5) break;
      if (vid.error) {
        const src = vid.currentSrc || vid.getAttribute("src") || vid.querySelector("source")?.getAttribute("src") || "inline";
        brokenMedia.push(`video "${src.slice(0, 80)}" (error ${vid.error.code})`);
      }
    }
    const failedFonts = [];
    if (document.fonts) {
      const seen = new Set();
      for (const f of document.fonts) {
        if (f.status !== "error") continue;
        const fam = String(f.family || "").replace(/^["']|["']$/g, "");
        if (fam && !seen.has(fam)) { seen.add(fam); failedFonts.push(fam); }
        if (failedFonts.length >= 5) break;
      }
    }
    if (!overflow && !brokenMedia.length && !failedFonts.length) return null;
    return { ...(overflow ? { overflow } : {}), ...(brokenMedia.length ? { brokenMedia } : {}), ...(failedFonts.length ? { failedFonts } : {}) };
  };
  const hook = new EventTarget();
  hook.addEventListener("register", (e) => { h.revision = e.detail.revision; });
  hook.addEventListener("observe", (e) => {
    const o = e.detail;
    if (o?.isScene) { if (!h.scenes.includes(o)) h.scenes.push(o); }
    else if (o?.isWebGLRenderer || o?.isWebGPURenderer) {
      if (!h.renderers.includes(o)) h.renderers.push(o);
      watch(o);
    }
  });
  window.__THREE_DEVTOOLS__ = hook;
})();
