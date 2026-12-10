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
  let to = isNodeMode || !mod || !mod.__esModule ? __defProp(target, "default", { value: mod, enumerable: !0 }) : target;
  for (let key of __getOwnPropNames(mod))
    if (!__hasOwnProp.call(to, key))
      __defProp(to, key, {
        get: __accessProp.bind(mod, key),
        enumerable: !0
      });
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
var __esm = (fn, res) => () => (fn && (res = fn(fn = 0)), res);
var __require = /* @__PURE__ */ createRequire(import.meta.url);

import { json } from "node:stream/consumers";

import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
var THREE_CONTEXT = /\b(three\.?js|threejs|react[- ]three[- ]fiber|\br3f\b|webgl2?|webgpu|3d\s+(games?|scenes?|worlds?|pages?|sites?|viewers?|dioramas?|models?|assets?|props?|characters?|islands?|forests?|cities|city|dungeons?|shaders?|configurators?|portfolios?|animations?|trees?|buildings?|rocks?)|glb|gltf|usdz|shaders?|post[- ]?process|mesh(es)?|geometry|camera|orbitcontrols|rapier|instancedmesh)\b/i, BUILD_VERB = /\b(make|build|create|write|add|fix|debug|test|playtest|inspect|screenshot|profile|optimize|improve|extend|render|animate|export|convert|turn|style|restyle|look\s+like)\b/i, STYLE_RULES = [
  { skill: "living-ascii", reason: "directional 5x7 ASCII strands and 3D AsciiPass", re: /\b(living[- ]?ascii|ascii[- ]?(art|shader|loop|video|3d|animation|render|filter|pass))\b/i, standalone: !0 },
  { skill: "dither-1bit", reason: "1-bit Obra Dinn and ordered Bayer dithering pass", re: /\b(obra\s*dinn|1[- ]?bit\s*(dither|monochrome|shader|3d|look)|bayer\s*dither|ordered\s*dither|mac(intosh)?\s*classic\s*dither|game\s*boy\s*(dither|4[- ]?(shade|tone))|amber\s*crt)\b/i, standalone: !0 },
  { skill: "crosshatch-sketch", reason: "pen-and-ink cross-hatching, engraving and graphite pass", re: /\b(cross[- ]?hatch\w*|copperplate|woodcut|etching\s*(shader|look|3d)|graphite\s*sketch|pen[- ]?and[- ]?ink\s*(3d|shader|look|sketch))\b/i, standalone: !0 },
  { skill: "comic-halftone", reason: "Spider-Verse cel shading, Ben-Day halftone dots and bold ink", re: /\b(spider[- ]?verse|halftone|ben[- ]?day|comic[- ]?book\s*(shader|3d|look|style)|manga\s*screentone|pop[- ]?art\s*3d)\b/i, standalone: !0 },
  { skill: "voxel-art", reason: "MagicaVoxel-style voxel builder, mesh voxelizer and baked AO", re: /\b(magicavoxel|voxel\w*)\b/i, standalone: !0 },
  { skill: "moebius-sable", reason: "Moebius / Sable hand-inked outlines, desert cel bands and haze", re: /\b(moebius|mœbius|bande\s*dessin|sable\s*(style|look|shader)|journey\s*(style|look|shader))\b/i, standalone: !0 },
  { skill: "claymation", reason: "stop-motion plasticine clay textures, wrap light and 12 fps jitter", re: /\b(claymation|plasticine|stop[- ]?motion\s*clay|aardman|wallace\s*&?\s*gromit|hylics)\b/i, standalone: !0 },
  { skill: "papercraft", reason: "pop-up papercraft cards, cardboard edges and tilt-shift lens", re: /\b(papercraft|pop[- ]?up\s*book|paper\s*diorama|cut[- ]?paper|origami\s*3d)\b/i, standalone: !0 },
  { skill: "pixel-diorama", reason: "3D pixel-art and stroked-toon rotatable dioramas", re: /\b(pixel[- ]?diorama|3d\s*pixel[- ]?art|pixel[- ]?art\s*3d|stroked[- ]?toon|miniature\s*diorama)\b/i, standalone: !0 },
  { skill: "inkworks", reason: "ink engineering-sketch, drafting sheet and blueprint 3D", re: /\b(inkworks|engineering\s*(drawing|sketch)|drafting\s*sheet|cutaway\s*(diagram|3d)|blueprint\s*(3d|style|look))\b/i, standalone: !0 },
  { skill: "psx-lowpoly", reason: "PS1/PSX 240p render, vertex snapping, affine textures and CRT", re: /\b(ps1|psx|playstation\s*1|vertex\s*snap\w*|affine\s*texture|low[- ]?poly\s*horror|32[- ]?bit\s*3d)\b/i, standalone: !0 },
  { skill: "painterly", reason: "Kuwahara brush-stroke and watercolour post-pass", re: /\b(painterly|kuwahara|watercolou?r|gouache|oil\s*paint\w*|impressionist|storybook\s*paint)\b/i },
  { skill: "ghibli-anime", reason: "Ghibli / anime painted sky, soft toon bands, wind grass and cel outlines", re: /\b(ghibli|miyazaki|anime\s*(landscape|world|3d|shader|countryside|game)|cel[- ]?shaded\s*anime)\b/i, standalone: !0 },
  { skill: "pixelcore", reason: "2D deferred-lit WebGL2 pixel-art engine (no sprite sheets)", re: /\b(pixelcore|2d\s*(deferred[- ]?lit\s*)?pixel[- ]?art|deferred[- ]?lit\s*pixel|16[- ]?bit\s*2d\s*(game|scene|platformer|side[- ]?scroller))\b/i, standalone: !0 }
], ASSET_RULES = [
  { skill: "ez-tree", reason: "procedural multi-species 3D trees, foliage, LODs and .glb export", re: /\b(ez[- ]?tree|procedural\s*trees?|(3d\s+)?(oak|pine|willow|aspen)\s+trees?|trees?|forest|grove|foliage|woods)\b/i },
  { skill: "procedural-buildings", reason: "modular instanced multi-story 3D buildings, facades and .glb export", re: /\b(procedural\s*buildings?|city\s*blocks?|tenement|brownstone|apartments?|buildings?|skyline|street\s*corner|architecture)\b/i },
  { skill: "procedural-worlds", reason: "Delaunay/MST procedural 3D dungeons and WFC tile villages", re: /\b(procedural\s*(dungeon|world|village|town|level)|wave\s*function\s*collapse|\bwfc\b|dungeons?|roguelike\s*3d|tile\s*village)\b/i },
  { skill: "procedural-ik", reason: "zero-rig analytic 2-bone/3-bone IK legs and procedural walkers/spiders", re: /\b(procedural\s*(spider|creature|walker|ik)|inverse\s*kinematics|\bik\s*legs?\b|spider\s*(walk|rig|creature)|mech\s*walker|articulated\s*creature)\b/i, standalone: !0 },
  { skill: "procedural-rocks", reason: "SeedRock erosion rocks, basalt cliffs and MarchingCubes SDF arches", re: /\b(seedrock|procedural\s*rocks?|boulders?|cliffs?|basalt|stone\s*arch|sea\s*stack|marching\s*cubes|rock\s*formations?)\b/i },
  { skill: "prop-craft", reason: "parametric hard-surface 3D props with canvas PBR maps and .glb export", re: /\b(prop[- ]?craft|procedural\s*props?|kitbash|wooden\s*crates?|stone\s*bridge|lanterns?|barrels?|signposts?|3d\s*furniture|3d\s*props?)\b/i }
], TASK_RULES = [
  { skill: "threejs-perf", reason: "profile FPS, draw calls, triangles and optimize with perf", re: /\b(fps|frame\s*time|stutter\w*|lag\w*|slow\s*(render|frame|scene)|draw\s*calls?|profil\w*|optimi[sz]e\s*(fps|render|scene|three))\b/i },
  { skill: "threejs-glb-audit", reason: "audit and shrink .glb/.gltf/USD models with model_audit", re: /\b(audit\s*(glb|gltf|model)|shrink\s*(glb|gltf|model)|draco|meshopt|ktx2|large\s*(glb|gltf|model))\b/i },
  { skill: "threejs-to-unity", reason: "export three.js scene to Unity 6 via unity_export", re: /\b(unity(\s*6)?|export\s+to\s+unity|gltfast)\b/i },
  { skill: "threejs-to-unreal", reason: "export three.js scene to Unreal Engine 5 via fx.js handoff", re: /\b(unreal(\s*engine)?|ue5|export\s+to\s+unreal)\b/i },
  { skill: "threejs-visual-regression", reason: "before/after screenshot diff via look save and compare", re: /\b(visual\s*regression|screenshot\s*diff|before[- ]and[- ]after\s*(diff|compare))\b/i }
];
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
function matchSkills(prompt, cwd) {
  let text = prompt.trim();
  if (!text)
    return [];
  if (/^\s*\/(paprika3d:)?[a-z0-9-]+/.test(text))
    return [];
  let inThreeRepo = isThreeProject(cwd), explicitThree = THREE_CONTEXT.test(text), has3dContext = explicitThree || inThreeRepo && BUILD_VERB.test(text), picked = [], seen = /* @__PURE__ */ new Set, add = (skill, reason) => {
    if (seen.has(skill))
      return;
    seen.add(skill), picked.push({ skill, reason });
  }, styles = [];
  for (let r of STYLE_RULES)
    if (r.re.test(text) && (has3dContext || r.standalone))
      styles.push({ skill: r.skill, reason: r.reason });
  let assets = [];
  for (let r of ASSET_RULES)
    if (r.re.test(text) && (has3dContext || r.standalone))
      assets.push({ skill: r.skill, reason: r.reason });
  let tasks = [];
  if (has3dContext) {
    for (let r of TASK_RULES)
      if (r.re.test(text))
        tasks.push({ skill: r.skill, reason: r.reason });
  }
  if (!has3dContext && !styles.length && !assets.length)
    return [];
  if (!(styles.length === 1 && styles[0].skill === "pixelcore" && !explicitThree && !inThreeRepo))
    add("threejs-game", "open/look/interact workflow, window.__game and verification");
  for (let m of tasks.slice(0, 1))
    add(m.skill, m.reason);
  for (let m of styles.slice(0, 2))
    add(m.skill, m.reason);
  for (let m of assets.slice(0, 2))
    add(m.skill, m.reason);
  return picked.slice(0, 4);
}
function formatReminder(matches) {
  if (!matches.length)
    return "";
  return `paprika3d: before writing code, invoke ALL matching skills with the Skill tool (or read paprika3d://skills/<name>/SKILL.md): ${matches.map((m) => `\`paprika3d:${m.skill}\` (${m.reason})`).join(", ")}. Reuse their templates/generators instead of coding from scratch, and verify the live render with open and look.`;
}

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
