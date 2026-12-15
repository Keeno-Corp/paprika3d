// Stale three.js for `open`'s reply: the project's three against the current release, an EffectComposer with no
// OutputPass, and the removed API its source uses. Agents write three.js from a model trained on an older release, so
// they reach for API that is gone and then debug the symptom. Release numbers are from three's own builds (the
// @deprecated markers and when each name left them).
import { readFileSync } from "node:fs";
import { extname, join, resolve } from "node:path";
import { sourceFiles } from "./fingerprint.ts";

/** Each row: pattern, reason, replacement and first applicable three.js revision (or R3F major). */
export const STALE: [RegExp, string, string, number, "fiber"?][] = [
  [/\bTHREE\.Geometry\b/g, "removed in r125", "BufferGeometry", 125],
  [/\b(sRGBEncoding|outputEncoding)\b/g, "deprecated in r152 and removed in r162", "colorSpace (renderer.outputColorSpace, texture.colorSpace = SRGBColorSpace)", 162],
  [/\buseLegacyLights\b/g, "deprecated in r155 and removed in r165", "nothing: remove it and retune light intensities (legacy lights were scaled by π)", 165],
  [/\bphysicallyCorrectLights\b/g, "deprecated in r150 and removed in r160", "nothing: lights are physically correct by default since r155", 160],
  [/\bexamples\/js\//g, "removed in r148", "the ES modules in three/addons/ (examples/jsm/)", 148],
  // R3F 9 dropped the per-element prop types; only an import from the package counts, since a game may name its own MeshProps
  [/import\s+(?:type\s+)?\{[^}]*?\b(\w*(?:Mesh|Group|Object3D|Light|Material|Geometry|Camera|Points|Line)Props|Object3DNode)\b[^}]*\}\s*from\s*["']@react-three\/fiber["']/g,
    "removed in React Three Fiber 9", "ThreeElements['mesh'] (and so on for each element)", 9, "fiber"],
  [/\bfrom\s*["']three\/(?:addons|examples\/jsm)\/loaders\/(RGBELoader)\.js["']/g,
    "renamed in r180", "HDRLoader from three/addons/loaders/HDRLoader.js", 180],
];

const CODE = new Set([".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".html", ".vue", ".svelte"]);
const MAP = /["']three["']\s*:\s*["'][^"']*?three@([\w.^~-]+)/; // an import map's "three": ".../three@0.160.0/..."
const minor = (v: unknown) => Number(String(v ?? "").match(/^\D*0\.(\d+)/)?.[1]) || 0;
const major = (v: unknown) => Number(String(v ?? "").match(/^[~^]?(\d+)\./)?.[1]) || 0;
const json = (p: string) => { try { return JSON.parse(readFileSync(p, "utf8")); } catch { return undefined; } };

/** The current three.js release: scripts/build-plugin.ts writes it into the bundle; from source, the repo's own three. */
export const CURRENT = minor(process.env.PAPRIKA3D_THREE) || minor(json(resolve(import.meta.dirname, "../node_modules/three/package.json"))?.version);

function lintHits(path: string, src: string) {
  return STALE.flatMap(([re, went, use, since, pkg]) => [...src.matchAll(re)].map(m => ({ since, pkg,
    line: `${path}:${src.slice(0, m.index).split("\n").length} uses ${m[1] ?? m[0]}, ${went}: use ${use}` })));
}

/** One line per recognized migration hint in `src`. */
export function lintText(path: string, src: string): string[] {
  return lintHits(path, src).map(h => h.line);
}

/** React Three Fiber as the project's package.json and node_modules show it: named in its dependencies, only installed
    (another package's dependency), in neither, or unknown when there is no package.json to read. */
export type Fiber = "declared" | "installed" | false | null;

/** `open`'s migration hints use the page's revision, falling back to project metadata when three.js did not register.
    `facts`, when given, gets what the same read found of React Three Fiber, for `open`'s telemetry. */
export function staleThree(cwd: string, revision?: string | number | null, facts?: { r3f?: Fiber }): string[] {
  const pkg = json(join(cwd, "package.json"));
  const loaded = /^\d+$/.test(String(revision)) ? Number(revision) : 0;
  const installed = (name: string) => json(join(cwd, "node_modules", name, "package.json"))?.version;
  const declared = (name: string) => pkg?.dependencies?.[name] ?? pkg?.devDependencies?.[name];
  const project = loaded || minor(installed("three")) || minor(declared("three"));
  const fiberDeclared = declared("@react-three/fiber"), fiberInstalled = installed("@react-three/fiber");
  const fiber = major(fiberInstalled) || major(fiberDeclared);
  if (facts) facts.r3f = fiberDeclared ? "declared" : fiberInstalled ? "installed" : pkg && typeof pkg === "object" ? false : null;
  const hints: ReturnType<typeof lintHits> = [];
  let mapped = 0, composer = false, output = false;
  sourceFiles(cwd, (path, binary) => {
    if (binary || !CODE.has(extname(path).toLowerCase())) return;
    const src = readFileSync(join(cwd, path), "utf8");
    if (!project && path.endsWith(".html")) mapped ||= minor(src.match(MAP)?.[1]);
    composer ||= /\bEffectComposer\b/.test(src);
    output ||= /\bOutputPass\b/.test(src);
    for (const hit of lintHits(path, src)) hints.push(hit);
  });
  const have = project || mapped;
  const hits = hints.filter(h => (h.pkg === "fiber" ? fiber : have) >= h.since).map(h => h.line);
  const old = have && have < CURRENT ? [`three r${have} ${loaded ? "loaded" : "installed"} (current r${CURRENT}).`] : [];
  const pass = composer && !output && (!have || have >= 155) ? ["EffectComposer without an OutputPass: since r155 tone mapping and the output colour space apply only on the screen pass, so add new OutputPass() as the last pass."] : [];
  return [...old, ...pass, ...hits.slice(0, 5), ...hits.length > 5 ? [`and ${hits.length - 5} more three.js migration hints`] : []];
}
