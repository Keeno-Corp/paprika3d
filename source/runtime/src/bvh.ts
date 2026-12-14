import { Mesh, type BufferGeometry } from "three";
import { acceleratedRaycast, disposeBoundsTree, MeshBVH } from "three-mesh-bvh";

/** Opt a static mesh in without changing other meshes or replacing a custom raycast. */
export function enableBvhRaycasting(mesh: Mesh): void {
  if (mesh.raycast !== Mesh.prototype.raycast && mesh.raycast !== acceleratedRaycast) {
    throw new Error("BVH raycasting requires a mesh with the default raycast.");
  }
  mesh.raycast = acceleratedRaycast;
}

/** Build or replace a tree for static triangles without changing their order or indices. */
export function buildMeshBvh(geometry: BufferGeometry): MeshBVH {
  const tree = new MeshBVH(geometry, { indirect: true });
  geometry.boundsTree = tree;
  return tree;
}

/** Drop the shared tree; opted-in meshes fall back to normal raycasting. */
export function disposeMeshBvh(geometry: BufferGeometry): void {
  disposeBoundsTree.call(geometry);
}
