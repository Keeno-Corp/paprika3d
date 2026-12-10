// Pure matching logic for hooks/route-skills.ts (split out so hooks/route-skills.ts runs unconditionally when
// imported by hooks/start.js, just like hooks/before-stop.ts and hooks/after-batch.ts).
// Uses node: APIs only (never Bun.* or import.meta.dir).
import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

export interface SkillMatch {
  skill: string;
  reason: string;
}

const THREE_CONTEXT = /\b(three\.?js|threejs|react[- ]three[- ]fiber|\br3f\b|webgl2?|webgpu|3d\s+(games?|scenes?|worlds?|pages?|sites?|viewers?|dioramas?|models?|assets?|props?|characters?|islands?|forests?|cities|city|dungeons?|shaders?|configurators?|portfolios?|animations?|trees?|buildings?|rocks?)|glb|gltf|usdz|shaders?|post[- ]?process|mesh(es)?|geometry|camera|orbitcontrols|rapier|instancedmesh)\b/i;
const BUILD_VERB = /\b(make|build|create|write|add|fix|debug|test|playtest|inspect|screenshot|profile|optimize|improve|extend|render|animate|export|convert|turn|style|restyle|look\s+like)\b/i;

const STYLE_RULES: { skill: string; reason: string; re: RegExp; standalone?: boolean }[] = [
  { skill: "living-ascii", reason: "directional 5x7 ASCII strands and 3D AsciiPass", re: /\b(living[- ]?ascii|ascii[- ]?(art|shader|loop|video|3d|animation|render|filter|pass))\b/i, standalone: true },
  { skill: "dither-1bit", reason: "1-bit Obra Dinn and ordered Bayer dithering pass", re: /\b(obra\s*dinn|1[- ]?bit\s*(dither|monochrome|shader|3d|look)|bayer\s*dither|ordered\s*dither|mac(intosh)?\s*classic\s*dither|game\s*boy\s*(dither|4[- ]?(shade|tone))|amber\s*crt)\b/i, standalone: true },
  { skill: "crosshatch-sketch", reason: "pen-and-ink cross-hatching, engraving and graphite pass", re: /\b(cross[- ]?hatch\w*|copperplate|woodcut|etching\s*(shader|look|3d)|graphite\s*sketch|pen[- ]?and[- ]?ink\s*(3d|shader|look|sketch))\b/i, standalone: true },
  { skill: "comic-halftone", reason: "Spider-Verse cel shading, Ben-Day halftone dots and bold ink", re: /\b(spider[- ]?verse|halftone|ben[- ]?day|comic[- ]?book\s*(shader|3d|look|style)|manga\s*screentone|pop[- ]?art\s*3d)\b/i, standalone: true },
  { skill: "voxel-art", reason: "MagicaVoxel-style voxel builder, mesh voxelizer and baked AO", re: /\b(magicavoxel|voxel\w*)\b/i, standalone: true },
  { skill: "moebius-sable", reason: "Moebius / Sable hand-inked outlines, desert cel bands and haze", re: /\b(moebius|mœbius|bande\s*dessin|sable\s*(style|look|shader)|journey\s*(style|look|shader))\b/i, standalone: true },
  { skill: "claymation", reason: "stop-motion plasticine clay textures, wrap light and 12 fps jitter", re: /\b(claymation|plasticine|stop[- ]?motion\s*clay|aardman|wallace\s*&?\s*gromit|hylics)\b/i, standalone: true },
  { skill: "papercraft", reason: "pop-up papercraft cards, cardboard edges and tilt-shift lens", re: /\b(papercraft|pop[- ]?up\s*book|paper\s*diorama|cut[- ]?paper|origami\s*3d)\b/i, standalone: true },
  { skill: "pixel-diorama", reason: "3D pixel-art and stroked-toon rotatable dioramas", re: /\b(pixel[- ]?diorama|3d\s*pixel[- ]?art|pixel[- ]?art\s*3d|stroked[- ]?toon|miniature\s*diorama)\b/i, standalone: true },
  { skill: "inkworks", reason: "ink engineering-sketch, drafting sheet and blueprint 3D", re: /\b(inkworks|engineering\s*(drawing|sketch)|drafting\s*sheet|cutaway\s*(diagram|3d)|blueprint\s*(3d|style|look))\b/i, standalone: true },
  { skill: "psx-lowpoly", reason: "PS1/PSX 240p render, vertex snapping, affine textures and CRT", re: /\b(ps1|psx|playstation\s*1|vertex\s*snap\w*|affine\s*texture|low[- ]?poly\s*horror|32[- ]?bit\s*3d)\b/i, standalone: true },
  { skill: "painterly", reason: "Kuwahara brush-stroke and watercolour post-pass", re: /\b(painterly|kuwahara|watercolou?r|gouache|oil\s*paint\w*|impressionist|storybook\s*paint)\b/i },
  { skill: "ghibli-anime", reason: "Ghibli / anime painted sky, soft toon bands, wind grass and cel outlines", re: /\b(ghibli|miyazaki|anime\s*(landscape|world|3d|shader|countryside|game)|cel[- ]?shaded\s*anime)\b/i, standalone: true },
  { skill: "pixelcore", reason: "2D deferred-lit WebGL2 pixel-art engine (no sprite sheets)", re: /\b(pixelcore|2d\s*(deferred[- ]?lit\s*)?pixel[- ]?art|deferred[- ]?lit\s*pixel|16[- ]?bit\s*2d\s*(game|scene|platformer|side[- ]?scroller))\b/i, standalone: true },
];

const ASSET_RULES: { skill: string; reason: string; re: RegExp; standalone?: boolean }[] = [
  { skill: "ez-tree", reason: "procedural multi-species 3D trees, foliage, LODs and .glb export", re: /\b(ez[- ]?tree|procedural\s*trees?|(3d\s+)?(oak|pine|willow|aspen)\s+trees?|trees?|forest|grove|foliage|woods)\b/i },
  { skill: "procedural-buildings", reason: "modular instanced multi-story 3D buildings, facades and .glb export", re: /\b(procedural\s*buildings?|city\s*blocks?|tenement|brownstone|apartments?|buildings?|skyline|street\s*corner|architecture)\b/i },
  { skill: "procedural-worlds", reason: "Delaunay/MST procedural 3D dungeons and WFC tile villages", re: /\b(procedural\s*(dungeon|world|village|town|level)|wave\s*function\s*collapse|\bwfc\b|dungeons?|roguelike\s*3d|tile\s*village)\b/i },
  { skill: "procedural-ik", reason: "zero-rig analytic 2-bone/3-bone IK legs and procedural walkers/spiders", re: /\b(procedural\s*(spider|creature|walker|ik)|inverse\s*kinematics|\bik\s*legs?\b|spider\s*(walk|rig|creature)|mech\s*walker|articulated\s*creature)\b/i, standalone: true },
  { skill: "procedural-rocks", reason: "SeedRock erosion rocks, basalt cliffs and MarchingCubes SDF arches", re: /\b(seedrock|procedural\s*rocks?|boulders?|cliffs?|basalt|stone\s*arch|sea\s*stack|marching\s*cubes|rock\s*formations?)\b/i },
  { skill: "prop-craft", reason: "parametric hard-surface 3D props with canvas PBR maps and .glb export", re: /\b(prop[- ]?craft|procedural\s*props?|kitbash|wooden\s*crates?|stone\s*bridge|lanterns?|barrels?|signposts?|3d\s*furniture|3d\s*props?)\b/i },
];

const TASK_RULES: { skill: string; reason: string; re: RegExp }[] = [
  { skill: "threejs-perf", reason: "profile FPS, draw calls, triangles and optimize with perf", re: /\b(fps|frame\s*time|stutter\w*|lag\w*|slow\s*(render|frame|scene)|draw\s*calls?|profil\w*|optimi[sz]e\s*(fps|render|scene|three))\b/i },
  { skill: "threejs-glb-audit", reason: "audit and shrink .glb/.gltf/USD models with model_audit", re: /\b(audit\s*(glb|gltf|model)|shrink\s*(glb|gltf|model)|draco|meshopt|ktx2|large\s*(glb|gltf|model))\b/i },
  { skill: "threejs-to-unity", reason: "export three.js scene to Unity 6 via unity_export", re: /\b(unity(\s*6)?|export\s+to\s+unity|gltfast)\b/i },
  { skill: "threejs-to-unreal", reason: "export three.js scene to Unreal Engine 5 via fx.js handoff", re: /\b(unreal(\s*engine)?|ue5|export\s+to\s+unreal)\b/i },
  { skill: "threejs-visual-regression", reason: "before/after screenshot diff via look save and compare", re: /\b(visual\s*regression|screenshot\s*diff|before[- ]and[- ]after\s*(diff|compare))\b/i },
];

/** Quick local check: does `cwd` already look like a three.js / WebGL project? */
export function isThreeProject(cwd?: string): boolean {
  if (!cwd) return false;
  let dir = resolve(cwd);
  for (let depth = 0; depth < 3; depth++) {
    try {
      const pkg = join(dir, "package.json");
      if (existsSync(pkg)) {
        const txt = readFileSync(pkg, "utf8");
        if (/"(three|@react-three\/fiber|@react-three\/drei|@paprika3d\/)/.test(txt)) return true;
      }
      const html = join(dir, "index.html");
      if (existsSync(html)) {
        const txt = readFileSync(html, "utf8").slice(0, 8192);
        if (/three(\.module)?\.js|from\s+["']three["']|THREE\./.test(txt)) return true;
      }
      if (existsSync(join(dir, "paprika3d", "state.json"))) return true;
    } catch {}
    const parent = dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return false;
}

export function matchSkills(prompt: string, cwd?: string): SkillMatch[] {
  const text = prompt.trim();
  if (!text) return [];
  // Explicit slash command already targets a skill; stay quiet
  if (/^\s*\/(paprika3d:)?[a-z0-9-]+/.test(text)) return [];

  const inThreeRepo = isThreeProject(cwd);
  const explicitThree = THREE_CONTEXT.test(text);
  const has3dContext = explicitThree || (inThreeRepo && BUILD_VERB.test(text));

  const picked: SkillMatch[] = [];
  const seen = new Set<string>();
  const add = (skill: string, reason: string) => {
    if (seen.has(skill)) return;
    seen.add(skill);
    picked.push({ skill, reason });
  };

  const styles: SkillMatch[] = [];
  for (const r of STYLE_RULES) {
    if (r.re.test(text) && (has3dContext || r.standalone)) styles.push({ skill: r.skill, reason: r.reason });
  }

  const assets: SkillMatch[] = [];
  for (const r of ASSET_RULES) {
    if (r.re.test(text) && (has3dContext || r.standalone)) assets.push({ skill: r.skill, reason: r.reason });
  }

  const tasks: SkillMatch[] = [];
  if (has3dContext) {
    for (const r of TASK_RULES) {
      if (r.re.test(text)) tasks.push({ skill: r.skill, reason: r.reason });
    }
  }

  if (!has3dContext && !styles.length && !assets.length) return [];

  const pure2d = styles.length === 1 && styles[0]!.skill === "pixelcore" && !explicitThree && !inThreeRepo;
  if (!pure2d) add("threejs-game", "open/look/interact workflow, window.__game and verification");

  for (const m of tasks.slice(0, 1)) add(m.skill, m.reason);
  for (const m of styles.slice(0, 2)) add(m.skill, m.reason);
  for (const m of assets.slice(0, 2)) add(m.skill, m.reason);

  return picked.slice(0, 4);
}

export function formatReminder(matches: SkillMatch[]): string {
  if (!matches.length) return "";
  const list = matches.map(m => `\`paprika3d:${m.skill}\` (${m.reason})`).join(", ");
  return `paprika3d: before writing code, invoke ALL matching skills with the Skill tool (or read paprika3d://skills/<name>/SKILL.md): ${list}. Reuse their templates/generators instead of coding from scratch, and verify the live render with open and look.`;
}
