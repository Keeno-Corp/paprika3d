#!/usr/bin/env node
// @ts-check
// new-project — start a pixelcore project: copy the engine and the first page of the deliverable into a folder and
// set the internal resolution. See --help.

import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { parseArgs, runMain, UsageError } from './lib/cli.mjs';
import { KINDS, ALIASES, ROUTES, kindFor } from './lib/routes.mjs';
import { PLAN_VERSION } from '../assets/engine/world/blockout.js';

const SCRIPTS_DIR = path.dirname(fileURLToPath(import.meta.url));
const SKILL_DIR = path.dirname(SCRIPTS_DIR);

/** Aspect presets -> internal size. */
export const PRESETS = {
  '16:9': [640, 360], '16:9-small': [480, 270], '16:9-tiny': [320, 180], '4:3': [480, 360], '1:1': [360, 360],
  '9:16': [360, 640], '21:9': [840, 360],
};

/** Files of the starter that are the USER's once written: --force never overwrites them. */
export const KEEP_IF_PRESENT = new Set(['DECISIONS.md']);

/** Marker that tells new-project which starter lines carry the internal size. */
export const SIZE_MARKER = 'px:size';

/** The kinds whose first page reads plan.json (the others bring their own frame). */
const PLAN_KINDS = ['still', 'loop', 'film', 'game', 'ui'];

/** @param {[number, number]} size @param {string} kind */
function starterPlan(size, kind) {
  const game = kind === 'game';
  const shapes = [
    ...(game ? [{ id: 'ground', plane: 'play', shape: { box: [0, 0.89, 1, 0.11] }, material: { ramp: 'grey', body: 2, cast: 'slab' } }] : []),
    { id: 'mass', plane: 'play', shape: { box: game ? [0.3, 0.55, 0.1, 0.34] : [0, 0.7, 1, 0.3] }, material: { ramp: 'grey', body: game ? 3 : 2 } },
  ];
  return {
    version: PLAN_VERSION,
    size,
    ...(game ? { scene: [2 * size[0], size[1]], start: [0.12, 1] } : {}),
    planes: [{ name: 'play', depth: 0 }, { name: 'sky', depth: 1 }],
    palette: { ramps: { grey: [0x474747, 0x656565, 0x808080, 0x9a9a9a, 0xb8b8b8] } },
    shapes,
    regions: shapes.map(({ id, shape }) => ({ name: id, shape: id, box: shape.box })),
    light: { key: { azimuth: 120, elevation: 45, color: 0xffffff, intensity: 1 }, fill: { near: 0.4, far: 0.5 } },
  };
}

/**
 * The decisions template for one kind: the Deliverable line leads with the kind word (the scripts read it), the
 * Anchor line says none, a still's Motion line says so, and a character gets its own four lines in place of Planes
 * to Light. Lines the kind has no use for are dropped; everything else stays the template's prompt.
 * @param {string} text the template (assets/starter/DECISIONS.md) @param {string} kind one of KINDS @returns {string}
 */
export function decisionsFor(text, kind) {
  const head = text.slice(0, Math.max(0, text.search(/^- \*\*/m))), bullets = text.slice(head.length).split(/\n(?=- \*\*)/);
  const name = (/** @type {string} */ b) => (/^- \*\*([^:*]+):?\*\*/.exec(b) || ['', ''])[1].trim().toLowerCase();
  const sheet = kind === 'character', scroll = kind === 'game' || kind === 'loop' || kind === 'film';
  /** @type {string[]} */ const out = [];
  for (const b of bullets) {
    const n = name(b);
    if (n === 'deliverable') out.push(`- **Deliverable:** ${kind} — ${(/format \([\s\S]*$/.exec(b) || ['format, length, files to hand over.'])[0].trimEnd()}`);
    else if (n === 'anchor') out.push('- **Anchor:** none');
    else if (n === 'motion' && kind === 'still') out.push('- **Motion:** none: still.');
    else if (n === 'opening view' && !scroll) continue;
    else if (sheet && ['planes', 'shapes', 'forms', 'materials', 'light', 'motion', 'regions to check'].includes(n)) continue;
    else if (n.startsWith('a character')) { if (sheet) for (const m of b.matchAll(/^ {2}\*\*(\w+):\*\* (.*)$/gm)) out.push(`- **${m[1]}:** ${m[2]}`); }
    else out.push(b.trimEnd());
  }
  return `${head}${out.join('\n')}\n`;
}

const HELP = `new-project — copy the pixelcore engine and the first page of a deliverable into a new folder

  node scripts/new-project.mjs <dir> [--kind <kind>] [--size 640x360] [--force]

  <dir>            target folder (created; must be empty unless --force)
  --kind <k>       the deliverable: ${KINDS.join(', ')} (${Object.entries(ALIASES).map(([a, k]) => `${a} = ${k}`).join(', ')}).
                   main.js is then that kind's first page (assets/pages/: ${[...new Set(KINDS.map((k) => ROUTES[k].page))].join(', ')}; a film starts
                   from loop.js), DECISIONS.md opens with the kind and "Anchor: none", and a page that reads a plan
                   gets plan.json, the template plan at --size (one grey mass), so it runs at once: replace it with
                   yours. Without --kind: the starter, a side-view demo scene to take apart
  --size <s>       internal resolution: WxH (any size) or a preset:
${Object.entries(PRESETS).map(([k, v]) => `                     ${k.padEnd(11)} ${v[0]}x${v[1]}`).join('\n')}
                   (default 640x360)
  --force          write into a non-empty folder (existing files with the same names are overwritten)
  --no-engine      do not copy the engine (e.g. you keep one engine copy elsewhere)
  --assets <dir>   take engine/, starter/ and pages/ from this folder instead of the skill's assets/ (for custom templates)

Copies <skill>/assets/engine -> <dir>/engine and <skill>/assets/starter/* -> <dir>/ (index.html, main.js and
DECISIONS.md, the one-page decisions template; an existing DECISIONS.md is never overwritten, an existing plan.json
neither). The size is written into every starter line that carries the marker "${SIZE_MARKER}" (width: N /
height: N / NxN on that line); a page that reads plan.json takes its frame from the plan. A missing
starter is skipped with a warning (the engine is still copied). Prints the arguments for paprika3d's open tool.
Exit codes: 0 ok · 1 copy failed / nothing to copy · 2 bad arguments.
`;

/**
 * Parse --size: WxH or a preset name.
 * @param {string | undefined} s
 * @returns {[number, number]}
 */
export function parseProjectSize(s) {
  if (!s) return [640, 360];
  if (s in PRESETS) return /** @type {[number, number]} */ (PRESETS[/** @type {keyof typeof PRESETS} */ (s)]);
  const m = /^(\d+)\s*[xX]\s*(\d+)$/.exec(s.trim());
  if (!m) throw new UsageError(`--size expects WxH or one of ${Object.keys(PRESETS).join(', ')} (got "${s}")`);
  const w = Number(m[1]), h = Number(m[2]);
  if (w < 16 || h < 16 || w > 4096 || h > 4096) throw new UsageError('--size must be between 16 and 4096 px per side');
  return [w, h];
}

/**
 * Copy a tree (files only, skipping dot-files). Returns the number of files copied.
 * @param {string} src @param {string} dst @param {string[]} copied relative paths (pushed)
 * @param {string} relBase
 */
function copyTree(src, dst, copied, relBase) {
  let n = 0;
  fs.mkdirSync(dst, { recursive: true });
  for (const ent of fs.readdirSync(src, { withFileTypes: true })) {
    if (ent.name.startsWith('.')) continue;
    const s = path.join(src, ent.name), d = path.join(dst, ent.name);
    if (!relBase && KEEP_IF_PRESENT.has(ent.name) && fs.existsSync(d)) continue;
    if (ent.isDirectory()) n += copyTree(s, d, copied, path.posix.join(relBase, ent.name));
    else if (ent.isFile()) { fs.copyFileSync(s, d); copied.push(path.posix.join(relBase, ent.name)); n++; }
  }
  return n;
}

/**
 * Rewrite the size on marked lines of a text file. Returns the number of lines changed.
 * @param {string} file @param {number} w @param {number} h
 */
export function applySize(file, w, h) {
  const src = fs.readFileSync(file, 'utf8');
  let changed = 0;
  const out = src.split('\n').map((line) => {
    if (!line.includes(SIZE_MARKER)) return line;
    const next = line
      .replace(/(\bwidth\s*[:=]\s*)\d+/g, `$1${w}`)
      .replace(/(\bheight\s*[:=]\s*)\d+/g, `$1${h}`)
      .replace(/\b\d{2,4}x\d{2,4}\b/g, `${w}x${h}`);
    if (next !== line) changed++;
    return next;
  }).join('\n');
  if (changed) fs.writeFileSync(file, out);
  return changed;
}

/**
 * Create a project. Returns a report object; throws on fatal problems.
 * @param {{ dir: string, size?: [number, number], force?: boolean, engine?: boolean, assets?: string, kind?: string,
 *   plan?: any, log?: (s: string) => void }} o
 *   kind: one of KINDS: main.js is that kind's page and DECISIONS.md is written for it · plan: the plan a page that
 *   reads plan.json starts from (main() passes the template plan at this size)
 */
export function newProject(o) {
  const log = o.log ?? console.log;
  const assets = path.resolve(o.assets ?? path.join(SKILL_DIR, 'assets'));
  const [w, h] = o.size ?? [640, 360];
  const dir = path.resolve(o.dir);
  if (fs.existsSync(dir)) {
    if (!fs.statSync(dir).isDirectory()) throw new UsageError(`${o.dir} exists and is not a folder`);
    const items = fs.readdirSync(dir).filter((n) => !n.startsWith('.'));
    if (items.length && !o.force) throw new UsageError(`${o.dir} is not empty (${items.length} item(s)); use --force to write into it`);
  }
  const report = { dir, size: [w, h], engineFiles: 0, starterFiles: 0, sizeLines: 0, warnings: /** @type {string[]} */ ([]), copied: /** @type {string[]} */ ([]),
    kind: o.kind ?? '', page: '', plan: false };
  const page = o.kind ? path.join(assets, 'pages', ROUTES[/** @type {import('./lib/routes.mjs').Kind} */ (o.kind)].page) : '';
  if (page && !fs.existsSync(page)) throw new UsageError(`--kind ${o.kind}: no page at ${path.relative(process.cwd(), page) || page}`);
  const hadDecisions = fs.existsSync(path.join(dir, 'DECISIONS.md'));
  const engineSrc = path.join(assets, 'engine'), starterSrc = path.join(assets, 'starter');
  if (o.engine !== false) {
    if (fs.existsSync(engineSrc)) report.engineFiles = copyTree(engineSrc, path.join(dir, 'engine'), report.copied, 'engine');
    else report.warnings.push(`no engine at ${path.relative(process.cwd(), engineSrc) || engineSrc} - skipped`);
  }
  if (fs.existsSync(starterSrc)) {
    report.starterFiles = copyTree(starterSrc, dir, report.copied, '');
    let marked = false;
    if (page && o.kind) {
      fs.copyFileSync(page, path.join(dir, 'main.js'));
      if (!report.copied.includes('main.js')) { report.copied.push('main.js'); report.starterFiles++; }
      report.page = path.basename(page);
      const dec = path.join(dir, 'DECISIONS.md');
      if (!hadDecisions && fs.existsSync(dec)) fs.writeFileSync(dec, decisionsFor(fs.readFileSync(dec, 'utf8'), o.kind));
      if (PLAN_KINDS.includes(o.kind)) {
        // the page takes its frame from the plan: the plan carries the size
        marked = true;
        const pj = path.join(dir, 'plan.json');
        if (o.plan && !fs.existsSync(pj)) { fs.writeFileSync(pj, `${JSON.stringify(o.plan, null, 1)}\n`); report.plan = true; }
      }
    }
    for (const rel of report.copied) {
      if (rel.startsWith('engine/')) continue;
      if (!/\.(m?js|html|json|css)$/.test(rel)) continue;
      report.sizeLines += applySize(path.join(dir, rel), w, h);
      if (!marked && fs.readFileSync(path.join(dir, rel), 'utf8').includes(SIZE_MARKER)) marked = true;
    }
    if (!marked) report.warnings.push(`the starter has no "${SIZE_MARKER}" line: set the internal size (${w}x${h}) in your createApp/createRenderer call yourself`);
  } else {
    report.warnings.push('no starter template found - skipped (only the engine was copied); write index.html + main.js yourself');
  }
  if (!report.engineFiles && !report.starterFiles) throw new Error(`nothing was copied: ${assets} has no engine/ or starter/`);
  for (const wmsg of report.warnings) log(`new-project: WARNING ${wmsg}`);
  return report;
}

async function main() {
  const { pos, opt } = parseArgs(process.argv.slice(2), { bools: ['force', 'engine'], known: ['size', 'assets', 'kind'] });
  if (opt.help) { console.log(HELP); return 0; }
  if (!pos[0]) throw new UsageError('missing <dir>');
  const size = parseProjectSize(opt.size);
  const kind = opt.kind === undefined ? undefined : kindFor(opt.kind);
  if (opt.kind !== undefined && !kind) throw new UsageError(`--kind expects one of ${KINDS.join(', ')} (or ${Object.keys(ALIASES).join(', ')}); got "${opt.kind}"`);
  const plan = kind && PLAN_KINDS.includes(kind) ? starterPlan(size, kind) : undefined;
  const r = newProject({ dir: pos[0], size, force: !!opt.force, engine: opt.engine !== false, assets: opt.assets, kind: kind ?? undefined, plan });
  const rel0 = path.relative(process.cwd(), r.dir) || '.', rel = rel0.startsWith('..') ? r.dir : rel0;
  console.log(`new-project: OK ${rel} — engine ${r.engineFiles} file(s), starter ${r.starterFiles} file(s), internal ${size[0]}x${size[1]}${r.sizeLines ? ` (${r.sizeLines} size line(s) set)` : ''}`);
  if (kind) {
    console.log(`new-project: kind ${kind} — read: ref.mjs --route ${kind}; the page is main.js`);
    if (r.plan) console.log(`new-project: plan.json is the template plan (${kind === 'game' ? 'a level two frames wide: ground to walk on and one grey mass' : 'one grey mass'}): edit it for your scene using references/translate.md`);
  }
  console.log(`Next: call paprika3d open with ${JSON.stringify({ cwd: r.dir, url: 'index.html' })}, then look.`);
  return 0;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) runMain('new-project', main);
