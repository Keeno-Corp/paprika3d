// navmesh: where an agent can walk in a level, baked from the level's own meshes, and the paths across it. Games with
// enemies that chase the player hand-rolled grid A* over a picture of the level (or walked them through walls). The bake
// and the queries are navcat's (github.com/isaac-mason/navcat, MIT, a Recast/Detour port in pure JS); this file is the
// three.js side: meshes in world space in, Vector3 waypoints out, a debug mesh, and a follower that walks a path.
//   const nav = navmesh(level, { agentRadius: 0.4 });
//   const chase = nav.follow(enemy, { speed: 3 });
//   loop: chase.to(player.position); chase.update(dt);
// Not in fx.js: navcat adds about 90 KB, so it is its own bundle, navmesh.js, which `open` writes beside fx.js and a game
// imports only when it needs paths. navcat times its bake steps with performance.now() for its own logs; nothing it
// returns depends on them, so the same meshes and options always give the same navmesh and the same paths.
import { BufferGeometry, Float32BufferAttribute, Matrix4, Mesh, MeshBasicMaterial, Vector3, type Object3D } from "three";
import type { NavMesh } from "navcat";
import { DEFAULT_QUERY_FILTER, FindPathResultFlags, createFindNearestPolyResult, findNearestPoly, findPath, floodFillNavMesh, generateSoloNavMesh, getNodeByRef } from "./navcat.ts";

export type NavmeshOptions = {
  agentRadius?: number;  // metres the agent keeps from walls and edges, 0.3 by default
  agentHeight?: number;  // metres of headroom it needs, 1.8 by default
  maxClimb?: number;     // metres of step or ledge it walks up and down, 0.4 by default
  maxSlope?: number;     // degrees of slope it walks up, 45 by default
  cellSize?: number;     // metres per voxel across: finer is slower and more exact; agentRadius / 2 by default
  cellHeight?: number;   // metres per voxel up; by default the largest that divides maxClimb and is at most cellSize
  minRegion?: number;    // square metres: walkable patches smaller than this are dropped, 0.25 by default
  /** Points on the ground agents start from (the player's spawn): only the walkable mesh joined to them is kept. The bake
      sees surfaces, not solids, so the inside of a closed mesh taller than agentHeight (a 3 m wall's) is walkable to it,
      an island a nearby point can snap into; `keep` drops it, and rooftops nothing reaches. */
  keep?: Point | Point[];
  /** Which meshes under the objects given count as ground and obstacles; every Mesh by default, hidden ones included (an
      invisible collision proxy counts), the debug mesh `helper()` made aside. */
  filter?: (mesh: Mesh) => boolean;
};

type Point = { x: number; y: number; z: number };

export type Follower = {
  /** Heads for `target` from where the object stands; false (and stopped) when no path reaches it. Cheap enough per frame. */
  to(target: Point): boolean;
  /** Moves the object `dt` seconds along its path; false once it has arrived or has no path. */
  update(dt: number): boolean;
  stop(): void;
  /** The waypoints still ahead, the next one first. */
  readonly path: Vector3[];
  speed: number;
};

export type Navmesh = {
  /** Waypoints from `from` to `to` along the mesh, both ends snapped onto it, or [] when no walkable route joins them
      (another island, a ledge too high) or either end is more than `reach` metres from the mesh. */
  path(from: Point, to: Point, reach?: number): Vector3[];
  /** The closest point on the mesh within `reach` metres of `point` (each axis), or null when none is. */
  nearest(point: Point, reach?: number): Vector3 | null;
  /** A mesh of the walkable surface, each polygon its own shade, lifted 2 cm off the ground; add it to the scene to see it. */
  helper(opacity?: number): Mesh;
  /** Walks `object` along paths at `speed` metres per second, keeping it `height` metres above the mesh (0 for feet at
      the origin); with `face` (the default) it turns its +z to where it walks. */
  follow(object: Object3D, options?: { speed?: number; height?: number; face?: boolean }): Follower;
  /** Polygons in the mesh, 0 when nothing was walkable. */
  readonly polys: number;
  /** navcat's NavMesh, for its other queries (raycast, findRandomPoint, off-mesh links). */
  readonly navMesh: NavMesh;
  readonly options: Required<Omit<NavmeshOptions, "filter" | "keep">>;
};

const HELPER = "fxNavmeshHelper";

/** The triangles of `input` in world space: every Mesh under the objects (instances expanded), or a geometry as is. */
function gather(input: Object3D | Object3D[] | BufferGeometry, filter?: (m: Mesh) => boolean) {
  const positions: number[] = [], indices: number[] = [], v = new Vector3(), m = new Matrix4();
  const add = (g: BufferGeometry, world?: Matrix4) => {
    const pos = g.getAttribute("position"), idx = g.getIndex(), base = positions.length / 3;
    if (!pos) return;
    for (let i = 0; i < pos.count; i++) { v.fromBufferAttribute(pos, i); if (world) v.applyMatrix4(world); positions.push(v.x, v.y, v.z); }
    if (idx) for (let i = 0; i < idx.count; i++) indices.push(base + idx.getX(i));
    else for (let i = 0; i + 2 < pos.count; i += 3) indices.push(base + i, base + i + 1, base + i + 2);
  };
  if ((input as BufferGeometry).isBufferGeometry) add(input as BufferGeometry);
  else for (const root of Array.isArray(input) ? input : [input as Object3D]) {
    root.updateWorldMatrix(true, true);
    root.traverse(o => {
      const mesh = o as Mesh & { isInstancedMesh?: boolean; count?: number; getMatrixAt?(i: number, m: Matrix4): void };
      if (!mesh.isMesh || mesh.userData[HELPER] || (filter && !filter(mesh))) return;
      if (mesh.isInstancedMesh) for (let i = 0; i < mesh.count!; i++) { mesh.getMatrixAt!(i, m); add(mesh.geometry, m.premultiply(mesh.matrixWorld)); }
      else add(mesh.geometry, mesh.matrixWorld);
    });
  }
  return { positions: new Float32Array(positions), indices: new Uint32Array(indices) };
}

/** Bakes the walkable surface of the meshes under `level` (world transforms applied) for an agent of the given size;
    see the file's header. Bake once after the level is built, again when it changes; a 40 x 40 m level takes tens of ms. */
export function navmesh(level: Object3D | Object3D[] | BufferGeometry, options: NavmeshOptions = {}): Navmesh {
  const agentRadius = options.agentRadius ?? 0.3, agentHeight = options.agentHeight ?? 1.8, maxClimb = options.maxClimb ?? 0.4;
  const maxSlope = options.maxSlope ?? 45, cellSize = options.cellSize ?? agentRadius / 2;
  const cellHeight = options.cellHeight ?? (maxClimb > 0 ? maxClimb / Math.ceil(maxClimb / cellSize - 1e-9) : cellSize);
  const minRegion = options.minRegion ?? 0.25;
  const up = (metres: number, size: number) => Math.max(0, Math.ceil(metres / size - 1e-6)); // voxels covering `metres`
  const { positions, indices } = gather(level, options.filter);
  const { navMesh } = generateSoloNavMesh({ positions, indices }, {
    cellSize, cellHeight,
    walkableRadiusWorld: agentRadius, walkableRadiusVoxels: up(agentRadius, cellSize),
    walkableClimbWorld: maxClimb, walkableClimbVoxels: Math.floor(maxClimb / cellHeight + 1e-6),
    walkableHeightWorld: agentHeight, walkableHeightVoxels: up(agentHeight, cellHeight),
    walkableSlopeAngleDegrees: maxSlope, borderSize: 0,
    minRegionArea: Math.round(minRegion / (cellSize * cellSize)), mergeRegionArea: Math.round(4 * minRegion / (cellSize * cellSize)),
    maxSimplificationError: 1.3, maxEdgeLength: 12, maxVerticesPerPoly: 5,
    detailSampleDistance: cellSize * 6, detailSampleMaxError: cellHeight,
  });
  const tiles = Object.values(navMesh.tiles);
  const extents = (reach: number): [number, number, number] => [reach, Math.max(reach, agentHeight), reach];
  const near = createFindNearestPolyResult();
  if (options.keep) {
    const seeds = [options.keep].flat().flatMap(p => {
      findNearestPoly(near, navMesh, [p.x, p.y, p.z], extents(Math.max(1, 2 * agentRadius)), DEFAULT_QUERY_FILTER);
      return near.success ? [near.nodeRef] : [];
    });
    // flags 0 fails every query's filter: the polygon stays in the tile but no path, nearest or helper uses it
    for (const ref of floodFillNavMesh(navMesh, seeds).unreachable) getNodeByRef(navMesh, ref).flags = 0;
  }
  const used = (t: (typeof tiles)[number], i: number) => navMesh.nodes[t.polyNodes[i]!]!.flags !== 0;
  const polys = tiles.reduce((n, t) => n + t.polys.filter((_, i) => used(t, i)).length, 0);

  const path = (from: Point, to: Point, reach = Math.max(1, 2 * agentRadius)): Vector3[] => {
    if (!polys) return [];
    const r = findPath(navMesh, [from.x, from.y, from.z], [to.x, to.y, to.z], extents(reach), DEFAULT_QUERY_FILTER);
    if (!r.success || r.flags & FindPathResultFlags.PARTIAL_PATH) return [];
    return r.path.map(p => new Vector3(p.position[0], p.position[1], p.position[2]));
  };

  const nearest = (point: Point, reach = Math.max(1, 2 * agentRadius)): Vector3 | null => {
    if (!polys) return null;
    findNearestPoly(near, navMesh, [point.x, point.y, point.z], extents(reach), DEFAULT_QUERY_FILTER);
    return near.success ? new Vector3(near.position[0], near.position[1], near.position[2]) : null;
  };

  const helper = (opacity = 0.55): Mesh => {
    const pos: number[] = [], col: number[] = [];
    let n = 0;
    for (const t of tiles) t.polys.forEach((poly, i) => {
      const d = t.detailMeshes[i];
      if (!d || !used(t, i)) return;
      // a shade per polygon from its index (golden-ratio hues): neighbours differ, and the same mesh draws the same
      const h = (n++ * 0.618034) % 1, s = 0.55, l = 0.5, k = (x: number) => (x + h * 12) % 12;
      const c = [0, 8, 4].map(o => l - s * Math.min(l, 1 - l) * Math.max(-1, Math.min(k(o) - 3, 9 - k(o), 1)));
      for (let j = 0; j < d.trianglesCount; j++) for (let q = 0; q < 3; q++) {
        const vi = t.detailTriangles[(d.trianglesBase + j) * 4 + q]!;
        const src = vi < poly.vertices.length ? t.vertices : t.detailVertices;
        const at = vi < poly.vertices.length ? poly.vertices[vi]! * 3 : (d.verticesBase + vi - poly.vertices.length) * 3;
        pos.push(src[at]!, src[at + 1]! + 0.02, src[at + 2]!); col.push(c[0]!, c[1]!, c[2]!);
      }
    });
    const g = new BufferGeometry();
    g.setAttribute("position", new Float32BufferAttribute(pos, 3));
    g.setAttribute("color", new Float32BufferAttribute(col, 3));
    g.computeBoundingSphere();
    const mesh = new Mesh(g, new MeshBasicMaterial({ vertexColors: true, transparent: opacity < 1, opacity, depthWrite: opacity >= 1 }));
    mesh.name = "navmesh"; mesh.userData[HELPER] = true; mesh.renderOrder = 1;
    return mesh;
  };

  const follow: Navmesh["follow"] = (object, o = {}) => {
    const height = o.height ?? 0, face = o.face ?? true;
    let ahead: Vector3[] = [];
    const f: Follower = {
      speed: o.speed ?? 3,
      get path() { return ahead; },
      to(target) {
        const p = path({ x: object.position.x, y: object.position.y - height, z: object.position.z }, target);
        ahead = p.slice(1);
        return p.length > 0;
      },
      update(dt) {
        let step = f.speed * dt;
        const at = object.position;
        while (ahead.length && step > 0) {
          const next = ahead[0]!, dx = next.x - at.x, dy = next.y + height - at.y, dz = next.z - at.z, d = Math.hypot(dx, dz);
          if (face && d > 1e-6) object.rotation.y = Math.atan2(dx, dz);
          if (d <= step) { at.set(next.x, next.y + height, next.z); ahead.shift(); step -= d; continue; }
          const k = step / d;
          at.set(at.x + dx * k, at.y + dy * k, at.z + dz * k);
          step = 0;
        }
        return ahead.length > 0;
      },
      stop() { ahead = []; },
    };
    return f;
  };

  return { path, nearest, helper, follow, polys, navMesh, options: { agentRadius, agentHeight, maxClimb, maxSlope, cellSize, cellHeight, minRegion } };
}
