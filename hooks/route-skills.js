import { createRequire } from "node:module";
var __create = Object.create;
var { getPrototypeOf: __getProtoOf, defineProperty: __defProp, getOwnPropertyNames: __getOwnPropNames } = Object;
var __hasOwnProp = Object.prototype.hasOwnProperty;
function __accessProp(key) {
  return this[key];
}
var __toESMCache_node, __toESMCache_esm, __toESM = (mod, isNodeMode, target) => {
  var canCache = mod != null && typeof mod === "object";
  if (canCache) {
    var cache = isNodeMode ? __toESMCache_node ??= /* @__PURE__ */ new WeakMap : __toESMCache_esm ??= /* @__PURE__ */ new WeakMap, cached = cache.get(mod);
    if (cached)
      return cached;
  }
  target = mod != null ? __create(__getProtoOf(mod)) : {};
  let to = isNodeMode || !mod || !mod.__esModule || !__hasOwnProp.call(mod, "default") ? __defProp(target, "default", { value: mod, enumerable: !0 }) : target;
  if (mod && typeof mod === "object" || typeof mod === "function") {
    for (let key of __getOwnPropNames(mod))
      if (!__hasOwnProp.call(to, key))
        __defProp(to, key, {
          get: __accessProp.bind(mod, key),
          enumerable: !0
        });
  }
  if (canCache)
    cache.set(mod, to);
  return to;
};
var __commonJS = (cb, mod) => () => (mod || cb((mod = { exports: {} }).exports, mod), mod.exports);
var __returnValue = (v) => v;
function __exportSetter(name, newValue) {
  this[name] = __returnValue.bind(null, newValue);
}
var __export = (target, all) => {
  for (var name in all)
    __defProp(target, name, {
      get: all[name],
      enumerable: !0,
      configurable: !0,
      set: __exportSetter.bind(all, name)
    });
};
var __esm = (fn, res, err) => () => {
  if (fn)
    try {
      res = fn(fn = 0);
    } catch (e) {
      err = [e];
    }
  if (err)
    throw err[0];
  return res;
};
var __require = /* @__PURE__ */ createRequire(import.meta.url);

import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
function isThreeProject(cwd) {
  if (!cwd)
    return !1;
  let dir = resolve(cwd);
  for (let depth = 0;depth < 3; depth++) {
    try {
      let pkg = join(dir, "package.json");
      if (existsSync(pkg)) {
        let txt = readFileSync(pkg, "utf8");
        if (/"(three|@react-three\/fiber|@react-three\/drei|@paprika3d\/)/.test(txt))
          return !0;
      }
      let html = join(dir, "index.html");
      if (existsSync(html)) {
        let txt = readFileSync(html, "utf8").slice(0, 8192);
        if (/three(\.module)?\.js|from\s+["']three["']|THREE\./.test(txt))
          return !0;
      }
      if (existsSync(join(dir, "paprika3d", "state.json")))
        return !0;
    } catch {}
    let parent = dirname(dir);
    if (parent === dir)
      break;
    dir = parent;
  }
  return !1;
}
function hasExistingBrief(cwd) {
  if (!cwd)
    return !1;
  let dir = resolve(cwd);
  for (let depth = 0;depth < 3; depth++) {
    try {
      if (existsSync(join(dir, "BRIEF.md")) || existsSync(join(dir, "paprika-loop", "PROMPT.md")))
        return !0;
    } catch {}
    let parent = dirname(dir);
    if (parent === dir)
      break;
    dir = parent;
  }
  return !1;
}
function isCanvasGameProject(cwd) {
  for (let dir = cwd && resolve(cwd), depth = 0;dir && depth < 3; dir = dirname(dir), depth++)
    try {
      let pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")), deps = { ...pkg?.dependencies, ...pkg?.devDependencies };
      if (["phaser", "pixi.js", "@pixi/react"].some((name) => Object.hasOwn(deps, name)))
        return !0;
    } catch {}
  return !1;
}
function matchSkills(prompt, cwd) {
  let text = prompt.trim();
  if (!text)
    return [];
  let command = text.match(/^\/(?:paprika3d:)?([a-z0-9-]+)\b/)?.[1];
  if (command && command !== "paprika-make" && command !== "paprika-loop" && command !== "paprika-loop-swarm")
    return [];
  let named = NAMED_LIBRARIES.filter((r) => r.re.test(text)), inThreeRepo = isThreeProject(cwd), explicitThree = THREE_CONTEXT.test(text), build = BUILD_VERB.test(text), timedLoop = !command && LOOP_INTENT.test(text) && LOOP_DURATION.test(text), has2dContext = !command && (CANVAS_GAME_ENGINE.test(text) || FLAT_GAME.test(text) && !PIXELCORE.test(text) || (build || timedLoop) && isCanvasGameProject(cwd)), allow3d = !has2dContext || EXPLICIT_3D.test(text), features = allow3d && (build || /\buse\b/i.test(text)) && (explicitThree || !(/\b2d\b/i.test(text) || PIXELCORE.test(text))) ? FEATURE_RULES.filter((r) => r.re.test(text) && (explicitThree || inThreeRepo || !r.context || r.context.test(text))) : [], has3dContext = allow3d && (explicitThree || named.some((r) => !r.non3d) || features.length > 0 || inThreeRepo && build), assetContext = has3dContext || build && (SCENE_CONTEXT.test(text) || /\b(?:(?:add|generate)\s+(?:some\s+)?trees|procedural\s+(?:trees?|rocks?|buildings?))\b/i.test(text)), ui = build && UI_REQUEST.test(text), telemetry = TELEMETRY_REQUEST.test(text), styleContext = has3dContext || (build || /\bgive\b/i.test(text)) && STYLE_CONTEXT.test(text), generation = GENERATION_REQUEST.test(text) && GENERATION_SUBJECT.test(text) && (has3dContext || inThreeRepo || GENERATION_PROVIDER.test(text)), picked = [], seen = /* @__PURE__ */ new Set, add = (skill, reason) => {
    if (seen.has(skill))
      return;
    seen.add(skill), picked.push({ skill, reason });
  }, styles = [];
  for (let r of STYLE_RULES) {
    if (!(r.skill === "dither-1bit" && DITHER_1BIT_EXPLICIT.test(text) || r.re.test(text)) || !(styleContext || r.standalone))
      continue;
    if (r.skill === "dither-1bit" && !DITHER_1BIT_EXPLICIT.test(text) && DITHER_OCCLUSION_ONLY.test(text))
      continue;
    styles.push({ skill: r.skill, reason: r.reason });
  }
  let filteredStyles = styles.length > 1 && !DITHER_1BIT_EXPLICIT.test(text) ? styles.filter((s) => s.skill !== "dither-1bit") : styles, assets = [];
  for (let r of ASSET_RULES)
    if (r.re.test(text) && (assetContext || r.standalone) && !assets.some((m) => m.skill === r.skill))
      assets.push({ skill: r.skill, reason: r.reason });
  let tasks = [];
  if (has3dContext) {
    for (let r of TASK_RULES)
      if (r.re.test(text))
        tasks.push({ skill: r.skill, reason: r.reason });
  }
  let isLoopCommand = command === "paprika-loop" || command === "paprika-loop-swarm", existingLoopTarget = inThreeRepo || hasExistingBrief(cwd) || EXISTING_PROJECT_REF.test(text), swarmLoop = command === "paprika-loop-swarm" || !command && timedLoop && !has2dContext && SWARM_INTENT.test(text), prefaceMakeForLoop = (isLoopCommand || timedLoop && has3dContext && !has2dContext) && !existingLoopTarget;
  if (command && !prefaceMakeForLoop && !features.length && !styles.length && !assets.length && !tasks.length && !named.length && !ui && !telemetry)
    return [];
  if (!prefaceMakeForLoop && !has3dContext && !has2dContext && !generation && !styles.length && !assets.length && !named.length && !ui && !telemetry)
    return [];
  if (prefaceMakeForLoop)
    add("paprika-make", swarmLoop ? "initialize the new project through paprika-make's brief phase before starting paprika-loop-swarm" : "initialize the new project through paprika-make's brief phase before starting paprika-loop");
  if (generation && !command)
    add("paprika-make", "sheet check, approved BYOK generation and reusable art direction; read sheets.md");
  let pure2d = filteredStyles.length === 1 && filteredStyles[0].skill === "pixelcore" && !explicitThree && !inThreeRepo;
  if (has3dContext || !has2dContext && !pure2d && (styles.length || assets.length) && !generation)
    add("threejs-game", features.map((m) => m.reason).join("; ") || named.find((m) => m.skill === "threejs-game")?.reason || "open/look/interact workflow, window.__game and verification");
  if (has2dContext)
    add("2d-game", "React/TypeScript canvas game workflow, deterministic play and Capacitor packaging");
  for (let m of named)
    add(m.skill, m.reason);
  if (ui)
    add("ui-skills-root", "select the smallest matching UI skill");
  if (telemetry)
    add("game-telemetry", "granular event hooks, onboarding funnel, PostHog pipeline and live hillclimbing");
  if (timedLoop && (has2dContext || has3dContext))
    add(has2dContext ? "paprika-loop-2d" : swarmLoop ? "paprika-loop-swarm" : "paprika-loop", swarmLoop ? "timed unattended multi-agent swarm loop; confirm budget before starting paid sessions" : "timed unattended build; confirm before starting paid sessions");
  let limit = Math.max(4, picked.length + (prefaceMakeForLoop ? 1 : 0));
  for (let m of tasks.slice(0, 1))
    add(m.skill, m.reason);
  for (let m of filteredStyles.slice(0, 2))
    add(m.skill, m.reason);
  for (let m of assets.slice(0, 2))
    add(m.skill, m.reason);
  return picked.slice(0, limit);
}
function formatReminder(matches) {
  if (!matches.length)
    return "";
  let list = matches.map((m) => `\`paprika3d:${m.skill}\` (${m.reason})`).join(", "), isLoopPreface = matches.some((m) => m.skill === "paprika-make" && m.reason.includes("brief phase")), work = matches.some((m) => m.skill === "paprika-make" && !m.reason.includes("brief phase")) ? "For generation only, follow the picture/asset workflow without starting a new build. Check keys, confirm paid use and reference sharing, and reuse the approved style references." : isLoopPreface ? "Initialize the new project through paprika-make's brief phase first (unless the project already exists and you are iterating), then start the loop or swarm." : matches.every((m) => m.skill === "pixelcore") ? "Scaffold with the bundled pixelcore engine and verify it with open." : matches.every((m) => m.skill === "ui-skills-root") ? "Use the matching bundled skill for the UI work." : matches.every((m) => m.skill === "game-telemetry") ? "Use the bundled game-telemetry templates and pipeline tests." : matches.some((m) => m.skill === "referral-attribution") && matches.every((m) => ["referral-attribution", "player-identity", "game-telemetry"].includes(m.skill)) ? "Use the bundled attribution, identity and telemetry templates and tests." : matches.every((m) => m.skill === "player-identity" || m.skill === "game-telemetry") ? "Use the bundled identity and telemetry templates and tests as applicable." : "Reuse their templates/generators instead of coding from scratch, and verify the live render with open and look.";
  return `paprika3d: before writing code, invoke ALL matching skills with the Skill tool (or read paprika3d://skills/<name>/SKILL.md): ${list}. ${work}`;
}
var THREE_CONTEXT, BUILD_VERB, SCENE_CONTEXT, STYLE_CONTEXT, PIXELCORE, CANVAS_GAME_ENGINE, FLAT_GAME, EXPLICIT_3D, UI_REQUEST, TELEMETRY_REQUEST, PROC_THREE_TREE, GENERATION_REQUEST, GENERATION_SUBJECT, GENERATION_PROVIDER, LOOP_INTENT, LOOP_DURATION, SWARM_INTENT, EXISTING_PROJECT_REF, DITHER_1BIT_EXPLICIT, DITHER_OCCLUSION_ONLY, STYLE_RULES, ASSET_RULES, TASK_RULES, FEATURE_RULES, NAMED_LIBRARIES;
var init_route_skills_lib = __esm(() => {
  THREE_CONTEXT = /\b(three\.?js|threejs|react[- ]three[- ]fiber|\br3f\b|webgl2?|webgpu|3d\s+(games?|scenes?|worlds?|pages?|sites?|viewers?|dioramas?|models?|assets?|props?|characters?|islands?|forests?|cities|city|dungeons?|shaders?|configurators?|portfolios?|animations?|trees?|buildings?|rocks?)|glb|gltf|usdz|shaders?|post[- ]?process|mesh(es)?|geometry|camera|orbitcontrols|rapier|instancedmesh)\b/i, BUILD_VERB = /\b(make|build|create|generate|write|add|fix|debug|test|playtest|inspect|screenshot|profile|optimize|improve|extend|render|animate|export|convert|turn|style|restyle|scatter|fill|look\s+like)\b/i, SCENE_CONTEXT = /\b(scene|terrain|island|canyon|level|city\s+block|tenements?|dungeons?|tile\s+village|forest\s+of)\b/i, STYLE_CONTEXT = /\b(look\s+like|look|style|render|scene|effect|filter)\b/i, PIXELCORE = /\b(pixelcore|2d\s*(deferred[- ]?lit\s*)?pixel[- ]?art|deferred[- ]?lit\s*pixel|16[- ]?bit\s*2d\s*(game|scene|platformer|side[- ]?scroller)|(?:top[- ]down|side[- ]scrolling)\s+pixel[- ]art\s+game)\b/i, CANVAS_GAME_ENGINE = /\b(phaser(?:\s*3|\.js)?|pixi(?:js|\.js))\b/i, FLAT_GAME = /\b2d[- ]+(games?|platformers?|side[- ]?scrollers?|puzzlers?|shooters?|arcade)\b/i, EXPLICIT_3D = /\b(three\.?js|react[- ]three[- ]fiber|r3f|3d[- ]+(games?|scenes?|worlds?|pages?|platformers?|viewers?))\b/i, UI_REQUEST = /\b(?:usability|accessibility|visual\s+hierarchy)\b.*\b(?:screen|dashboard|app|interface|ui)\b|\b(?:screen|dashboard|app|interface|ui)\b.*\b(?:usability|accessibility|visual\s+hierarchy)\b/i, TELEMETRY_REQUEST = /\b(onboarding\s+funnel|d1\s*\/\s*d[37]|d(?:30|60|90)\s+retention|(?:game|player|funnel|event)\s+(?:telemetry|analytics|event\s+hooks?)|telemetry\s+(?:pipeline|suite|hooks?)|hill[- ]?climb\w*\s+(?:against\s+)?(?:cvr|retention|monetization|arpu)|posthog\b.{0,40}\b(?:game|funnel|telemetry|events?|retention|cvr|arpu)|(?:cvr|arpu|arppu)\b.{0,40}\b(?:telemetry|funnel|retention|game|onboarding|posthog|hill[- ]?climb))\b/i, PROC_THREE_TREE = /\bproc[- ]?three[- ]?tree\b/i, GENERATION_REQUEST = /\b(?:generat\w*|concept\s+art|reference\s+(?:art|imagery|images?)|image[- ]to[- ]3d)\b/i, GENERATION_SUBJECT = /\b(?:assets?|concept\s+art|reference\s+(?:art|imagery|images?)|textures?|image[- ]to[- ]3d|glb)\b/i, GENERATION_PROVIDER = /\b(?:fal(?:\.ai)?|scenario|gemini|nano[- ]banana|openai|gpt[- ]image)\b/i, LOOP_INTENT = /\b(unattended|keep\s+(building|improving|polishing|iterating)|iterative\s+(playtest|polish|build)|without\s+(me|asking))\b/i, LOOP_DURATION = /\b(?:for\s+(?:the\s+next\s+)?|over\s+the\s+next\s+)(?:(?:\d+(?:\.\d+)?|[a-z]+(?:-[a-z]+)?)\s+(?:minutes?|hours?)|an?\s+afternoon)\b/i, SWARM_INTENT = /\b(swarm|multi[- ]?agent|parallel\s+workers?)\b/i, EXISTING_PROJECT_REF = /\b(?:this|my|our|the\s+existing|current)\s+(?:[\w.-]+\s+){0,2}(?:game|scene|world|page|site|viewer|demo|app|project|prototype|repo)\b|\b(?:keep\s+(?:improving|polishing|iterating|playtesting)|iterat(?:e|ing|ive)|polish|improve|refine|upgrade)\b/i, DITHER_1BIT_EXPLICIT = /\b(obra\s*dinn|1[- ]?bit\s*(?:and\s+)?(?:dither\w*|monochrome|shader|3d|look)|mac(intosh)?\s*classic\s*dither|classic\s+macintosh\s+screen|game\s*boy\s*(dither|4[- ]?(shade|tone))|amber\s*crt)\b/i, DITHER_OCCLUSION_ONLY = /\b(screen[- ]?door|camera\s+occlusion|occlusion\s+(dither\w*|fade)|dither\w*\s+(camera\s+)?(occlusion|fade|transparen\w*))\b/i, STYLE_RULES = [
    { skill: "living-ascii", reason: "directional 5x7 ASCII strands and 3D AsciiPass", re: /\b(living[- ]?ascii|ascii[- ]?(art|shader|loop|video|3d|animation|render|filter|pass)|scene\b.{0,24}\banimated\s+text\s+characters)\b/i, standalone: !0 },
    { skill: "dither-1bit", reason: "1-bit Obra Dinn and ordered Bayer dithering pass", re: /\b(bayer\s*dither|ordered\s*dither)\b/i, standalone: !0 },
    { skill: "crosshatch-sketch", reason: "pen-and-ink cross-hatching, engraving and graphite pass", re: /\b(cross[- ]?hatch\w*|copperplate|woodcut|etching\s*(shader|look|3d)|graphite\s*sketch|pencil\s+sketch\s+(?:look|style)|pen[- ]?and[- ]?ink\s*(3d|shader|look|sketch))\b/i, standalone: !0 },
    { skill: "comic-halftone", reason: "Spider-Verse cel shading, Ben-Day halftone dots and bold ink", re: /\b(spider[- ]?verse|halftone|ben[- ]?day|comic[- ]?book\s*(shader|3d|look|style)|look\s+like\s+(?:a\s+)?comic[- ]?book|manga\s*screentone|pop[- ]?art\s*3d)\b/i, standalone: !0 },
    { skill: "voxel-art", reason: "MagicaVoxel-style voxel builder, mesh voxelizer and baked AO", re: /\b(magicavoxel|voxel\w*|(?:model|mesh)\b.{0,32}\binto\s+(?:little\s+)?colou?red\s+cubes)\b/i, standalone: !0 },
    { skill: "moebius-sable", reason: "Moebius / Sable hand-inked outlines, desert cel bands and haze", re: /\b(moebius|mœbius|bande\s*dessin|sable[- ]+(style|look|shader)|journey\s*(style|look|shader))\b/i, standalone: !0 },
    { skill: "claymation", reason: "stop-motion plasticine clay textures, wrap light and 12 fps jitter", re: /\b(claymation|plasticine|stop[- ]?motion\s*clay|aardman|wallace\s*&?\s*gromit|hylics)\b/i, standalone: !0 },
    { skill: "papercraft", reason: "pop-up papercraft cards, cardboard edges and tilt-shift lens", re: /\b(papercraft|pop[- ]?up\s*book|paper\s*diorama|cut[- ]?paper|origami\s*3d)\b/i, standalone: !0 },
    { skill: "pixel-diorama", reason: "3D pixel-art and stroked-toon rotatable dioramas", re: /\b(pixel[- ]?(?:art\s+)?diorama|3d\s*pixel[- ]?art|isometric\s+pixel[- ]art\b.{0,40}\b(?:turntable|rotat\w*)|pixel[- ]?art\s*3d|stroked[- ]?toon|miniature\s*diorama)\b/i, standalone: !0 },
    { skill: "inkworks", reason: "ink engineering-sketch, drafting sheet and blueprint 3D", re: /\b(inkworks|engineering\s*(drawing|sketch)|drafting\s*sheet|cutaway\s*(diagram|3d)|blueprint\s*(3d|style|look)|look\s+like\s+(?:a\s+)?(?:technical\s+)?blueprint)\b/i, standalone: !0 },
    { skill: "psx-lowpoly", reason: "PS1/PSX 240p render, vertex snapping, affine textures and CRT", re: /\b(ps1|psx|playstation\s*1|vertex\s*snap\w*|affine\s*texture|low[- ]?poly\s*horror|32[- ]?bit\s*3d)\b/i, standalone: !0 },
    { skill: "painterly", reason: "Kuwahara brush-stroke and watercolour post-pass", re: /\b(painterly|kuwahara|watercolou?r|gouache|oil\s*paint\w*|impressionist|storybook\s*paint)\b/i },
    { skill: "ghibli-anime", reason: "Ghibli / anime painted sky, soft toon bands, wind grass and cel outlines", re: /\b(ghibli|miyazaki|anime\s*(landscape|world|3d|shader|countryside|game)|cel[- ]?shaded\s*anime)\b/i, standalone: !0 },
    { skill: "pixelcore", reason: "2D deferred-lit WebGL2 pixel-art engine (no sprite sheets)", re: PIXELCORE, standalone: !0 }
  ], ASSET_RULES = [
    { skill: "ez-tree", reason: "ProcThreeTree species catalog and TreeGen Studio recipes", re: PROC_THREE_TREE, standalone: !0 },
    { skill: "ez-tree", reason: "procedural multi-species 3D trees, foliage, LODs and .glb export", re: /\b(ez[- ]?tree|procedural\s*trees?|(3d\s+)?(oak|pine|willow|aspen)\s+trees?|trees?|forest|grove|foliage|woods)\b/i },
    { skill: "procedural-buildings", reason: "modular instanced multi-story 3D buildings, facades and .glb export", re: /\b(procedural\s*buildings?|city\s*blocks?|tenement|brownstone|apartments?|buildings|(?:a|the|3d|office|tall|brick|modern|apartment|storey|story)\s+building|building\s+(?:facades?|models?|exteriors?)|skyline|street\s*corner|architecture)\b/i },
    { skill: "procedural-worlds", reason: "Delaunay/MST procedural 3D dungeons and WFC tile villages", re: /\b(procedural\s*(dungeon|world|village|town|level)|wave\s*function\s*collapse|\bwfc\b|dungeons?|roguelike\s*3d|tile\s*village)\b/i },
    { skill: "procedural-ik", reason: "zero-rig analytic 2-bone/3-bone IK legs and procedural walkers/spiders", re: /\b(procedural\s*(spider|creature|walker|ik)|inverse\s*kinematics|\bik\s*legs?\b|spider\s+(?:that\s+)?(?:walk\w*|rig|creature)|mech\s*walker|articulated\s*creature)\b/i, standalone: !0 },
    { skill: "procedural-rocks", reason: "SeedRock erosion rocks, basalt cliffs and MarchingCubes SDF arches", re: /\b(seedrock|rocks?|boulders?|cliffs?|basalt|stone\s*arch|sea\s*stack|marching\s*cubes)\b/i },
    { skill: "prop-craft", reason: "parametric hard-surface 3D props with canvas PBR maps and .glb export", re: /\b(prop[- ]?craft|procedural\s*props?|kitbash|wooden\s*crates?|stone\s*bridge|lanterns?|barrels?|signposts?|3d\s*furniture|3d\s*props?)\b/i }
  ], TASK_RULES = [
    { skill: "threejs-perf", reason: "profile FPS, draw calls, triangles and optimize with perf", re: /\b(fps|frame\s*time|stutter\w*|lag\w*|slow\s*(render|frame|scene)|draw\s*calls?|profil\w*|optimi[sz]e\s*(fps|render|scene|three))\b/i },
    { skill: "threejs-glb-audit", reason: "audit and shrink .glb/.gltf/USD models with model_audit", re: /\b(audit\s*(glb|gltf|model)|shrink\s*(glb|gltf|model)|draco|meshopt|ktx2|large\s*(glb|gltf|model)|(?:reduce|simplify|compress)\b.{0,40}\b(?:glb|gltf))\b/i },
    { skill: "threejs-to-unity", reason: "export three.js scene to Unity 6 via unity_export", re: /\b(unity(\s*6)?|export\s+to\s+unity|gltfast)\b/i },
    { skill: "threejs-to-unreal", reason: "export three.js scene to Unreal Engine 5 via fx.js handoff", re: /\b(unreal(\s*engine)?|ue5|export\s+to\s+unreal)\b/i },
    { skill: "threejs-visual-regression", reason: "before/after screenshot diff via look save and compare", re: /\b(visual\s*regression|screenshot\s*diff|before[- ]and[- ]after\s*(diff|compare))\b/i },
    { skill: "threejs-screenshot", reason: "capture and inspect a rendered frame via open and look", re: /\b(?:(?:take|capture|grab|save|render)(?:\s+[\w-]+){0,4}\s+screenshots?|(?:capture|grab)(?:\s+[\w-]+){0,3}\s+frames?|screenshot\s+(?:this|the|my|our))\b/i }
  ], FEATURE_RULES = [
    { re: /\b(?:lake|ocean|sea|river|pond)\b|\b(?:generate\s+water|water\s+(?:waves|surface|shader))\b/i, context: /\b(scene|level|terrain|island|valley|waves?|boats?|flowing|generate\s+water|water\s+(?:surface|shader))\b|\b(?:add|generate)\s+(?:an?\s+)?(?:lake|ocean|river|pond)\b/i, reason: "use water() from fx.js for waves and floating objects (references/fx.md)" },
    { re: /\bpath[- ]?finding\b|\bnavigat\w*\s+around\s+(?:walls|obstacles)\b/i, context: /\b(enem(?:y|ies)|npcs?|game|level|scene|terrain)\b/i, reason: "use navmesh() from navmesh.js for navigable paths (references/fx.md)" },
    { re: /\b(physics|rigid[- ]bod(?:y|ies)|collisions?)\b|\b(?:fall\w*\s+and\s+bounc\w*|bounc\w*\s+(?:off|when))\b/i, context: /\b(game|scene|level|ground|crates?|terrain)\b/i, reason: "use physics() from game-state.js for Rapier (references/state.md)" },
    { re: /\b(cad\s+solids?|boolean\s+(?:cutouts?|operations?|shapes?|subtraction|unions?)|solid\s+modell?ing)\b/i, reason: "use Manifold in geo.js or model_run for solid geometry (references/geometry.md)" },
    { re: /\bgrass\b/i, context: /\b(blades?|sway\w*|wind|terrain|scene|level|meadow)\b/i, reason: "use foliage() from fx.js for wind-swayed grass (references/fx.md)" },
    { re: /\bgpu\s+instancing\b|\bidentical\s+meshes\b.{0,60}\bdraw\s+calls?\b/i, reason: "use instancing for repeated meshes (references/optimize.md)" }
  ], NAMED_LIBRARIES = [
    { skill: "threejs-game", reason: "follow the matching bundled geometry, physics, effects or optimization reference", re: /\b(waterthreejs|navcat|navmesh\.js|manifold-3d|rapier3d(?:-deterministic-compat)?|fx\.js|geo\.js|game-state\.js|three\.ez\/instanced-mesh)\b/i },
    { skill: "pixel-diorama", reason: "Diorama's pixel-art or stroked-toon renderer", re: /\b(sloemo01\/diorama|pixel[- ]diorama)\b/i },
    { skill: "psx-lowpoly", reason: "PSX shader pipeline and low-poly modeling kit", re: /\b(threejs-psx-shader|urp-psx-forked|low-poly-modeling-skill|psx-lowpoly)\b/i },
    { skill: "painterly", reason: "Kuwahara and watercolour post-pass", re: /\b(claude-drawing-skill|painterly|kuwahara)\b/i },
    { skill: "ghibli-anime", reason: "Ghibli sky, toon lighting and cel shader kit", re: /\b(ghibli-threejs|cel-toon-3d|three-anime-style|ghibli-anime)\b/i },
    { skill: "ez-tree", reason: "bundled tree generator with species presets and .glb export", re: /\bez[- ]?tree\b/i },
    { skill: "procedural-buildings", reason: "bundled building generator with modular instanced facades", re: /\b(buildinggeneratorthreejs|procedural-buildings)\b/i },
    { skill: "procedural-worlds", reason: "bundled dungeon generator and 2D/3D WFC solvers", re: /\b(threejs-procedural-dungeon|three-wfc|ndwfc|procedural-worlds)\b/i },
    { skill: "procedural-ik", reason: "bundled analytic IK spider and walker kit", re: /\b(threejs-procedural-spider|procedural-ik)\b/i },
    { skill: "procedural-rocks", reason: "bundled SeedRock geometry and erosion generator", re: /\b(seedrock|procedural-rocks)\b/i },
    { skill: "dither-1bit", reason: "bundled ordered dithering pass", re: /\b(niccolofanton\/dithering-shader|dithering-shader|dither-1bit)\b/i },
    { skill: "crosshatch-sketch", reason: "bundled sketch and cross-hatching pass", re: /\b(spite\/sketch|crosshatch-sketch)\b/i },
    { skill: "comic-halftone", reason: "bundled Inkwell-inspired Ben-Day halftone pass", re: /\b(velkinastudio\/inkwell|inkwell|comic-halftone)\b/i },
    { skill: "voxel-art", reason: "bundled mesh voxelizer and palette kit", re: /\b(voxelize-3d-model|voxel-art)\b/i },
    { skill: "inkworks", reason: "bundled engineering-sketch and blueprint kit", re: /\b(inkworks(?:-skill)?)\b/i },
    { skill: "papercraft", reason: "bundled pop-up paper kits", re: /\bpapercraft\b/i },
    { skill: "living-ascii", reason: "bundled 5x7 ASCII strands and 3D AsciiPass", re: /\bliving[- ]ascii\b/i },
    { skill: "pixelcore", reason: "bundled 2D deferred-lit pixel-art engine", re: /\bpixelcore\b/i, non3d: !0 },
    { skill: "ui-skills-root", reason: "select the smallest matching UI skill", re: /\b(ui-skills(?:-root)?|ibelick\/skills)\b/i, non3d: !0 },
    { skill: "game-telemetry", reason: "granular event hooks, onboarding funnel, PostHog pipeline and live hillclimbing", re: /\bgame[- ]telemetry\b/i, non3d: !0 },
    { skill: "player-identity", reason: "persistent guest identity and optional verified game accounts", re: /\b(?:player[- ](?:identity|auth(?:entication)?|sign[- ]?in|login|accounts?)|game authentication)\b/i, non3d: !0 },
    { skill: "referral-attribution", reason: "game referral links and campaign measurement through shared telemetry", re: /\b(?:referral[- ]attribution|organic (?:link )?referrals?|install[- ]referrer|meta (?:ads|conversions api)|SKAdNetwork|AdAttributionKit)\b/i, non3d: !0 }
  ];
});

init_route_skills_lib();
import { json } from "node:stream/consumers";
var input = await json(process.stdin).catch(() => null), agy = !!input && (("conversationId" in input) && !("session_id" in input)), prompt = String(input?.prompt ?? input?.user_prompt ?? input?.message ?? ""), cwd = typeof input?.cwd === "string" ? input.cwd : input?.workspacePaths?.[0], msg = formatReminder(matchSkills(prompt, cwd));
if (!msg) {
  if (agy)
    console.log("{}");
  process.exit(0);
}
if (agy)
  console.log(JSON.stringify({ systemMessage: msg }));
else
  console.log(JSON.stringify({
    hookSpecificOutput: {
      hookEventName: "UserPromptSubmit",
      additionalContext: msg
    }
  }));
process.exit(0);
