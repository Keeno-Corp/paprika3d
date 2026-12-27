// Builds dist/game-state.js (the store, bridge, save, rewind and the physics client) with only the bare `three` import
// external, as runtime/build.ts does, and dist/physics-worker.js with the engine bundled. The client loads the worker
// as `new URL("./physics-worker.js", import.meta.url)`, so the two files must sit side by side.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { noteInputs } from "../fx/build.ts";

const RAPIER_WASM_CALL = /yield ([A-Za-z0-9_$]+)\(\{module_or_path:([A-Za-z0-9_$]+)\.toByteArray\("([A-Za-z0-9+/=]{100000,})"\)\.buffer\}\)/;

const plugins: Bun.BunPlugin[] = [
  { name: "bare-three", setup(b) { b.onResolve({ filter: /^three$/ }, () => ({ path: "three", external: true })); } },
  {
    // rapier3d-deterministic-compat embeds its 3.0 MB WASM as 4.14 MB of uncompressed base64. Gzip it at build time
    // (to ~1.17 MB / ~1.56 MB base64) and inflate with DecompressionStream at init(), matching geo/build.ts.
    name: "rapier-gzip-wasm",
    setup(b) {
      b.onLoad({ filter: /@dimforge[\\/]rapier3d-deterministic-compat[\\/]dist[\\/]rapier\.mjs$/ }, ({ path }) => {
        const js = readFileSync(path, "utf8");
        const m = RAPIER_WASM_CALL.exec(js);
        if (!m) throw new Error("state build: rapier.mjs no longer matches embedded WASM pattern; update state/build.ts");
        const [, initFn, b64Helper, rawB64] = m;
        const gzB64 = Buffer.from(Bun.gzipSync(Buffer.from(rawB64!, "base64"), { level: 9 })).toString("base64");
        const inflated = `yield ${initFn}({module_or_path:yield new Response(new Blob([${b64Helper}.toByteArray(${JSON.stringify(gzB64)})]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer()})`;
        return { loader: "js", contents: js.slice(0, m.index) + inflated + js.slice(m.index + m[0].length) };
      });
    },
  },
];

/** The two bundles' text, by output file name; `inputs` collects the files they were made from (noteInputs). */
export async function buildState(inputs?: Set<string>): Promise<Record<"game-state.js" | "physics-worker.js", string>> {
  const one = async (entry: string) => {
    const r = await Bun.build({ entrypoints: [join(import.meta.dir, "src", entry)], format: "esm", minify: true, plugins, metafile: !!inputs });
    if (!r.success) throw new AggregateError(r.logs, `store build failed: ${entry}`);
    noteInputs(r, inputs);
    return r.outputs[0].text();
  };
  return { "game-state.js": await one("index.ts"), "physics-worker.js": await one("physics-worker.ts") };
}

if (import.meta.main) for (const [name, js] of Object.entries(await buildState())) await Bun.write(join(import.meta.dir, "dist", name), js);
