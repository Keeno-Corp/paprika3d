// trail: a ribbon left behind a moving object (a sword's swing, a projectile, a tail light), fading and narrowing from
// the object back over its last `length` samples. With `from` and `to` (two points in the object's own space: a blade's
// hilt and tip) it is the surface the edge sweeps; otherwise it is `width` wide, turned to face `camera` (flat in the
// x, z plane without one). It samples once per `update()`, so it is seeded by nothing and steps only when called. Its
// positions are world positions: add it to the scene, not to the object. A plain MeshBasicMaterial with vertex colours,
// so WebGLRenderer and WebGPURenderer draw it alike.
//   const swish = trail(sword, { from: [0, 0.2, 0], to: [0, 1.1, 0], color: 0x9fd8ff }); scene.add(swish);
//   const tracer = trail(bullet, { width: 0.08, camera, color: 0xffcc66 }); scene.add(tracer);
//   // each frame, after moving them: swish.update(); tracer.update();
import { AdditiveBlending, BufferAttribute, BufferGeometry, type Camera, Color, DoubleSide, Mesh, MeshBasicMaterial, NormalBlending, Vector3, type ColorRepresentation, type Object3D } from "three";

export type TrailOptions = {
  length?: number;  // samples kept, one per update()
  width?: number;   // world units at the head, without from / to
  color?: ColorRepresentation;
  opacity?: number; // at the head; the tail fades to 0
  additive?: boolean; // adds light (default) or draws over
  from?: [number, number, number]; to?: [number, number, number]; // an edge in the object's space, swept
  camera?: Camera;  // the ribbon faces it
};
const a = new Vector3(), b = new Vector3(), t = new Vector3(), s = new Vector3(), up = new Vector3(0, 1, 0);

export class Trail extends Mesh<BufferGeometry, MeshBasicMaterial> {
  /** Samples taken so far, up to `length`. */
  filled = 0;
  private h: Float32Array; // per sample: two edge points (from / to), or the centre twice
  constructor(readonly target: Object3D, readonly o: TrailOptions = {}) {
    const n = Math.max(2, Math.round(o.length ?? 24)), g = new BufferGeometry(), idx: number[] = [];
    for (let i = 0; i < n - 1; i++) idx.push(2 * i, 2 * i + 1, 2 * i + 2, 2 * i + 1, 2 * i + 3, 2 * i + 2);
    g.setIndex(idx);
    g.setAttribute("position", new BufferAttribute(new Float32Array(n * 6), 3));
    const c = new Color(o.color ?? 0xffffff), col = new Float32Array(n * 8), op = o.opacity ?? 1;
    for (let i = 0; i < n * 2; i++) col.set([c.r, c.g, c.b, op * (1 - (i >> 1) / (n - 1))], i * 4);
    g.setAttribute("color", new BufferAttribute(col, 4));
    g.setDrawRange(0, 0);
    super(g, new MeshBasicMaterial({ vertexColors: true, transparent: true, depthWrite: false, side: DoubleSide, blending: o.additive === false ? NormalBlending : AdditiveBlending }));
    this.frustumCulled = false;
    this.h = new Float32Array(n * 6);
  }

  /** Takes one sample of the object's place (after it moved this frame) and rebuilds the ribbon. */
  update() {
    const h = this.h, n = h.length / 6, x = this.geometry.attributes.position!.array as Float32Array, o = this.o;
    this.target.updateWorldMatrix(true, false);
    h.copyWithin(6, 0, (n - 1) * 6); // newest first
    if (o.from && o.to) { a.fromArray(o.from).applyMatrix4(this.target.matrixWorld); b.fromArray(o.to).applyMatrix4(this.target.matrixWorld); }
    else { this.target.getWorldPosition(a); b.copy(a); }
    a.toArray(h, 0); b.toArray(h, 3);
    this.filled = Math.min(n, this.filled + 1);
    for (let i = 0; i < this.filled; i++) {
      a.fromArray(h, i * 6); b.fromArray(h, i * 6 + 3);
      if (!(o.from && o.to)) { // a centre line: widen it across its direction, facing the camera (or up)
        t.fromArray(h, Math.max(0, i - 1) * 6).sub(b.fromArray(h, Math.min(this.filled - 1, i + 1) * 6));
        const view = o.camera ? s.copy(o.camera.getWorldPosition(s)).sub(a) : up;
        s.crossVectors(t, view).normalize().multiplyScalar((o.width ?? 0.2) / 2 * (1 - i / n));
        b.copy(a).sub(s); a.add(s);
      }
      a.toArray(x, i * 6); b.toArray(x, i * 6 + 3);
    }
    this.geometry.setDrawRange(0, Math.max(0, this.filled - 1) * 6);
    this.geometry.attributes.position!.needsUpdate = true;
    this.geometry.computeBoundingSphere();
  }
}

export const trail = (target: Object3D, o?: TrailOptions) => new Trail(target, o);
