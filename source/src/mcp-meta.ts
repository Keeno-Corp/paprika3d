// Lightweight MCP protocol metadata, tool schemas, and skills resources/prompts.
// Kept free of Chrome/Puppeteer/three/GLB/perf imports so `paprika3d serve` answers
// `initialize`, `tools/list`, `prompts/*`, and `resources/*` without parsing tool runtimes.
import { existsSync, readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { matchSkills } from "../hooks/route-skills-lib.ts";
import { MODELS } from "./library.ts";
import { enterpriseHiddenTools } from "./enterprise.ts";
import { PUBLISHED, REPORT_TOOL } from "./telemetry.ts";
import { readTarGz } from "./skills-pack.ts";

/** The longest GIF recording, in real seconds (re-exported by src/record.ts). */
export const RECORD_MAX_S = 15;
/** The longest MP4 recording, in game seconds (re-exported by src/record.ts). */
export const VIDEO_MAX_S = 60;
/** Native engine bridges (re-exported by src/native.ts). */
export const NATIVE = ["godot", "unity", "unreal"] as const;
/** Page browsers (re-exported by src/engines.ts). */
export const BROWSERS = { chrome: "chromium", firefox: "firefox" } as const;

export const LEAN = process.env.PAPRIKA3D_LOOP === "lean";
// the game contract runs only in the bench's contract arm until a benchmark shows it helps
export const CONTRACT = process.env.PAPRIKA3D_LOOP === "contract";
export const CWD = { type: "string", description: "The game project's folder." };
// `interact` `record: "video"` (footage for a person) is in the dev build and the repo, never in stable
export const VIDEO = process.env.PAPRIKA3D_CHANNEL !== "stable";
/** The longest motion review, in game seconds: 48 moments 0.1 s apart. */
export const REVIEW_MAX_S = 4.8;
const RECORD = `true: plays the steps in real time (1/60 s a frame, ${RECORD_MAX_S} s at most) into a GIF in the run folder; the reply has four moments and the real frame intervals.`;
// `open` and `perf` share the first-visit timing on an emulated network
const NETWORK = { type: ["string", "object"], description: "Also time a cold first visit on this network: slow-4g, fast-4g, 3g, broadband (20 Mbps, 40 ms), or { downKbps, upKbps, latencyMs } (upKbps defaults to downKbps). Reports first scene frame, bytes by kind (the local server does not compress), renderer type, and overlay dismissal." };

export const TOOLS = [
  { name: "contract", description: "For a game with exact rules (scoring, collisions, matching, turn order, stated numbers) or when the user asks for a locked spec or tests, call it before writing game code: it turns the user's prompt into a game contract (keypoints the game must pass). It writes a brief for a fresh subagent that has seen no game code and tells you how to start it; that subagent drafts and issues the contract and replies with the keypoints. Never edit game-contract.json by hand.",
    inputSchema: { type: "object", properties: { prompt: { type: "string", description: "The user's prompt, verbatim." }, cwd: CWD }, required: ["prompt", "cwd"] } },
  { name: "open", description: "Opens a three.js, React Three Fiber or WebGL page in headless Chrome (or `browser`) on a paused, seeded clock, closing any prior page under the same `game` name. Lists fetched/failed assets, dev-server errors/warnings, zero-height canvas, and text outside the canvas. Open once: after edits, later tools reload automatically. Give a relative file/folder (`url`), http URL, or dev-server `command` in cwd. Copies geo.js, fx.js, fx.d.ts and navmesh.js into a served folder (never over a newer copy). The default limit is 4–12 open games by system memory (`PAPRIKA3D_MAX_GAMES` overrides it). Subagents pass their own `game` name.",
    inputSchema: { type: "object", properties: { url: { type: "string", description: "A file or folder to serve (relative to cwd), an http URL, or, with `command`, the path and query to open on the server it starts (its origin is the one the command prints)." },
      command: { type: "string", description: "A dev-server command run in cwd, as `npx vite --port 0`; the first localhost URL it prints is the page. Closing or reopening this game stops it; an `open` with a url on its origin restarts it on that url." }, cwd: CWD, window: { type: "boolean", description: "Show the browser's window." },
      engine: { type: "string", enum: [...NATIVE], description: "Open the Godot, Unity or Unreal project in cwd through paprika3d's engine bridge instead of a page; observe, interact, look, eval, perf and test then work on it." },
      browser: { type: "string", enum: Object.keys(BROWSERS), description: "Page browser: chrome (default) or firefox. Device emulation, network settings, perf throttle and main-thread time, and interact recording require Chrome." },
      size: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2, description: "The page's width and height in CSS pixels until the next open, 1280 × 800 by default, as [1920, 1080]." },
      dpr: { type: "number", description: "Device pixel ratio, 1 by default. `look` boxes stay in CSS pixels." },
      reducedMotion: { type: "boolean", description: "The page gets prefers-reduced-motion: reduce; `look` then says how much of the picture changed since the last look." },
      device: { type: "string", enum: ["phone"], description: "phone: a phone's user agent, touch points, coarse pointer and no hover, at 390 × 844, DPR 3 unless `size` and `dpr` say otherwise, for a game that picks its mobile path at load." },
      network: NETWORK }, required: ["cwd"] },
    // the one tool Claude Code (2.1.285+) loads at session start; the rest are names only until tool search loads them
    _meta: { "anthropic/alwaysLoad": true } },
  { name: "observe", description: "Reads the open page's state as JSON (window.__game.observe(), or its named three.js objects), renderer counts, new console errors and what changed since the last observe.",
    inputSchema: { type: "object", properties: {} } },
  { name: "eval", description: "Runs JS in the open page and returns the result as JSON, plus up to 5 console logs and 5 errors. Scope: scene, camera, renderer, find(name), stats(target) (verts, tris, bounds, closed, volume, genus), realNow(), window, and THREE (the page's copy). import() resolves the page's module (including Vite ?t=). Clocks/timers are paused (awaiting them steps frames); time with realNow() after GPU sync (1px gl.readPixels or WebGPU onSubmittedWorkDone()). Changes vanish on reload. Errors name the eval or page line. Code that never yields is stopped after 30 s by default; async code can wait up to 120 s.",
    inputSchema: { type: "object", properties: { code: { type: "string", description: "Async function body; return the value to see." },
      save: { type: "string", description: "Write the returned ArrayBuffer/typed array/Blob/canvas/data URL (or text/JSON for .json/.txt/.md/.csv) to this path under cwd and reply with its size." },
      edit: { type: "object", description: 'Instead of code/save: { op: "inspect", name } checks a mesh’s opacity and texture color spaces. { op: "set", target: "camera"|"light"|"material", name?, property, value }: camera position/fov/zoom, light position/intensity/color, material color/roughness/metalness/emissive/emissiveIntensity/opacity/transparent. Omit camera name. { op: "list" } gives code, { op: "undo" } reverts. Clears on reload.' } } } },
  { name: "interact", description: "Plays `steps` frame by frame and returns state changes (or full state), console logs/errors, Motion (turn/stop/100 Hz stutter) and Sound lines. Mouse/touch steps name the hit object and distance. `expect` checks paths with ✓/✗; `save` stores passing checks for `test`. Malformed steps error; failing `expect` is reported. Use `feel` for reaction timing, `observe` to read state, `eval` for code. Full options: paprika3d://skills/threejs-game/references/tools.md.",
    inputSchema: { type: "object", properties: { steps: { type: "array", items: { type: "object" }, description: "Steps in order: { key, frames? }; { key, down: true|false }; { pad: { axes?, buttons? } | null, frames? } (gamepad, null restores native); { mouse: click|dblclick|down|up|move, x, y, button?: \"left\"|\"right\"|\"middle\" }; { mouse: move, relative: [dx, dy] }; { wheel: deltaY, x?, y? }; { resize: [w, h] }; { scroll: px | { progress: 0..1 } | { to: \"#id\" } }; { touch: start|move|end|tap, x, y }; { wait: frames, draw? }; { action, ...args } (__game.act); { state: {...} } (__game.setState + 1 frame); { until: {...}, max? } (default 600); { clock: { timescale?, paused? } }. Advances `frames` (default 1), drawing the last (`draw: true` draws each; `frames: 0` batches with next)." }, look: { type: "boolean", description: "Also return `look`'s picture after the steps." }, file: { type: "string", description: "A .png path under cwd to copy `look`'s picture to as well, e.g. paprika3d/shots/menu.png. `save` names a saved check, not a picture." },
      record: { anyOf: [{ type: "boolean" }, { type: "string", enum: VIDEO ? ["review", "video"] : ["review"] }], description: `${RECORD} "review": 10 labelled moments a game second in the reply, ${REVIEW_MAX_S} s at most, to spot a glitch too short for four.${VIDEO ? ` "video": a 60 fps MP4 for a person, on the paused clock, ${VIDEO_MAX_S} s of game time at most, no sound.` : ""}` },
      ...VIDEO && { fps: { type: "number", enum: [30, 60], description: 'With record: "video": 60 (the default) films every frame, 30 every other one.' },
        size: { type: "number", description: 'With record: "video": the longest side at most, in px (the page\'s full size by default), as 1280 for a promo clip.' } },
      trace: { type: "array", maxItems: 6, items: { type: "string" }, description: "Alias for watch." },
      watch: { type: "array", maxItems: 6, items: { type: "string" }, description: "Reads dotted observe() paths every frame (first 600). A step { control: { when, keys, otherwise? }, frames } picks held keys each frame." },
      sweep: { type: "array", minItems: 2, maxItems: 5, items: { type: "integer", minimum: 10, maximum: 240 }, description: "Page reload and run per FPS with the same steps and expect; up to 240 frames per rate." },
      resources: { type: "boolean", description: "Report three.js geometry/texture counts before and after play (excluding leading state steps) to spot retained leaks." },
      expect: { type: "object", description: "Checked against the state after the steps, keyed by dotted paths into observe() (\"coins.0.x\"): a number, string or boolean (equal), [min, max] (a range; two numbers always are), a list of other values (one of them; [null] is null), [] (an empty list) or null (exists, whatever its value)." },
      save: { type: "string", description: "Save the steps and `expect` as a check of this name (letters, digits, - or _) in game-tests.json when every Expect entry holds; the call plays from a fresh reload, its leading state steps as setup." },
      expectVisual: { type: "object", description: "With `save`, in Chrome: objects that must show on the last frame, { name: { visible: true, minCoverage?: share of the canvas, 0 to 1 } }. Plain opaque meshes drawn straight to the canvas only; anything else is not saved." },
      hover: { type: "array", items: { type: "string" }, description: "After the steps, the mouse moves to each named object's centre (a group's: its largest part on screen); one diff per name after `frames`." },
      frames: { type: "number", description: "Frames to wait at each hovered object (default 1)." } } } },
  { name: "look", description: "Screenshot of the open canvas page. For three.js, also an ID image (one colour per object, -ids.png) and named objects on screen or never seen, with size and place. It steps to the first draw if needed. Sheet, scroll, viewports and opening reload for their pictures. Compare reloads when replaying saved steps or returning to the saved frame. One mode a call: cameras, viewports, scroll, sheet, opening, zoom, at, target, save or compare. It ends with the lines the threejs-game skill's references/lighting.md (paprika3d://skills/threejs-game/references/lighting.md) explains, the `Lighting:` and `Surfaces:` setup faults among them. A post-processed page is pictured as of its last drawn frame, so state set since shows after a step. Use `observe` for the state as numbers, `reference` to read or match a picture the page should look like, and `interact` with `look: true` for the picture after input. Modes in full: the threejs-game skill's references/tools.md (paprika3d://skills/threejs-game/references/tools.md).",
    inputSchema: { type: "object", properties: { camera: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } } }, required: ["position"] }], description: "This look's camera, { position, lookAt }, or a name: a refs/cameras.json picture's file name or a `cameras` label; for the plain look, zoom, at, save and compare." },
      cameras: { type: "array", maxItems: 9, description: "Up to 9 cameras ({ position, lookAt, label } or a name) in one grid, no reload; a label is kept as a `camera` name.", items: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } }, label: { type: "string" } }, required: ["position"] }] } },
      target: { type: "string", description: "An object in the main scene, alone from front, right, top and three-quarter views." },
      opening: { type: "boolean", description: "Picture the first 5 s after load in real time, as a viewer meets them (`open` pauses at frame 0)." },
      zoom: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "[left, top, right, bottom] in the live page's pixels (not a sheet's), as the plain look lists boxes, enlarged up to 4×; from `camera` when given." },
      sample: { type: "array", maxItems: 32, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Points [x, y] in the live page's pixels (with zoom, inside its box): each one's colour, a 5 × 5 mean." },
      at: { type: "array", maxItems: 8, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Up to 8 points [x, y] in the live page's pixels: the objects drawn at each, nearest first, with distance; text only; from `camera` when given." },
      save: { type: "string", description: "Keep this look's picture as the baseline of this name (letters, digits, - or _)." },
      file: { type: "string", description: "A .png path under cwd to copy the picture to as well (for a critic or a person), e.g. paprika3d/shots/menu.png; `save` names a baseline instead." },
      compare: { type: "string", description: "A saved baseline's name: the page at its frame (a reload), the share of pixels that differ and a diff picture." },
      sheet: { type: "array", maxItems: 9, description: "Up to 9 moments in one grid, each a fresh reload set with `state`, then `steps` (as `interact`) and `frames`.", items: { type: "object", properties: { label: { type: "string" }, state: { type: "object" }, steps: { type: "array", items: { type: "object" } }, frames: { type: "number" } } } },
      scroll: { type: "array", maxItems: 9, items: { type: "number", minimum: 0, maximum: 1 }, description: "Scroll stops (shares of the page's scroll range) in one grid, each a fresh reload." },
      viewports: { type: "array", maxItems: 9, items: { anyOf: [{ type: "string", enum: ["phone", "tablet", "laptop", "desktop"] }, { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }] }, description: "Sizes only, each a fresh reload. For touch and the mobile user agent use open with device phone. Sizes: phone (390 × 844, DPR 3), tablet (820 × 1180, 2), laptop (1440 × 900, 2), desktop (1920 × 1080, 1), or [width, height, dpr]." } } } },
  { name: "feel", description: "Measures game feel, how the page reacts to an event: on a fresh reload, sends the steps, then watches the next frames for camera shake or one camera move out and back (a hit's lurch), scale pops, smooth moves versus teleports, colour flashes, particles (a Points pool's or an InstancedMesh's count), spawned objects, HUD text ticks and sounds, each with the watched frame it came on. Leading { state } steps set the scene up (the player next to the coin), and nothing is measured until they and one frame have run; what moved during the other steps is listed as a fact on its own line, and teleports are jumps between two watched frames, so a setup or a walk in the steps is never one. It shows whether each event a feel brief names (hits, clears, explosions, pickups, deaths, wins) reacts on screen, and whether anything teleports. To keep the play as a check, send the same steps to `interact` with `expect` and `save`.",
    inputSchema: { type: "object", properties: { steps: { type: "array", items: { type: "object" }, description: "Steps as for `interact`: a { state } setup, then the inputs that cause the event." }, frames: { type: "number", description: "Frames to watch after the steps (default 45)." } }, required: ["steps"] } },
  { name: "check", description: "Runs the game contract against the open game, each keypoint on a fresh page. When the project has a game contract, it shows which keypoints a change broke or fixed.",
    inputSchema: { type: "object", properties: {} } },
  { name: "perf", description: "Measures the open page's frame time (fps), draw calls, triangles and asset size against a budget (desktop by default): it is for a frame a reply reports over budget, or a user who asks about performance (stutter, low fps). To find what costs the frame, give `variants`: each is measured on a fresh page against the baseline, in this one call, with named objects hidden, a pixel ratio, code run with `renderer` and `scene` (shadows or antialias off, a material swapped), or a `query` the page loads with (\"noshadow&pr=0.5\", for switches the game reads at load); no reopening or reload code needed. Sampling waits until no element covers the canvas (a loading screen), up to 15 s of the page running, and the load line says what it waited for or sampled under. With `optimize: true` it instead tries the @paprika3d/three-runtime switches one at a time: `resolution` (lowers the pixel ratio while frames run over budget), `defaults` (pixel ratio capped at 2, shaders compiled up front, shadow maps redrawn only when a caster moves), `instancing` (still meshes that share a geometry and material drawn as one), `lod` (simpler versions of meshes over 10,000 triangles at a distance) and `dispose` (frees the GPU memory of removed objects). `instancing` and `lod` stay only when frames get faster or draw calls drop by 20%, the others unless they slow frames. A switch is reverted if a saved test that passed without it fails with it, and `defaults`, `instancing` and `dispose` also if they change the picture; a kept `resolution` or `lod` that changes it comes with before and after pictures. What it keeps goes in the project's game-runtime.json, which the runtime reads at every load, so it lasts until that file changes; it ends with the final `test` of game-tests.json when the project has one. On a game without the runtime it changes nothing and says how to import it.",
    inputSchema: { type: "object", properties: { budget: { type: ["string", "object"], description: "desktop, mobile, quest, site (a 3D website: first scene frame within 3 s on fast-4g unless `network` says otherwise, 1 MB of script, 4 MB of assets), or limits to override: { frameMs, assetMB, triangles, drawCalls, textureMax, pixelRatioMax, firstSceneFrameMs, scriptMB }." },
      scenario: { type: "string", description: "Saved timed gameplay check ID with a phase invariant as its first assertion. Give only `budget` with it: it measures the game opened as \"main\", and a call that adds `game` or another option is refused." },
      variants: { type: "array", maxItems: 8, items: { type: "object", properties: { label: { type: "string" }, hide: { type: "array", items: { type: "string" }, description: "Object names to hide: any object's name, nested or not; a group's hides its children." }, pixelRatio: { type: "number" }, code: { type: "string" }, query: { type: "string" } } } },
      costs: { type: "boolean", description: "Also list the main scene's visible content by named group (an object goes by its nearest meaningful named ancestor, skipping generic GLB names like Mesh_0 or RootNode): triangles, those casting shadows, draw calls and texture MB, the 12 groups with the most triangles and the rest in one line. Counted, not timed, with no frustum culling; `variants` with `hide` times a group." },
      throttle: { type: "number", minimum: 1, maximum: 20, description: "Slow the page's JavaScript this many times, as on a weak laptop (4 is a typical one); GPU work is not slowed." },
      network: { ...NETWORK, description: NETWORK.description + " CPU `throttle` is separate." },
      ready: { type: "string", description: 'Chrome only. A synchronous page expression, e.g. "window.gameReady === true". Times the first cold-visit sample returning true after the first scene frame, at most 10 s after it. Defaults to broadband when no network or first-frame budget supplies one; with variants, measures the baseline only.' },
      optimize: { type: "boolean", description: "Try the runtime switches and keep those that help (above). Of the other fields it takes only `budget`." } } } },
  { name: "model_audit", description: "Inspects 3D model files (.glb, .gltf, and USD: .usd, .usda, .usdc, .usdz): megabytes, triangles, materials, each texture's size and format, and whether it uses Draco, meshopt and KTX2, for one file or every one under a folder (`path`, relative to cwd; the whole project when left out), read from the file itself with no decoder, so Draco and meshopt files report too. Then a one-line verdict on what a website or a Shopify listing judges a model on, against `target`: `site` (the site budget: 4 MB of assets, 200,000 triangles, 2048 px textures by area) or `shopify` (a GLB of about 4 MB with textures at most 2048 px on a side). `shrink` rewrites one .glb or .gltf smaller, without its textures or with each capped at a size (WebP), decimated to about a triangle count (welded or not), or without nodes named in `drop`, and replies with before and after (a USD file is not shrunk: convert it to GLB first); a failing file gets a Fix line when something here would help, mostly a shrink call: save a look first (`look` `save`), shrink, point the page at the new file, then `look` `compare`.",
    inputSchema: { type: "object", properties: { cwd: CWD, path: { type: "string", description: "A .glb, .gltf or USD file, or a folder to report every one under, relative to cwd." },
      target: { type: "string", enum: ["site", "shopify"], description: "What to judge the files against (site by default)." },
      shrink: { type: "object", properties: { textures: { anyOf: [{ const: false }, { type: "number" }] }, triangles: { type: "number" }, drop: { type: "array", items: { type: "string" } }, out: { type: "string" } }, description: "Rewrite the file smaller: textures false drops them all (geometry only), a number caps each texture's longer side at that many pixels (WebP); triangles decimates the whole file to about that many (meshoptimizer, sloppy where the mesh's triangles share no vertex; lossy, so compare a look after); drop removes the nodes with those names and their children (a fence, a plinth); out is the new file (<name>-opt.glb by default). Replies with before and after." } }, required: ["cwd"] } },
  { name: "model_run", description: "Runs JavaScript against the modelling scene: a three.js scene this server keeps between calls, apart from any page, for building a model in code as in Blender, then saving it as a .glb the page loads. The code is an async function body with THREE, BufferGeometryUtils (mergeGeometries, mergeVertices), scene, geo (Manifold, started: geo.Manifold, geo.CrossSection, geo.toGeometry(manifold), geo.toManifold(geometry), geo.boolean(op, a, ...b)), scatter, find(name), stats(target) (vertices, triangles, bounds, closed, volume, genus per mesh), load(path) (a .glb, .obj or .fbx from the project, an asset_search pick included, added to the scene and returned), save(path, object = scene) (a GLB under cwd; replies with its size and the line that loads it) and clear() in scope, and returns what it returns, as JSON, with up to 5 lines it logged. What it adds to scene stays for the next call and is saved to paprika3d/model/scene.glb after each run that changed it, so a restart loads it back; variables (a Manifold) do not last between calls. Manifold works in metres with Z up and angles in degrees; three is Y up. Name every object you make: model_look lists them by name. Search `asset_search` first for a character, vehicle, building, plant or prop; build here what no search finds or the design makes by rule, saying why in `searched`.",
    inputSchema: { type: "object", properties: { cwd: CWD, code: { type: "string", description: "An async function body, e.g. `const { Manifold, toGeometry } = geo; const m = Manifold.cube([1, 1, 1], true).subtract(Manifold.sphere(0.65, 48)); const mesh = new THREE.Mesh(toGeometry(m), new THREE.MeshStandardMaterial({ color: 0xb08050 })); mesh.name = \"block\"; scene.add(mesh); return stats(mesh)`." },
      file: { type: "string", description: "In place of `code`: a .js file under cwd holding such a body, run as it is now (e.g. tools/build-tree.js)." },
      searched: { type: "string", description: "Optional: why this is built in code (\"by design: terrain\"), logged for the critic." } }, required: ["cwd"] } },
  { name: "model_look", description: "Shows the modelling scene that `model_run` builds: one picture of it (or of `object`) from the front, right and top (orthographic, so sizes read true against the grid) and a three-quarter view, under a neutral studio light with a ground grid whose step it states, and one line per object: name, type, place, turn and scale, material (colour, roughness, metalness) and, for a mesh, triangles, size, whether it is closed, its volume and genus. With `object`, that object in full; with `cameras`, those views instead of the four.",
    inputSchema: { type: "object", properties: { cwd: CWD, object: { type: "string", description: "The name of an object in the modelling scene: frame the picture to it and list it in full." },
      cameras: { type: "array", maxItems: 9, description: "Up to 9 views in place of the four, each { label, position, lookAt } in the scene's metres (lookAt defaults to the middle of what is framed).", items: { type: "object", properties: { position: { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }, lookAt: { type: "array", items: { type: "number" }, minItems: 3, maxItems: 3 }, label: { type: "string" } }, required: ["position", "label"] } },
      size: { type: "number", minimum: 256, maximum: 1568, description: "The picture's side in pixels (1024 by default, at most 1568)." } }, required: ["cwd"] } },
  { name: "unity_export", description: "Writes the open page's three.js scene, at the frame it is on, as a Unity 6 project: the GLB (three's GLTFExporter: meshes, hierarchy, names, PBR materials and textures, lights, animations, skins, instancing, the camera), glTFast as its importer, an editor script that builds the Unity scene from it on the first open (hidden objects, background, fog, ambient light), GameState.cs from __game.observe(), and PORTING.md: what does not carry over (custom shaders, sprites, compressed and canvas textures, environment maps; named in the reply) and what to port by hand (game loop, input, physics, UI, sound). Gameplay code is not converted. The GLB is loaded back in the page and counted; Unity is not run.",
    inputSchema: { type: "object", properties: { out: { type: "string", description: "The Unity project's folder, relative to the open project's folder (paprika3d/unity/<Name> by default); exporting again replaces the GLB and scripts and keeps the rest." },
      name: { type: "string", description: "The Unity asset folder and scene name (describe().name, or the project folder's, by default)." } } } },
  { name: "invariants", description: "Runs built-in checks any game must pass, no contract needed: the window.__game convention, plain-JSON observe(), setState round-trip, inputs change the state, no console errors, and the same inputs give the same state twice. Call it once the game opens and after any change to the game's state handling.",
    inputSchema: { type: "object", properties: {} } },
  { name: "test", description: "Reruns every check saved with `interact` `save` (game-tests.json) on the open page, each from a fresh reload at frame 0, one line each: `✓ pickup` or `✗ jump: player.y 1.4, expected ≥ 2`, each sent as progress when it finishes; a cancel, or the call's limit near, stops it between checks with the ones that ran. Use it after an edit that could break earlier features.",
    inputSchema: { type: "object", properties: { only: { type: "array", items: { type: "string" }, description: "The names of the saved checks to run alone, e.g. [\"pickup\"]; all of them by default." } } } },
  { name: "reference", description: "Reads a reference picture the page should match (a photo, artwork, mockup or screenshot in the project, e.g. refs/01.jpg) at full resolution, in one call and with no page open: `crop` [left, top, right, bottom] in the picture's pixels, enlarged up to 4× to fit 1280 px, with `grid` lines every N px labelled in the picture's own pixel coordinates (positions read off it go straight into the next call or the scene), and `sample` points, each answered as #rrggbb. With the page open, `compare: true` puts the picture, the page's look (from `camera` when given) and a difference picture side by side and says what share of pixels differ, overall and in a grid of regions (`cells` per side, 4 by default), with each `sample` point's colour on both, or that the canvas aspect is not the picture's. Use it to read a picture the page should match and to check the page against it.",
    inputSchema: { type: "object", properties: { cwd: CWD, file: { type: "string", description: "The picture's path, relative to cwd, or the name of a baseline saved with look { save } (compare the page with its earlier look)." },
      crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "[left, top, right, bottom] in the picture's pixels ([x, y, width, height] is read as such when right < left or bottom < top), trimmed to the picture; the whole picture when left out. With compare: that region of the picture and the same region of the page, enlarged side by side with their differences." },
      grid: { type: "number", description: "Gridline spacing in the picture's pixels (100 on a whole picture, 10 to 50 on a crop); none when left out." },
      sample: { type: "array", maxItems: 32, items: { type: "array", items: { type: "number" }, minItems: 2, maxItems: 2 }, description: "Points [x, y] in the picture's pixels whose colour to return (the mean of 5 × 5 pixels); with compare, the page's colour at the same point too." },
      cells: { type: "number", minimum: 2, maximum: 16, description: "Regions per side for compare's differing-share grid (4 by default)." },
      compare: { type: "boolean", description: "Put the open page's look beside the picture with their differences; needs `open` first, and a canvas with the picture's aspect for the pixel comparison." },
      camera: { anyOf: [{ type: "string" }, { type: "object", properties: { position: { type: "array", items: { type: "number" } }, lookAt: { type: "array", items: { type: "number" } } }, required: ["position"] }], description: "For compare: the page's look from this position (looking at lookAt) or from a camera by name, as `look`'s camera; left out, the picture's entry in refs/cameras.json when there is one, else the page's own camera." } },
      required: ["cwd", "file"] } },
  { name: "asset_search", description: "Searches the hosted paprika3d asset library over the network (assets.keeno.dev) for a ready-made model (" + MODELS + ", CC BY or CC0, as GLB and some as USD), PBR texture or HDRI sky, and puts the one you pick in the project with its loading code. A search answers one numbered line per hit (id, name, size, licence, preview image, and for CC BY models the author and source page when available) and a contact sheet: the hits' thumbnails in one row, numbered as the lines are. `pick` an id from it (or its start, when no other hit shown in this project starts so) to download the file into assets/ (public/assets/ with vite) and get the code that loads it, a model at real size (or `height` units tall) and credited in CREDITS.md. `not` lists ids that missed, which the library learns from, and searches again without them; `more` searches the same query again for the next hits. `image` (a picture in the project, with `crop` to cut one thing out of it) ranks models by how alike they look, for the thing a reference picture shows that words miss. `styleRef` (explicit opt-in: a previously shown model id, or a picture path under cwd uploaded only to rank by visual style and never kept) ranks models by visual style alongside `query`. Search it before building any character, creature, vehicle, building, prop, surface texture or sky in code (paprika-make's picking round). Detailed models (scans, PBR packs) rank above blocky low-poly and voxel kits unless the query or `style` asks for low-poly, flat-shaded or voxel. The library logs model searches, picks and rejections with the agent's name.",
    inputSchema: { type: "object", properties: { cwd: CWD, query: { type: "string", description: "What you need, e.g. \"wooden barrel\", \"mossy cobblestone\", \"sunset sky\"." },
      kind: { type: "string", enum: ["model", "texture", "hdri", "sprite"], description: "model by default. sprite searches 2D sprite sheets in a local asset pack manifest." },
      slot: { type: "string", description: "Local asset pack logical slot ID or prefix/wildcard (e.g. \"hero.primary\", \"board.*\")." },
      style: { type: "string", enum: ["stylized", "realistic", "low-poly", "sci-fi", "scanned", "toon", "voxel"], description: "Models only. low-poly or voxel (or those words in the query) puts the blocky kits first; otherwise they rank last. Left out, the project's LOOK.md Assets line sets it, and maxTris, when it names them." },
      type: { type: "string", enum: ["character-humanoid", "creature-animal", "container", "decoration", "prop", "vehicle", "sci-fi-tech", "food", "weapon", "interior-furniture", "building", "architecture-part", "clothing-accessory", "foliage-plant", "tree", "rock-terrain", "environment-scene", "tool", "electronics", "sign-ui"], description: "Models only." },
      maxTris: { type: "integer" }, animated: { type: "boolean", description: "Models only: true for models with animation clips." }, rigged: { type: "boolean", description: "Models only: true for models with a skeleton, which a character that must sit, hold something or move its limbs needs. A hit's line says rigged or animated; one that says neither is a static mesh whose pose cannot change." },
      not: { type: "array", items: { type: "string" }, description: "Ids from the last search to reject." },
      more: { type: "boolean", description: "With the same query: the next hits, past every one it has shown, none of them rejected." },
      image: { type: "string", description: "Models only: a picture under cwd (refs/01.jpg) or a look baseline's name, to rank models by how alike they look to it (with query, by both); the reply shows the image searched with." },
      styleRef: { type: "string", description: "Models only (explicit opt-in): a model id (ranks by visual style without uploading any file) or a picture path under cwd / look baseline name (e.g. refs/01.jpg; uploaded to rank by style, not kept)." },
      styleWeight: { type: "number", minimum: 0, maximum: 1, description: "With styleRef: share of visual style vs text relevance (0.5 by default)." },
      crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4, description: "With image: [left, top, right, bottom] in the picture's pixels, as `reference` reads them: the one thing to find, cut out of the scene." },
      sheet: { type: "boolean", description: "false leaves out the contact sheet, the picture of the shown hits' thumbnails in one row, numbered as the lines are (on by default)." },
      save: { type: "string", description: "Also save the contact sheet to this .jpg under cwd." },
      pick: { type: "string", description: "An id to download, or the start of one that no other hit shown in this project (in any session) starts with." }, height: { type: "number", description: "With pick: scale a model to this many units tall." },
      textures: { type: "boolean", description: "With pick: false saves a model's geometry only, every texture dropped (for a model you colour or texture yourself)." },
      snippet: { type: "string", enum: ["r3f"], description: 'With a GLB model pick: "r3f" returns a React Three Fiber JSX loader component instead of plain three.js.' },
      format: { type: "string", enum: ["glb", "usd"], description: "Models only. In a search, only models with a file of this format; with pick, the file to download: a model with both is saved as its GLB unless this is usd, and one with only a USD file (.usdz) as that, loaded with three's USDLoader (r183 or later)." },
      model: { type: "string", description: "Optional: your own model name, e.g. \"claude-opus-5-5\", sent with library searches and picks, so the library can learn which agents its picks suit; nothing else about the session." } }, required: ["cwd"] } },
  // paprika-make's picture sheets and the image and 3D key check; paid only with a provider named
  { name: "sheet", description: "Picture sheets and generated assets for paprika-make. `check: true` names configured providers (never key values), project jobs and brief gaps. Without a provider, compose a free sheet in Chrome. With a provider and prompt, make a look board or start a concept/reference art, turnaround, texture or image-to-GLB job, billed to the person's key. Scenario, fal, Gemini (Nano Banana 3) and OpenAI (GPT Image 2) can generate pictures without references. Gemini and OpenAI need API keys, not subscription sign-ins. Use only approved references, never refs/study/. Details: paprika3d://skills/paprika-make/sheets.md.",
    inputSchema: { type: "object", properties: { cwd: CWD, check: { type: "boolean", description: "Name the keys found, the recommendations, the jobs and, for a project with a brief, what the brief and its sheets lack (read from the project's files); nothing is made or sent." },
      remember: { type: "string", enum: ["yes", "ask"], description: "\"yes\" keeps the person's yes to picture sheets across projects; \"ask\" forgets it." },
      pictures: { type: "array", maxItems: 12, items: { type: "object", properties: { file: { type: "string" }, crop: { type: "array", items: { type: "number" }, minItems: 4, maxItems: 4 }, label: { type: "string" } }, required: ["file"] }, description: "Local pictures under cwd, each with an optional crop [left, top, right, bottom] and label (e.g. style or subject); 3D uses the first picture only." },
      palette: { type: "array", maxItems: 12, items: { anyOf: [{ type: "string" }, { type: "object", properties: { hex: { type: "string" }, label: { type: "string" } }, required: ["hex"] }] }, description: "#rrggbb swatches, each with an optional name." },
      notes: { type: "string", description: "One line under the free sheet." }, title: { type: "string" },
      out: { type: "string", description: "The free sheet's .png or .jpg under cwd." },
      provider: { type: "string", description: "A provider `check` found, or \"auto\"." },
      kind: { type: "string", enum: ["look", "board", "turnaround", "concept", "texture", "model"], description: "look is free; board and turnaround save under refs/sheets, concept under refs/generated, texture and model under assets/generated." },
      prompt: { type: "string", description: "With a provider: what to make." },
      name: { type: "string", description: "With a provider: the file's name." },
      rig: { type: "boolean", description: "With kind model and a provider that rigs (meshy): once the model lands, bind a skeleton to it and add walk and run clips (<name>-rigged.glb, <name>-walk.glb, <name>-run.glb), for a humanoid character." },
      height: { type: "number", description: "With rig: the character's height in metres, 1.7 by default." },
      seed: { type: "integer", minimum: 0, maximum: 4294967295, description: "Optional repeatable seed for fal; not all models honor it." },
      model: { type: "string", description: "With a provider: a model compatible with the default endpoint's input and output." } }, required: ["cwd"] } },
  // in both builds (2026-10-25)
  { name: "publish", description: "Publishes at https://<slug>.paprika3d.app (public; preview, invite-only), only when asked; never for another host. Never read or print ~/.config/paprika3d/credentials.json.",
    inputSchema: { type: "object", properties: { cwd: CWD, slug: { type: "string", description: "Subdomain (default: project)." }, model: { type: "string", description: "Your model." }, rotate: { type: "boolean", description: "Rotate key only." },
      playtest: { type: "boolean", description: "Also a 7-day link with Feedback button." }, feedback: { type: "boolean", description: "Read feedback only." }, email: { type: "string", description: "Request invite." } }, required: ["cwd"] } },
];

// every page tool takes the name of the game it works on (named games, at Slot in server.ts)
const GAME = { type: "string", description: "The name the game was opened under with the `open` tool, to act on (\"main\" by default; a subagent uses its own)." };
for (const t of TOOLS) if (!["contract", "asset_search", "model_audit", "model_run", "model_look", "sheet", "publish"].includes(t.name)) (t.inputSchema.properties as Record<string, unknown>).game = GAME;

const READ_ONLY = ["observe", "model_look"];
const CLOSED_WORLD = ["contract", "model_audit"];
for (const t of TOOLS) (t as { annotations?: object }).annotations = { readOnlyHint: READ_ONLY.includes(t.name), openWorldHint: !CLOSED_WORLD.includes(t.name) };

export const HIDDEN = [...CONTRACT ? [] : ["contract", "check"], ...LEAN ? [] : ["invariants"], ...enterpriseHiddenTools()];
const LOOP_NOTES: Record<string, string> = CONTRACT ? { open: " When cwd holds a game contract, the initial open includes a contract check; reopening the same project skips it.", perf: " With optimize, it ends with the final `check` of the whole contract." } : {};
export const LISTED = TOOLS.filter(t => !HIDDEN.includes(t.name)).map(t => LOOP_NOTES[t.name] ? { ...t, description: t.description + LOOP_NOTES[t.name] } : t) as object[];
if (PUBLISHED && !HIDDEN.includes(REPORT_TOOL.name)) LISTED.push(REPORT_TOOL);

export const COMPACT = process.env.PAPRIKA3D_TOOLS === "core";
export const GROUPS: Record<string, { tools: string[]; for: string }> = {
  tune: { tools: ["feel", "perf"], for: "how the controls feel in numbers, and frame time, draw calls and triangles against a budget" },
  models: { tools: ["model_audit", "model_run", "model_look"], for: "a GLB's size and triangles, and building a model in code and looking at it" },
  assets: { tools: ["reference", "asset_search", "sheet"], for: "reading reference pictures, the library of free models, textures and skies, picture sheets and generated models" },
  export: { tools: ["unity_export"], for: "the scene as a Unity project" },
};
export const shown = new Set<string>();
export const modelsUnlisted = () => COMPACT && !shown.has("models");
export const MORE_TOOL = { name: "more_tools", title: "More tools",
  description: `This list holds the paprika3d tools every page needs; the others come in groups, and \`group\` adds one to the list: ${Object.entries(GROUPS).map(([k, g]) => `${k} (${g.tools.join(", ")}: ${g.for})`).join("; ")}.`,
  inputSchema: { type: "object", properties: { group: { type: "string", enum: Object.keys(GROUPS), description: "The group to add to the tool list." } }, required: ["group"] },
  annotations: { readOnlyHint: true, openWorldHint: false } };
export const listed = () => !COMPACT ? LISTED : [...(LISTED as { name: string }[]).filter(t => !Object.entries(GROUPS).some(([k, g]) => g.tools.includes(t.name) && !shown.has(k))), MORE_TOOL];

// shown to the model in its system prompt, so it reaches for these tools even when no skill triggers
export const INSTRUCTIONS = "Use these `paprika` tools instead of Playwright or Chrome DevTools to run, see, test, play or profile any three.js, React Three Fiber or WebGL page in Chrome or Firefox (game, viewer, configurator, simulation, shader demo). " +
  "Workflow: `open` once (headless Chrome by default on a paused, seeded clock; later tools reload after edits), then `look` for the picture, `Never visible:` objects, and `Lighting:`/`Surfaces:` faults, then `interact` to play inputs frame by frame and `save` checks, then `test` after edits. " +
  "For a full build, use the `paprika-make` MCP prompt or read `paprika3d://skills/threejs-game/SKILL.md` and other `paprika3d://skills/` resources before writing shaders or geometry. " +
  "Other tools: `observe` for state, `eval` to run code in the page, `feel` for reaction timing, `perf` against a budget, `model_audit` to check or shrink GLBs, `model_run` and `model_look` to build a model in code (three and Manifold) and save a .glb, `unity_export` for a Unity project, `asset_search` for ready-made models (" + MODELS + ", CC BY or CC0), PBR textures or HDRI skies. " +
  "Before building a character, creature, vehicle, building, prop, surface texture or sky in code, search `asset_search` for it, as paprika-make's picking round does (https://github.com/Keeno-Corp/paprika3d/blob/main/skills/paprika-make/sheets.md#the-picking-round): `pick` a close hit (writes loading code and CREDITS.md) and build in code only what no search finds. " +
  "Calls on the same game run one at a time (later calls wait and report how long); calls on other games (`open`'s `game` name) run beside it.";

export const SKILLS = resolve(import.meta.dirname, "../skills");
export const SKILLS_PACK = resolve(import.meta.dirname, "../skills.tar.gz");
let packedSkills: Map<string, Buffer> | null | undefined;
function skillPack(): Map<string, Buffer> | null {
  if (packedSkills !== undefined) return packedSkills;
  if (existsSync(join(SKILLS, "paprika-make/SKILL.md"))) return packedSkills = null;
  return packedSkills = existsSync(SKILLS_PACK) ? readTarGz(SKILLS_PACK) : null;
}

export const MAKE = { name: "paprika-make", title: "Make a three.js page", description: "Builds a new three.js, React Three Fiber or WebGL page with the paprika3d tools: a short brief first, then the build start to finish.",
  arguments: [{ name: "request", description: "What to build, in the person's words.", required: true }] };

export const SKILL_URI = "paprika3d://skills/";
const MIME: Record<string, string> = {
  md: "text/markdown", html: "text/html", ts: "text/typescript", tsx: "text/typescript",
  jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", webp: "image/webp",
};
const BINARY_SKILL_EXT = new Set(["jpg", "jpeg", "png", "webp"]);
const extOf = (f: string) => f.slice(f.lastIndexOf(".") + 1).toLowerCase();
export const mime = (f: string) => MIME[extOf(f)] ?? "text/plain";

const formatSkillText = (raw: string) => raw.replace(/^Outside Claude Code \(an `npx skills add` install.*\n+/m, "").replaceAll("${CLAUDE_PLUGIN_ROOT}/skills/", SKILL_URI)
  .replaceAll("${CLAUDE_PLUGIN_ROOT}", dirname(SKILLS));

export const skillText = (rel: string) => {
  const pack = skillPack();
  if (pack) {
    const buf = pack.get(rel);
    if (!buf) throw new Error(`missing skill ${rel}`);
    return formatSkillText(buf.toString("utf8"));
  }
  return formatSkillText(readFileSync(join(SKILLS, rel), "utf8"));
};

export const skillFiles = () => {
  const pack = skillPack();
  if (pack) return [...pack.keys()].sort();
  return (readdirSync(SKILLS, { recursive: true }) as string[]).filter(f => statSync(join(SKILLS, f)).isFile()).map(f => f.replaceAll("\\", "/")).sort();
};

export function skillResource(uri: unknown) {
  let rel = "";
  try { if (typeof uri === "string" && uri.startsWith(SKILL_URI)) rel = decodeURIComponent(uri.slice(SKILL_URI.length)); } catch {}
  const pack = skillPack();
  if (pack) {
    const buf = rel ? pack.get(rel) : undefined;
    if (!buf) throw { code: -32002, message: `no resource ${uri}: resources/list names each one`, data: { uri } };
    const mimeType = mime(rel);
    if (BINARY_SKILL_EXT.has(extOf(rel))) return { contents: [{ uri, mimeType, blob: buf.toString("base64") }] };
    return { contents: [{ uri, mimeType, text: formatSkillText(buf.toString("utf8")) }] };
  }
  const file = resolve(SKILLS, rel);
  if (!rel || !skillFiles().includes(rel) || relative(realpathSync(SKILLS), realpathSync(file)).startsWith("..")) throw { code: -32002, message: `no resource ${uri}: resources/list names each one`, data: { uri } };
  const mimeType = mime(rel);
  if (BINARY_SKILL_EXT.has(extOf(rel))) return { contents: [{ uri, mimeType, blob: readFileSync(file).toString("base64") }] };
  return { contents: [{ uri, mimeType, text: formatSkillText(readFileSync(file, "utf8")) }] };
}

export function getPrompt(params: any) {
  const request = params?.arguments?.request;
  if (params?.name !== MAKE.name) throw { code: -32602, message: `no prompt named ${params?.name}: the one prompt is ${MAKE.name}` };
  if (typeof request !== "string" || !request.trim()) throw { code: -32602, message: `${MAKE.name} takes request, what to build in the person's words` };
  const skill = skillText("paprika-make/SKILL.md").replace(/^---\n[\s\S]*?\n---\n+/, "");
  const matches = matchSkills(request).filter(m => m.skill !== MAKE.name && !m.skill.startsWith("paprika-loop"));
  const guidance = matches.length ? `Read the matching skills before writing code:\n${matches.map(m => `- ${SKILL_URI}${m.skill}/SKILL.md (${m.reason})`).join("\n")}\n\n` : "";
  return { description: MAKE.description, messages: [{ role: "user", content: { type: "text", text: `Follow these instructions for this request: ${request.trim()}\n\nEach paprika3d:// path below is an MCP resource of the paprika3d server: read it with resources/read (resources/list names them all, the files of a folder included), not from disk.\n\n${guidance}${skill}` } }] };
}
