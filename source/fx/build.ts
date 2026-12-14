// Builds dist/fx.js, the one file games import for sound effects, canvas textures and particle bursts. The bare `three`
// import and `three/addons/...` (bake's GLTFExporter) stay external, so the game's own copy is used.
import { existsSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

/** The first line of a bundle `open` copies into the project: what it is and which plugin version wrote it (#65); `open`
    never writes over a newer one, so a dev build's bundles carry its X.Y.Z-dev.N. */
export const header = (name: string, version = JSON.parse(readFileSync(join(import.meta.dir, "../package.json"), "utf8")).version) =>
  `// ${name} ${version}, written by paprika3d's open tool: ship it with the page; each open rewrites it unless it is newer\n`;

/** Adds the files Bun resolved into a bundle (its metafile's inputs, which the build asked for with `metafile: !!into`)
    to `into`: scripts/build-plugin.ts checks that none of them is private, since the bundle's text names no module.
    Does nothing without `into`; throws when the bundler returned no list. */
export function noteInputs(r: { metafile?: unknown }, into?: Set<string>) {
  if (!into) return;
  const meta = (typeof r.metafile === "string" ? JSON.parse(r.metafile) : r.metafile) as { inputs?: Record<string, unknown> } | undefined;
  if (!meta?.inputs) throw new Error("the bundler returned no metafile, so what it bundled is not known");
  for (const path of Object.keys(meta.inputs)) into.add(path);
}

/** Code fx adapts from other projects, with its licence in third-party/: fx.js is copied into each game on its own, so
    it carries their notices itself (the bundler drops source comments), and THIRD_PARTY_NOTICES.md lists them too. */
export const ADAPTED = [
  { name: "WaterThreeJS", url: "https://github.com/achrefelouafi/WaterThreeJS", license: "MIT", file: "WaterThreeJS.LICENSE",
    what: "water(): the Gerstner spectrum and the fixed-point inversion of the sideways push" },
];
export const adaptedText = (a: (typeof ADAPTED)[number]) => readFileSync(join(import.meta.dir, "third-party", a.file), "utf8").trim();
const adaptedNotices = () => ADAPTED.map(a =>
  `/*! ${a.what} follow ${a.name} (${a.url}), under this licence:\n\n${adaptedText(a)}\n*/\n`).join("");

/** The fx bundle's text; `entry` builds one module alone (to measure what it adds); `version` is the plugin's, package.json's by default;
    `inputs` collects the files it was made from (noteInputs). */
export async function buildFx(entry = "index.ts", version?: string, inputs?: Set<string>): Promise<string> {
  const r = await Bun.build({
    entrypoints: [join(import.meta.dir, "src", entry)],
    format: "esm",
    target: "browser",
    metafile: !!inputs,
    // names and statements kept, so a session that reads fx.js finds `function picture(` and its options: the 2026-10-24
    // scene loops dug the signatures out of the minified bundle (22 KB minified, 36 KB as is)
    minify: false,
    plugins: [{ name: "bare-three", setup(b) { b.onResolve({ filter: /^three(\/.*)?$/ }, a => ({ path: a.path, external: true })); } }],
  });
  if (!r.success) throw new AggregateError(r.logs, "fx build failed");
  noteInputs(r, inputs);
  // unminified output starts each module with a `// <its path from the shell's folder>` line, which can name the build
  // machine's folders and changes with the folder the build ran in
  return header("@paprika3d/game-fx", version) + "// every export's signature and docs: fx.d.ts beside this file\n" + adaptedNotices()
    + (await r.outputs[0].text()).replace(/^\/\/ .*\.ts\n/gm, "");
}

/** The packages navmesh.js bundles (fx's dependencies and theirs), with the licence text each ships: navmesh.js is
    copied into each game on its own, so it carries them itself; THIRD_PARTY_NOTICES.md lists them from fx's dependencies. */
export function bundledPackages(): { name: string; version: string; license: string; url: string; text: string }[] {
  const out = new Map<string, { name: string; version: string; license: string; url: string; text: string }>();
  const find = (name: string, from: string): string => {
    for (let dir = from; ; dir = dirname(dir)) {
      const c = join(dir, "node_modules", name);
      if (existsSync(join(c, "package.json"))) return realpathSync(c); // Bun links each package to its store folder, beside its own dependencies
      if (dirname(dir) === dir) throw new Error(`fx build: ${name} is not installed (bun install)`);
    }
  };
  const visit = (name: string, from: string) => {
    const dir = find(name, from), json = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
    if (out.has(json.name)) return;
    const file = readdirSync(dir).find(f => /^licen[cs]e(\.(md|txt))?$/i.test(f));
    if (!file) throw new Error(`fx build: ${json.name} ships no licence file`);
    const url = String(json.repository?.url ?? json.repository ?? "").replace(/^git\+/, "").replace(/\.git$/, "");
    out.set(json.name, { name: json.name, version: json.version, license: json.license, url, text: readFileSync(join(dir, file), "utf8").trim() });
    for (const dep of Object.keys(json.dependencies ?? {})) visit(dep, dir);
  };
  for (const dep of Object.keys(JSON.parse(readFileSync(join(import.meta.dir, "package.json"), "utf8")).dependencies ?? {})) visit(dep, import.meta.dir);
  return [...out.values()];
}

/** navmesh.js, its own bundle beside fx.js (navcat adds ~90 KB that most games never use): navcat and mathcat minified
    into one function scope, then navmesh.ts unminified, so a session reading it finds `function navmesh(` and its options. */
export async function buildNavmesh(version?: string, inputs?: Set<string>): Promise<string> {
  const external = { name: "external", setup(b: Bun.PluginBuilder) { b.onResolve({ filter: /^three(\/.*)?$|\/navcat\.ts$/ }, a => ({ path: a.path, external: true })); } };
  const [vendor, wrapper] = await Promise.all([
    Bun.build({ entrypoints: [join(import.meta.dir, "src/navcat.ts")], format: "esm", target: "browser", minify: true, metafile: !!inputs }),
    Bun.build({ entrypoints: [join(import.meta.dir, "src/navmesh.ts")], format: "esm", target: "browser", minify: false, plugins: [external], metafile: !!inputs }),
  ]);
  for (const r of [vendor, wrapper]) { if (!r.success) throw new AggregateError(r.logs, "navmesh build failed"); noteInputs(r, inputs); }
  // the vendor bundle's one export clause becomes the scope's return value, and the wrapper's import of it a const
  const code = await vendor.outputs[0]!.text(), ex = code.match(/export\s*\{([^}]*)\};?\s*$/);
  if (!ex || /\bimport\b[^(]/.test(code.slice(0, 200))) throw new Error("navmesh build: navcat's bundle did not end in one export clause");
  const spec = (s: string) => s.trim().split(/\s+as\s+/);
  const returned = ex[1]!.split(",").map(s => { const [local, name = local] = spec(s); return `${name}: ${local}`; }).join(", ");
  const scoped = `const navcat = (() => {\n${code.slice(0, ex.index).trim()}\nreturn { ${returned} };\n})();\n`;
  let text = (await wrapper.outputs[0]!.text()).replace(/^\/\/ .*\.ts\n/gm, "");
  const imp = /import\s*\{([^}]*)\}\s*from\s*"[^"]*navcat\.ts";\n?/;
  if (!imp.test(text)) throw new Error("navmesh build: navmesh.ts no longer imports ./navcat.ts");
  text = text.replace(imp, (_, names: string) => {
    // after the three import: imports stay first, and the minified scope sits between them and the readable code
    return `const { ${names.split(",").map(s => s.trim()).filter(Boolean).map(s => { const [a, b = a] = spec(s); return a === b ? a : `${a}: ${b}`; }).join(", ")} } = navcat;\n`;
  });
  const firstCode = text.search(/^(?!import\b).+$/m);
  text = text.slice(0, firstCode) + scoped + text.slice(firstCode);
  const notices = bundledPackages().map(p => `/*! ${p.name} ${p.version} (${p.license}, ${p.url}) is bundled below, minified, under this licence:\n\n${p.text}\n*/\n`).join("");
  return header("@paprika3d/game-fx", version)
    + `// navmesh.js: navmesh(), a walkable mesh baked from a level's meshes and paths across it. import { navmesh } from "./navmesh.js";\n`
    + `// docs: the threejs-game skill's references/fx.md, ## navmesh; navmesh() itself is readable at the end of this file.\n`
    + `// navcat calls performance.now() only to time its bake steps for its own logs: no mesh or path depends on it.\n`
    + notices + text;
}

/** fx.d.ts, `open`'s copy beside fx.js: every export's signature with its doc comment, options and returned members
 *  included. The bundler drops all 77 of fx's doc comments, so sessions dug signatures out of fx.js (the 2026-10-24 scene
 *  loops: camera maps built by hand with `picture()` unused). One file: tsc's per-module declarations joined, the local
 *  imports dropped and the three imports merged; an editor reads it for `./fx.js`, and test/fx-types.test.ts typechecks it. */
export function buildFxTypes(version?: string): string {
  const out = mkdtempSync(join(tmpdir(), "fx-dts-")), tsc = join(import.meta.dir, "..", "node_modules", ".bin", "tsc");
  try {
    const r = spawnSync(tsc, [join(import.meta.dir, "src", "index.ts"), "--ignoreConfig", "--declaration", "--emitDeclarationOnly", "--outDir", out, "--skipLibCheck",
      "--target", "esnext", "--module", "esnext", "--moduleResolution", "bundler", "--allowImportingTsExtensions", "--rewriteRelativeImportExtensions", "--types", ""], { encoding: "utf8" });
    const modules = [...readFileSync(join(out, "index.d.ts"), "utf8").matchAll(/from "\.\/(\w+)\.ts"/g)].map(m => m[1]!);
    if (!modules.length) throw new Error(`fx types: tsc wrote no index.d.ts\n${r.stdout}${r.stderr}`);
    const named = new Map<string, boolean>(); let star = false; // a name's value import wins over its type-only one
    const bodies = modules.map(m => {
      const text = readFileSync(join(out, `${m}.d.ts`), "utf8");
      for (const imp of text.matchAll(/^import (type )?(\* as THREE|\{([^}]*)\}) from "three";$/gm)) {
        if (imp[2] === "* as THREE") { star = true; continue; }
        for (const spec of imp[3]!.split(",").map(x => x.trim()).filter(Boolean)) {
          const type = !!imp[1] || spec.startsWith("type "), name = spec.replace(/^type /, "");
          named.set(name, (named.get(name) ?? true) && type);
        }
      }
      return `// ${m}.ts\n` + text.replace(/^import .* from "(three|\.\/\w+\.ts)";\n/gm, "").replace(/^export \{\};\n?/gm, "").trim();
    });
    const imports = [star ? `import * as THREE from "three";` : "", named.size ? `import { ${[...named].map(([n, t]) => t ? `type ${n}` : n).join(", ")} } from "three";` : ""].filter(Boolean);
    // the editor's types for fx.js beside it, and a reference a session can read: each export with its doc comment
    return header("@paprika3d/game-fx", version) + [...imports, ...bodies].join("\n\n") + "\n";
  } finally { rmSync(out, { recursive: true, force: true }); }
}

if (import.meta.main) {
  await Bun.write(join(import.meta.dir, "dist/fx.js"), await buildFx()); await Bun.write(join(import.meta.dir, "dist/fx.d.ts"), buildFxTypes());
  await Bun.write(join(import.meta.dir, "dist/navmesh.js"), await buildNavmesh());
}
