// The package entry, built to dist/game-state.js. The physics engine is not in it: physics() loads dist/physics-worker.js.
// createStore, rewind and bridge stay internal; tests import them from their own files.
export { createState, list, matrices, type Shape, type State, type View, type List } from "./state.ts";
export { physics, trimesh, heightfield, type Physics, type Bodies, type BodyView, type Contact, type RayHandle, type MoveHandle, type Move, type JointOpts } from "./physics.ts";
export { loop, type Loop } from "./loop.ts";
export { headless, type HeadlessLoop } from "./headless.ts";
export { save, load } from "./save.ts";
