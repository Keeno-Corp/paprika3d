// The parts of navcat (MIT, github.com/isaac-mason/navcat) navmesh.ts uses: fx/build.ts bundles this file minified into
// navmesh.js, under the readable navmesh.ts, so the bundle keeps only these and what they call.
export { DEFAULT_QUERY_FILTER, FindPathResultFlags, createFindNearestPolyResult, findNearestPoly, findPath, getNodeByRef } from "navcat";
export { floodFillNavMesh, generateSoloNavMesh } from "navcat/blocks";
