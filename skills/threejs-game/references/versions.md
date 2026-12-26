# Match three.js, React and React Three Fiber versions

Read the lockfile and installed dependency tree (`npm ls three react react-dom @react-three/fiber @react-three/drei`, or the equivalent for your package manager). Use the three.js revision reported by the page or `open` when it disagrees with the manifest. Check for duplicate three.js copies before fixing a render or type issue.

| React / React DOM | React Three Fiber | Drei |
| --- | --- | --- |
| React 18 | Fiber 8 | Drei 9 |
| React 19 | Fiber 9 | Drei 10 |

On an existing app, keep its working versions unless the task is a migration. For a new React app, check exact peer ranges for all three packages and align React with React DOM. On Dec 21, 2026 npm listed three.js 0.187.0, Fiber 9.8.2 and Drei 10.7.9. Fiber 9.8.2 declares React and React DOM `>=19 <19.4` and three.js `>=0.156`; Drei 10.7.9 requires Fiber 9, React 19 and three.js `>=0.159`. Confirm before installing: `npm view @react-three/fiber peerDependencies` and `npm view @react-three/drei peerDependencies`. Pin the chosen versions in the project lockfile, not from this snapshot.

- Use the three.js manual and addons from the installed revision. Check the [migration guide](https://github.com/mrdoob/three.js/wiki/Migration-Guide) before replacing a removed API. For example, switch from `RGBELoader` to `HDRLoader` starting at r180, not on older releases.
- In Fiber 9, import `ThreeElements` and use `ThreeElements["mesh"]` rather than importing the old `MeshProps` type from Fiber 8. See the [Fiber 9 upgrade guide](https://r3f.docs.pmnd.rs/tutorials/v9-migration-guide).
- Do not swap WebGL for WebGPU to fix missing assets. If the project actually targets WebGPU, use the `three/webgpu` build, TSL for custom shading, and asynchronous renderer initialization. In Fiber 9, an async Canvas `gl` factory can return an initialized renderer; verify addons and postprocessing against that renderer.
