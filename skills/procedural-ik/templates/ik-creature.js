// Zero-rig procedural IK creature locomotion and articulation for Three.js.
// Ported from majidmanzarpour/threejs-procedural-spider (MIT, commit 763f814).
// Features analytic and decomposed 2-bone / 3-bone leg IK, Cruse-rule wave/tripod
// gait coordination, terrain and collider foothold probing, springy body
// pitch/roll suspension, articulated pedicel waist flex, and Verlet antennae.
import * as THREE from 'three';

export const Y_UP = new THREE.Vector3(0, 1, 0);
export const DOWN = new THREE.Vector3(0, -1, 0);
export const TAU = Math.PI * 2;

export const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
export const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
export const frac = (v) => v - Math.floor(v);
export const lerp = (a, b, t) => a + (b - a) * t;
export const smooth = (t) => t * t * (3 - 2 * t);
export function wrapPi(a) {
  while (a > Math.PI) a -= TAU;
  while (a < -Math.PI) a += TAU;
  return a;
}

const _crossTmp = new THREE.Vector3();
export function signedAngle(a, b, axis) {
  const c = clamp(a.dot(b), -1, 1);
  let ang = Math.acos(c);
  if (_crossTmp.crossVectors(a, b).dot(axis) < 0) ang = -ang;
  return ang;
}

/**
 * Second-order spring (t3ssel8r formulation): natural frequency f (Hz),
 * damping ratio z, initial response r. Semi-implicit Euler with stability guard.
 */
export class SecondOrderSpring {
  constructor(f, z, r, x0 = 0) {
    const w = TAU * f;
    this.k1 = z / (Math.PI * f);
    this.k2 = 1 / (w * w);
    this.k3 = (r * z) / w;
    this.xp = x0;
    this.y = x0;
    this.yd = 0;
  }
  reset(x0 = 0) {
    this.xp = x0;
    this.y = x0;
    this.yd = 0;
  }
  step(dt, x) {
    const h = Math.max(dt, 1e-5);
    const xd = (x - this.xp) / h;
    this.xp = x;
    const k2 = Math.max(this.k2, h * h * 0.5 + h * this.k1 * 0.5, h * this.k1);
    this.y += h * this.yd;
    this.yd += (h * (x + this.k3 * xd - this.y - this.k1 * this.yd)) / k2;
    return this.y;
  }
}

/* ============================================================================
   ANALYTIC & DECOMPOSED 2-BONE / 3-BONE LEG IK SOLVERS
   ============================================================================ */

const _t = new THREE.Vector3();
const _d = new THREE.Vector3();
const _bend = new THREE.Vector3();

/** Classic cosine-law analytic 2-bone IK: returns knee position bending toward poleDir. */
export function twoBoneKnee(root, target, l1, l2, poleDir, out = new THREE.Vector3()) {
  _t.subVectors(target, root);
  const dist = clamp(_t.length(), 1e-3, l1 + l2 - 1e-3);
  _d.copy(_t).normalize();
  _bend.copy(poleDir).addScaledVector(_d, -poleDir.dot(_d));
  if (_bend.lengthSq() < 1e-6) _bend.set(0, 1, 0).addScaledVector(_d, -_d.y);
  if (_bend.lengthSq() < 1e-6) _bend.set(1, 0, 0);
  _bend.normalize();
  const cosA = clamp((l1 * l1 + dist * dist - l2 * l2) / (2 * l1 * dist), -1, 1);
  const a = Math.acos(cosA);
  out.copy(root).addScaledVector(_d, Math.cos(a) * l1).addScaledVector(_bend, Math.sin(a) * l1);
  return out;
}

const _dt2 = new THREE.Vector3();
const _dir2 = new THREE.Vector3();
const _a0 = new THREE.Vector3();
const _b0 = new THREE.Vector3();
const _kn0 = new THREE.Vector3();
const _qd = new THREE.Quaternion();

/**
 * Decomposed length-then-aim 2-bone IK (after Kiaran Ritchie).
 * (1) Poses the bent chain along the limb's canonical restAxis to match |root -> target|.
 * (2) Rotates the posed chain about the hip with one fromTo(restAxis, targetDir) quaternion.
 */
export function twoBoneKneeDecomposed(root, target, l1, l2, poleDir, restAxis, out = new THREE.Vector3()) {
  _dt2.subVectors(target, root);
  const dist = clamp(_dt2.length(), 1e-3, l1 + l2 - 1e-3);
  _dir2.copy(_dt2).normalize();
  _a0.copy(restAxis);
  if (_a0.lengthSq() < 1e-8) _a0.copy(_dir2);
  else _a0.normalize();
  _b0.copy(poleDir).addScaledVector(_a0, -poleDir.dot(_a0));
  if (_b0.lengthSq() < 1e-6) {
    _b0.set(0, 1, 0).addScaledVector(_a0, -_a0.y);
    if (_b0.lengthSq() < 1e-6) _b0.set(1, 0, 0);
  }
  _b0.normalize();
  const cosA = clamp((l1 * l1 + dist * dist - l2 * l2) / (2 * l1 * dist), -1, 1);
  const a = Math.acos(cosA);
  _kn0.copy(root).addScaledVector(_a0, Math.cos(a) * l1).addScaledVector(_b0, Math.sin(a) * l1);
  _qd.setFromUnitVectors(_a0, _dir2);
  out.copy(_kn0).sub(root).applyQuaternion(_qd).add(root);
  return out;
}

const _ov = new THREE.Vector3();
/** Orient a unit Y-aligned limb mesh to span point a -> point b with given radius. */
export function orientLimb(mesh, a, b, radius) {
  _ov.subVectors(b, a);
  const len = _ov.length() || 1e-3;
  mesh.position.copy(a).add(b).multiplyScalar(0.5);
  mesh.scale.set(radius, len, radius);
  mesh.quaternion.setFromUnitVectors(Y_UP, _ov.multiplyScalar(1 / len));
}

/* ============================================================================
   SURFACE & COLLIDER QUERIES (HEIGHTFIELD + ANALYTIC SPHERES/BOXES OR MESHES)
   ============================================================================ */

export class SurfaceWorld {
  constructor({ heightAt, normalAt, bounds = 60, meshes = [] } = {}) {
    this.heightAt = heightAt || (() => 0);
    this.normalAt = normalAt || ((x, z) => {
      const e = 0.25;
      const hx = this.heightAt(x + e, z) - this.heightAt(x - e, z);
      const hz = this.heightAt(x, z + e) - this.heightAt(x, z - e);
      return new THREE.Vector3(-hx / (2 * e), 1, -hz / (2 * e)).normalize();
    });
    this.bounds = bounds;
    this.colliders = [];
    this.meshes = meshes;
    this._raycaster = new THREE.Raycaster();
  }

  addSphere(center, radius) {
    this.colliders.push({ kind: 'sphere', c: center.clone(), r: radius, br: radius });
  }

  addBox(center, halfExtents, quaternion = new THREE.Quaternion()) {
    const q = quaternion.clone();
    this.colliders.push({
      kind: 'box',
      p: center.clone(),
      h: halfExtents.clone(),
      q,
      iq: q.clone().invert(),
      br: halfExtents.length(),
    });
  }

  clearColliders() {
    this.colliders.length = 0;
  }

  raySphere(o, d, s, maxD) {
    const oc = o.clone().sub(s.c);
    const b = oc.dot(d);
    const c = oc.dot(oc) - s.r * s.r;
    const disc = b * b - c;
    if (disc < 0) return null;
    const sq = Math.sqrt(disc);
    let t = -b - sq;
    if (t < 0) t = -b + sq;
    if (t < 0 || t > maxD) return null;
    const pt = o.clone().addScaledVector(d, t);
    return { t, n: pt.clone().sub(s.c).normalize(), point: pt };
  }

  rayBox(o, d, bx, maxD) {
    const lo = o.clone().sub(bx.p).applyQuaternion(bx.iq);
    const ld = d.clone().applyQuaternion(bx.iq);
    const loA = [lo.x, lo.y, lo.z];
    const ldA = [ld.x, ld.y, ld.z];
    const lh = [bx.h.x, bx.h.y, bx.h.z];
    let tmin = -Infinity;
    let tmax = Infinity;
    let na = 0;
    let ns = 1;
    for (let i = 0; i < 3; i++) {
      if (Math.abs(ldA[i]) < 1e-8) {
        if (loA[i] < -lh[i] || loA[i] > lh[i]) return null;
      } else {
        let t1 = (-lh[i] - loA[i]) / ldA[i];
        let t2 = (lh[i] - loA[i]) / ldA[i];
        if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
        if (t1 > tmin) { tmin = t1; na = i; ns = ldA[i] < 0 ? 1 : -1; }
        if (t2 < tmax) tmax = t2;
        if (tmin > tmax) return null;
      }
    }
    let t = tmin;
    if (t < 0) t = tmax;
    if (t < 0 || t > maxD) return null;
    const nl = [0, 0, 0];
    nl[na] = ns;
    const nrm = new THREE.Vector3(nl[0], nl[1], nl[2]).applyQuaternion(bx.q).normalize();
    return { t, n: nrm, point: o.clone().addScaledVector(d, t) };
  }

  clearance(p, c) {
    if (c.kind === 'sphere') {
      const v = p.clone().sub(c.c);
      const l = v.length() || 1e-6;
      return { d: l - c.r, n: v.multiplyScalar(1 / l) };
    }
    const lp = p.clone().sub(c.p).applyQuaternion(c.iq);
    const inside = Math.abs(lp.x) < c.h.x && Math.abs(lp.y) < c.h.y && Math.abs(lp.z) < c.h.z;
    if (inside) {
      const dx = c.h.x - Math.abs(lp.x);
      const dy = c.h.y - Math.abs(lp.y);
      const dz = c.h.z - Math.abs(lp.z);
      let nl;
      let pen;
      if (dx <= dy && dx <= dz) { nl = new THREE.Vector3(Math.sign(lp.x) || 1, 0, 0); pen = dx; }
      else if (dy <= dz) { nl = new THREE.Vector3(0, Math.sign(lp.y) || 1, 0); pen = dy; }
      else { nl = new THREE.Vector3(0, 0, Math.sign(lp.z) || 1); pen = dz; }
      return { d: -pen, n: nl.applyQuaternion(c.q).normalize() };
    }
    const cp = new THREE.Vector3(
      clamp(lp.x, -c.h.x, c.h.x),
      clamp(lp.y, -c.h.y, c.h.y),
      clamp(lp.z, -c.h.z, c.h.z)
    );
    const v = lp.clone().sub(cp);
    const l = v.length() || 1e-6;
    return { d: l, n: v.multiplyScalar(1 / l).applyQuaternion(c.q).normalize() };
  }

  occluded(a, b) {
    const dir = b.clone().sub(a);
    const dist = dir.length();
    if (dist < 0.35) return false;
    dir.multiplyScalar(1 / dist);
    const o = a.clone().addScaledVector(dir, 0.14);
    const md = dist - 0.16;
    if (md <= 0) return false;
    for (const c of this.colliders) {
      const h = c.kind === 'sphere' ? this.raySphere(o, dir, c, md) : this.rayBox(o, dir, c, md);
      if (h) return true;
    }
    return false;
  }

  castAll(o, d, maxD) {
    let best = null;
    let bd = maxD;
    for (const c of this.colliders) {
      const h = c.kind === 'sphere' ? this.raySphere(o, d, c, bd) : this.rayBox(o, d, c, bd);
      if (h && h.t < bd) { best = h; bd = h.t; }
    }
    if (this.meshes.length > 0) {
      this._raycaster.set(o, d);
      this._raycaster.near = 0;
      this._raycaster.far = bd;
      const hits = this._raycaster.intersectObjects(this.meshes, false);
      if (hits.length > 0 && hits[0].distance < bd) {
        const hit = hits[0];
        const n = hit.face ? hit.face.normal.clone().transformDirection(hit.object.matrixWorld).normalize() : Y_UP.clone();
        best = { t: hit.distance, n, point: hit.point.clone() };
        bd = hit.distance;
      }
    }
    // Analytic heightfield ray-march with bisection
    if (d.y < 0.35) {
      const ds = 0.35;
      const steps = Math.min(Math.ceil(bd / ds), 110);
      for (let s = 1; s <= steps; s++) {
        const t = s * ds;
        if (t > bd) break;
        const x = o.x + d.x * t;
        const y = o.y + d.y * t;
        const z = o.z + d.z * t;
        if (y - this.heightAt(x, z) <= 0) {
          let a = t - ds;
          let b = t;
          for (let k = 0; k < 5; k++) {
            const m = (a + b) * 0.5;
            if (o.y + d.y * m - this.heightAt(o.x + d.x * m, o.z + d.z * m) <= 0) b = m;
            else a = m;
          }
          const x2 = o.x + d.x * b;
          const z2 = o.z + d.z * b;
          if (b < bd) {
            best = { t: b, n: this.normalAt(x2, z2), point: new THREE.Vector3(x2, this.heightAt(x2, z2), z2) };
            bd = b;
          }
          break;
        }
      }
    }
    return best;
  }
}

/* ============================================================================
   VERLET ANTENNAE (WHISKER FEELERS)
   ============================================================================ */

const _vt = new THREE.Vector3();
class VerletAntenna {
  constructor(parentGroup, anchor, localOff, segCount, segLen, stiffDir, grav, mat, radius) {
    this.anchor = anchor;
    this.localOff = localOff.clone();
    this.n = segCount;
    this.seg = segLen;
    this.stiff = stiffDir.clone();
    this.grav = grav;
    this.rad = radius;
    this.pts = [];
    this.prev = [];
    this.meshes = [];
    const base = anchor.localToWorld(localOff.clone());
    const cylGeo = new THREE.CylinderGeometry(0.65, 1.0, 1, 6);
    for (let i = 0; i < segCount; i++) {
      const p = base.clone().addScaledVector(stiffDir, segLen * i);
      this.pts.push(p);
      this.prev.push(p.clone());
    }
    for (let i = 0; i < segCount - 1; i++) {
      const m = new THREE.Mesh(cylGeo, mat);
      m.castShadow = true;
      parentGroup.add(m);
      this.meshes.push(m);
    }
  }

  reset() {
    this.anchor.updateMatrixWorld(true);
    const base = this.anchor.localToWorld(this.localOff.clone());
    const sw = this.stiff.clone().applyQuaternion(this.anchor.quaternion).normalize();
    for (let i = 0; i < this.n; i++) {
      this.pts[i].copy(base).addScaledVector(sw, this.seg * i);
      this.prev[i].copy(this.pts[i]);
    }
    for (let i = 0; i < this.n - 1; i++) {
      orientLimb(this.meshes[i], this.pts[i], this.pts[i + 1], this.rad * (1 - i * 0.14));
    }
  }

  step(dt) {
    this.anchor.updateMatrixWorld();
    const head = this.anchor.localToWorld(this.localOff.clone());
    this.pts[0].copy(head);
    this.prev[0].copy(head);
    const sw = this.stiff.clone().applyQuaternion(this.anchor.quaternion).normalize();
    const g = this.grav * dt * dt;
    for (let i = 1; i < this.n; i++) {
      const p = this.pts[i];
      const pr = this.prev[i];
      const vx = (p.x - pr.x) * 0.88;
      const vy = (p.y - pr.y) * 0.88;
      const vz = (p.z - pr.z) * 0.88;
      pr.copy(p);
      p.x += vx;
      p.y += vy - g;
      p.z += vz;
      const par = this.pts[i - 1];
      p.x += (par.x + sw.x * this.seg - p.x) * 0.24;
      p.y += (par.y + sw.y * this.seg - p.y) * 0.24;
      p.z += (par.z + sw.z * this.seg - p.z) * 0.24;
    }
    for (let k = 0; k < 3; k++) {
      for (let i = 1; i < this.n; i++) {
        const a = this.pts[i - 1];
        const b = this.pts[i];
        _vt.subVectors(b, a);
        const d = _vt.length() || 1e-3;
        _vt.multiplyScalar(((d - this.seg) / d) * 0.5);
        if (i > 1) a.add(_vt);
        b.sub(_vt);
      }
    }
    for (let i = 0; i < this.n - 1; i++) {
      orientLimb(this.meshes[i], this.pts[i], this.pts[i + 1], this.rad * (1 - i * 0.14));
    }
  }

  dispose() {
    for (const m of this.meshes) {
      if (m.parent) m.parent.remove(m);
      m.geometry.dispose();
    }
  }
}

/* ============================================================================
   PROCEDURAL IK CREATURE (8-LEG SPIDER OR 4-LEG WALKER)
   ============================================================================ */

const _wUp = new THREE.Vector3();
const _lUp = new THREE.Vector3();
const _qT = new THREE.Quaternion();
const _qDroop = new THREE.Quaternion();
const _qI = new THREE.Quaternion();
const _qInv = new THREE.Quaternion();
const _XAX = new THREE.Vector3(1, 0, 0);
const _depP = new THREE.Vector3();
const _sp = new THREE.Vector3();

function segPen(world, a, b, nearC, rad) {
  let pen = 0;
  for (let s = 0; s <= 5; s++) {
    _sp.copy(a).lerp(b, s * 0.2);
    for (const c of nearC) {
      const cl = world.clearance(_sp, c);
      const dd = rad - cl.d;
      if (dd > pen) pen = dd;
    }
  }
  return pen;
}

export class ProceduralCreature {
  constructor(scene, world, opts = {}) {
    this.scene = scene;
    this.world = world;
    this.mode = opts.mode === 'walker' ? 'walker' : 'spider';
    this.solver = opts.solver === 'analytic' ? 'analytic' : 'decomposed';
    this.onFootStep = opts.onFootStep || null;

    this.group = new THREE.Group();
    this.group.name = 'ik_creature';
    scene.add(this.group);

    this.root = new THREE.Group();
    this.root.name = 'creature_body';
    this.group.add(this.root);

    this.limbContainer = new THREE.Group();
    this.limbContainer.name = 'creature_limbs';
    this.group.add(this.limbContainer);

    // Shared geometries (tapered organic/mech limbs + chamfered joints)
    this.geo = {
      femur: new THREE.CylinderGeometry(0.82, 1.15, 1, 10),
      tibia: new THREE.CylinderGeometry(0.62, 0.92, 1, 10),
      tarsus: new THREE.CylinderGeometry(0.32, 0.72, 1, 8),
      joint: new THREE.SphereGeometry(1, 12, 10),
      pad: new THREE.CylinderGeometry(0.95, 1.25, 0.35, 10),
      ring: new THREE.RingGeometry(0.18, 0.26, 16),
    };
    this.geo.ring.rotateX(-Math.PI / 2);

    this.mat = {
      carapace: new THREE.MeshStandardMaterial({ color: 0x223842, roughness: 0.38, metalness: 0.52 }),
      carapaceDark: new THREE.MeshStandardMaterial({ color: 0x15232b, roughness: 0.45, metalness: 0.42 }),
      armorPlate: new THREE.MeshStandardMaterial({ color: 0x365460, roughness: 0.34, metalness: 0.58 }),
      bronze: new THREE.MeshStandardMaterial({ color: 0xc28442, roughness: 0.36, metalness: 0.72 }),
      joint: new THREE.MeshStandardMaterial({ color: 0x1b2429, roughness: 0.48, metalness: 0.65 }),
      femur: new THREE.MeshStandardMaterial({ color: 0x2c4a56, roughness: 0.36, metalness: 0.55 }),
      tibia: new THREE.MeshStandardMaterial({ color: 0x1f3640, roughness: 0.42, metalness: 0.48 }),
      tarsus: new THREE.MeshStandardMaterial({ color: 0x16242b, roughness: 0.5, metalness: 0.4 }),
      optic: new THREE.MeshStandardMaterial({ color: 0x54ecff, emissive: 0x28d6f5, emissiveIntensity: 1.5, roughness: 0.15, metalness: 0.1 }),
      amber: new THREE.MeshStandardMaterial({ color: 0xffb347, emissive: 0xff8c1a, emissiveIntensity: 1.2, roughness: 0.2, metalness: 0.2 }),
      footRing: new THREE.MeshBasicMaterial({ color: 0x38e8ff, transparent: true, opacity: 0.38, side: THREE.DoubleSide }),
    };

    // Locomotion state
    this.up = Y_UP.clone();
    this.fwd = new THREE.Vector3(0, 0, 1);
    this.right = new THREE.Vector3(1, 0, 0);
    this.moveDir = new THREE.Vector3(0, 0, 1);
    this.heading = 0;
    this.curSpeed = 0;
    this.activity = 0;
    this.gaitPhase = 0;
    this.simTime = 0;
    this.pos = new THREE.Vector3(0, this.world.heightAt(0, 0), 0);
    this.bodyOrigin = new THREE.Vector3();
    this.quat = new THREE.Quaternion();

    // Spring suspension for body heave and subtle step bob
    this.heaveSpring = new SecondOrderSpring(2.6, 0.58, 0.35, 0);
    this.pitchSpring = new SecondOrderSpring(3.0, 0.65, 0.2, 0);
    this._abQ = new THREE.Quaternion();
    this.legs = [];
    this.antennae = [];

    this._configureMode(this.mode);
    this.reset(opts.startPos || new THREE.Vector3(0, 0, 0));
  }

  _configureMode(mode) {
    this.mode = mode === 'walker' ? 'walker' : 'spider';
    // Clear previous meshes
    while (this.root.children.length) this.root.remove(this.root.children[0]);
    while (this.limbContainer.children.length) this.limbContainer.remove(this.limbContainer.children[0]);
    for (const a of this.antennae) a.dispose();
    this.antennae = [];
    this.legs = [];
    this.abdomen = null;

    if (this.mode === 'spider') {
      this.baseSpeed = 4.4;
      this.turnRate = 2.1;
      this.femur = 1.65;
      this.tibia = 1.72;
      this.tarsus = 0.34;
      this.legReach = this.femur + this.tibia;
      this.legRad = 0.115;
      this.rideClear = 1.72;
      this.baseFreq = 1.65;
      this.duty = 0.68;
      this.stepH = 0.56;
      this.stepThresh = 0.68;
      this.maxStride = 2.0;
      this.bodyR = 1.15;
      this.minFoot = 0.78;
      this.bodyConform = true;
      this.conformTiltW = 0.52;
      this.abHang = 0.55;
      this.abDroop = 0.12;
      this.abMax = 0.72;
      this._buildSpiderBody();
      this._buildSpiderLegs();
    } else {
      // 4-leg agile quadruped walker
      this.baseSpeed = 4.9;
      this.turnRate = 2.0;
      this.femur = 1.85;
      this.tibia = 1.95;
      this.tarsus = 0.36;
      this.legReach = this.femur + this.tibia;
      this.legRad = 0.155;
      this.rideClear = 2.05;
      this.baseFreq = 1.45;
      this.duty = 0.66;
      this.stepH = 0.64;
      this.stepThresh = 0.76;
      this.maxStride = 2.25;
      this.bodyR = 1.25;
      this.minFoot = 1.15;
      this.bodyConform = true;
      this.conformTiltW = 0.6;
      this.abHang = 0.38;
      this.abDroop = 0.08;
      this.abMax = 0.5;
      this._buildWalkerBody();
      this._buildWalkerLegs();
    }
  }

  _addPart(parent, geo, mat, x, y, z, sx = 1, sy = 1, sz = 1) {
    const m = new THREE.Mesh(geo, mat);
    m.position.set(x, y, z);
    m.scale.set(sx, sy, sz);
    m.castShadow = true;
    m.receiveShadow = true;
    parent.add(m);
    return m;
  }

  _buildSpiderBody() {
    this.PEDICEL = new THREE.Vector3(0, 0.02, -0.68);
    this.abdomen = new THREE.Group();
    this.abdomen.position.copy(this.PEDICEL);
    this.root.add(this.abdomen);

    // Cephalothorax armored shell
    this._addPart(this.root, this.geo.joint, this.mat.carapace, 0, 0.02, 0.12, 0.84, 0.52, 0.98);
    this._addPart(this.root, this.geo.joint, this.mat.armorPlate, 0, 0.22, 0.08, 0.68, 0.32, 0.78);
    this._addPart(this.root, this.geo.joint, this.mat.bronze, 0, 0.36, 0.05, 0.22, 0.12, 0.58);
    // Pedicel waist collar
    this._addPart(this.root, this.geo.joint, this.mat.joint, 0, 0.03, -0.58, 0.42, 0.34, 0.46);
    // Head visor housing
    this._addPart(this.root, this.geo.joint, this.mat.armorPlate, 0, 0.14, 0.84, 0.5, 0.36, 0.44);
    // Cluster of 6 glowing cyan arachnid optics
    const eyes = [
      [-0.2, 0.22, 1.12, 0.095], [0.2, 0.22, 1.12, 0.095],
      [-0.08, 0.28, 1.18, 0.07], [0.08, 0.28, 1.18, 0.07],
      [-0.29, 0.14, 1.04, 0.06], [0.29, 0.14, 1.04, 0.06],
    ];
    for (const [ex, ey, ez, er] of eyes) {
      this._addPart(this.root, this.geo.joint, this.mat.optic, ex, ey, ez, er, er, er);
    }
    // Articulated mandibles
    const fangGeo = new THREE.ConeGeometry(0.09, 0.48, 6);
    for (const side of [-1, 1]) {
      const f = this._addPart(this.root, fangGeo, this.mat.bronze, side * 0.14, -0.06, 1.2);
      f.rotation.x = 2.45;
      f.rotation.z = side * -0.18;
    }

    // Articulated rear abdomen (bends at pedicel waist)
    const py = this.PEDICEL.y;
    const pz = this.PEDICEL.z;
    this.abShell = this._addPart(this.abdomen, this.geo.joint, this.mat.carapaceDark, 0, 0.04 - py, -1.42 - pz, 0.96, 0.68, 1.24);
    // Dorsal bronze spine plates + cyan core strips
    for (let k = 0; k < 3; k++) {
      const zOff = -1.08 - k * 0.36 - pz;
      const w = 0.66 - k * 0.12;
      this._addPart(this.abdomen, this.geo.joint, this.mat.armorPlate, 0, 0.34 - k * 0.04 - py, zOff, w, 0.28, 0.24);
      this._addPart(this.abdomen, this.geo.joint, this.mat.optic, 0, 0.44 - k * 0.05 - py, zOff, 0.14, 0.09, 0.16);
    }
    this._addPart(this.abdomen, this.geo.joint, this.mat.bronze, 0, -0.02 - py, -2.56 - pz, 0.22, 0.18, 0.22);

    // Verlet whisker antennae
    this.antennae = [
      new VerletAntenna(this.limbContainer, this.root, new THREE.Vector3(-0.24, 0.26, 1.02), 5, 0.26, new THREE.Vector3(-0.28, 0.45, 0.88), 4.5, this.mat.optic, 0.032),
      new VerletAntenna(this.limbContainer, this.root, new THREE.Vector3(0.24, 0.26, 1.02), 5, 0.26, new THREE.Vector3(0.28, 0.45, 0.88), 4.5, this.mat.optic, 0.032),
    ];
  }

  _buildSpiderLegs() {
    // 8 legs with wave / alternating-tetrapod phase offsets
    const spec = [
      { az: 0.48, off: 0.50 }, { az: 1.12, off: 0.25 }, { az: 1.78, off: 0.75 }, { az: 2.42, off: 0.00 },
      { az: -2.42, off: 0.50 }, { az: -1.78, off: 0.25 }, { az: -1.12, off: 0.75 }, { az: -0.48, off: 0.00 },
    ];
    this._initLegs(spec, 0.88, 2.55, 1.55);
  }

  _buildWalkerBody() {
    this.PEDICEL = new THREE.Vector3(0, 0.05, -0.82);
    this.abdomen = new THREE.Group();
    this.abdomen.position.copy(this.PEDICEL);
    this.root.add(this.abdomen);

    // Sleek armored chassis hull
    const hullGeo = new THREE.BoxGeometry(1.36, 0.62, 1.95);
    this._addPart(this.root, hullGeo, this.mat.carapace, 0, 0.06, 0.05, 1, 1, 1);
    // Beveled dorsal turret cap
    const domeGeo = new THREE.CylinderGeometry(0.48, 0.72, 0.36, 8);
    this._addPart(this.root, domeGeo, this.mat.armorPlate, 0, 0.52, 0.08, 1.05, 1, 1.25);
    // Bronze reactor collar + cooling vents
    this._addPart(this.root, new THREE.CylinderGeometry(0.54, 0.58, 0.12, 8), this.mat.bronze, 0, 0.36, 0.08, 1.05, 1, 1.25);
    // Forward optical sensor visor
    this._addPart(this.root, new THREE.BoxGeometry(0.92, 0.22, 0.34), this.mat.carapaceDark, 0, 0.14, 1.02, 1, 1, 1);
    this._addPart(this.root, new THREE.BoxGeometry(0.76, 0.1, 0.12), this.mat.amber, 0, 0.16, 1.17, 1, 1, 1);
    // Twin bronze shoulder guards
    for (const side of [-1, 1]) {
      this._addPart(this.root, new THREE.BoxGeometry(0.28, 0.36, 1.48), this.mat.bronze, side * 0.78, 0.16, 0.05, 1, 1, 1);
    }

    // Articulated counterweight tail pack
    const py = this.PEDICEL.y;
    const pz = this.PEDICEL.z;
    this.abShell = this._addPart(this.abdomen, new THREE.BoxGeometry(0.84, 0.44, 0.95), this.mat.carapaceDark, 0, 0.08 - py, -1.35 - pz, 1, 1, 1);
    this._addPart(this.abdomen, new THREE.CylinderGeometry(0.14, 0.18, 0.4, 8), this.mat.optic, 0, 0.14 - py, -1.88 - pz, 1, 1, 1);

    // Dual radio whip antennae
    this.antennae = [
      new VerletAntenna(this.limbContainer, this.root, new THREE.Vector3(-0.36, 0.68, -0.35), 4, 0.32, new THREE.Vector3(-0.15, 0.92, -0.25), 2.8, this.mat.bronze, 0.025),
      new VerletAntenna(this.limbContainer, this.root, new THREE.Vector3(0.36, 0.68, -0.35), 4, 0.32, new THREE.Vector3(0.15, 0.92, -0.25), 2.8, this.mat.bronze, 0.025),
    ];
  }

  _buildWalkerLegs() {
    // 4 legs: diagonal trot/crawl phase pairing (FL+RR vs FR+RL)
    const spec = [
      { az: 0.66, off: 0.00 },
      { az: 2.46, off: 0.50 },
      { az: -2.46, off: 0.00 },
      { az: -0.66, off: 0.50 },
    ];
    this._initLegs(spec, 1.02, 2.68, 1.85);
  }

  _initLegs(spec, rHip, rHome, poleLift) {
    const n = spec.length;
    for (const s of spec) {
      const ox = Math.sin(s.az);
      const oz = Math.cos(s.az);
      const home = new THREE.Vector3(ox * rHome, 0, oz * rHome);
      const hip = new THREE.Vector3(ox * rHip, -0.02, oz * rHip);
      const L = {
        hip,
        home,
        off: s.off,
        pole: new THREE.Vector3(ox * 0.78, poleLift, oz * 0.78).normalize(),
        restAz: Math.atan2(home.x, home.z),
        restR: rHome,
        rMin: rHome * 0.74,
        rMax: rHome * 1.24,
        ccw: 0.38,
        cw: 0.38,
        restAxisL: home.clone().sub(hip).normalize(),
        femurM: new THREE.Mesh(this.geo.femur, this.mat.femur),
        tibiaM: new THREE.Mesh(this.geo.tibia, this.mat.tibia),
        tarsusM: new THREE.Mesh(this.geo.tarsus, this.mat.tarsus),
        hipM: new THREE.Mesh(this.geo.joint, this.mat.bronze),
        kneeM: new THREE.Mesh(this.geo.joint, this.mat.bronze),
        ankleM: new THREE.Mesh(this.geo.joint, this.mat.joint),
        padM: new THREE.Mesh(this.geo.pad, this.mat.joint),
        ringM: new THREE.Mesh(this.geo.ring, this.mat.footRing),
        plant: new THREE.Vector3(),
        from: new THREE.Vector3(),
        to: new THREE.Vector3(),
        surfN: Y_UP.clone(),
        toN: Y_UP.clone(),
        t: 1,
        lift: this.stepH,
        stepping: false,
      };
      for (const m of [L.femurM, L.tibiaM, L.tarsusM, L.hipM, L.kneeM, L.ankleM, L.padM]) {
        m.castShadow = true;
        m.receiveShadow = true;
      }
      L.hipM.scale.setScalar(this.legRad * 1.68);
      L.kneeM.scale.setScalar(this.legRad * 1.38);
      L.ankleM.scale.setScalar(this.legRad * 0.92);
      L.padM.scale.setScalar(this.legRad * 1.25);
      this.limbContainer.add(L.femurM, L.tibiaM, L.tarsusM, L.hipM, L.kneeM, L.ankleM, L.padM, L.ringM);
      this.legs.push(L);
    }

    const margin = 0.08;
    for (let i = 0; i < n; i++) {
      const L = this.legs[i];
      const nx = this.legs[(i + 1) % n];
      const pv = this.legs[(i + n - 1) % n];
      L.ccw = clamp(Math.abs(wrapPi(nx.restAz - L.restAz)) * 0.48 - margin, 0.16, 0.62);
      L.cw = clamp(Math.abs(wrapPi(pv.restAz - L.restAz)) * 0.48 - margin, 0.16, 0.62);
    }
  }

  setMode(mode) {
    const next = mode === 'walker' ? 'walker' : 'spider';
    if (next === this.mode) return;
    const keepPos = this.pos.clone();
    const keepFwd = this.fwd.clone();
    this._configureMode(next);
    this.reset(keepPos, keepFwd);
  }

  _rebuildBasis() {
    const r = this.up.clone().cross(this.fwd);
    if (r.lengthSq() < 1e-6) r.crossVectors(this.up, new THREE.Vector3(1, 0, 0.001));
    r.normalize();
    this.fwd.crossVectors(r, this.up).normalize();
    this.right.copy(r);
    this.quat.setFromRotationMatrix(new THREE.Matrix4().makeBasis(this.right, this.up, this.fwd));
  }

  _applyRoot() {
    this.root.position.copy(this.bodyOrigin);
    this.root.quaternion.copy(this.quat);
    if (this.abShell) {
      const breath = 1 + Math.sin(this.simTime * 3.1) * 0.018;
      this.abShell.scale.y = (this.mode === 'spider' ? 0.68 : 1.0) * breath;
    }
    this.root.updateMatrixWorld(true);
  }

  _castFoothold(pW) {
    const down = this.up.clone().negate();
    const maxAbove = this.legReach + 0.4;
    const origin = pW.clone().addScaledVector(this.up, 3.6);
    for (let a = 0; a < 5; a++) {
      const g = this.world.castAll(origin, down, this.rideClear + 10);
      if (!g) break;
      const upish = g.n.dot(this.up) > 0.15;
      const reachable = g.point.clone().sub(this.pos).dot(this.up) < maxAbove;
      let buried = false;
      for (const c of this.world.colliders) {
        if (this.world.clearance(g.point, c).d < -0.12) { buried = true; break; }
      }
      if (upish && reachable && !buried) return g;
      origin.copy(g.point).addScaledVector(down, 0.15);
    }
    return null;
  }

  footProbe(pW) {
    let g = this._castFoothold(pW);
    if (g) return g;
    const retreat = this.pos.clone().sub(pW);
    retreat.addScaledVector(this.up, -retreat.dot(this.up));
    for (let k = 1; k <= 5; k++) {
      g = this._castFoothold(pW.clone().addScaledVector(retreat, (k / 5) * 0.8));
      if (g) return g;
    }
    const y = this.world.heightAt(pW.x, pW.z);
    return { point: new THREE.Vector3(pW.x, y, pW.z), n: this.world.normalAt(pW.x, pW.z) };
  }

  reset(startPos = new THREE.Vector3(0, 0, 0), startFwd = new THREE.Vector3(0, 0, 1)) {
    this._abQ.identity();
    if (this.abdomen) this.abdomen.quaternion.identity();
    this.up.copy(Y_UP);
    this.fwd.copy(startFwd).setY(0);
    if (this.fwd.lengthSq() < 1e-6) this.fwd.set(0, 0, 1);
    this.fwd.normalize();
    this.moveDir.copy(this.fwd);
    this.curSpeed = 0;
    this.activity = 0;
    this.gaitPhase = 0;

    const sx = startPos.x;
    const sz = startPos.z;
    const hit = this.world.castAll(new THREE.Vector3(sx, this.world.heightAt(sx, sz) + 20, sz), DOWN, 40);
    if (hit) {
      this.pos.copy(hit.point);
      this.up.copy(hit.n);
    } else {
      this.pos.set(sx, this.world.heightAt(sx, sz), sz);
      this.up.copy(this.world.normalAt(sx, sz));
    }

    this.heaveSpring.reset(0);
    this.pitchSpring.reset(0);
    this.bodyOrigin.copy(this.pos).addScaledVector(this.up, this.rideClear);
    this._rebuildBasis();
    this._applyRoot();

    for (const L of this.legs) {
      const hw = this.root.localToWorld(L.home.clone());
      const g = this.footProbe(hw);
      L.plant.copy(g.point);
      L.surfN.copy(g.n);
      L.toN.copy(g.n);
      L.from.copy(g.point);
      L.to.copy(g.point);
      L.t = 1;
      L.stepping = false;
    }
    this._solveAndPoseLegs(0);
    for (const a of this.antennae) a.reset();
  }

  _updateAbdomen(dt) {
    if (!this.abdomen) return;
    _wUp.copy(this.up).lerp(Y_UP, this.abHang);
    if (_wUp.lengthSq() < 1e-6) _wUp.copy(Y_UP);
    _wUp.normalize();
    _qInv.copy(this.quat).invert();
    _lUp.copy(_wUp).applyQuaternion(_qInv);
    _qT.setFromUnitVectors(Y_UP, _lUp);
    _qDroop.setFromAxisAngle(_XAX, -this.abDroop - Math.sin(this.gaitPhase * TAU * 2) * 0.03 * this.activity);
    _qT.multiply(_qDroop);
    const ang = 2 * Math.acos(clamp(Math.abs(_qT.w), 0, 1));
    if (ang > this.abMax) {
      _qI.identity();
      _qT.copy(_qI.slerp(_qT, this.abMax / ang));
    }
    this._abQ.slerp(_qT, 1 - Math.pow(0.025, Math.min(dt, 0.05)));
    this.abdomen.quaternion.copy(this._abQ);
  }

  _ikKnee(root, target, l1, l2, pole, restAxis, out) {
    return this.solver === 'decomposed'
      ? twoBoneKneeDecomposed(root, target, l1, l2, pole, restAxis, out)
      : twoBoneKnee(root, target, l1, l2, pole, out);
  }

  /**
   * Step creature simulation.
   * input: { ix: -1..1 (right), iy: -1..1 (forward), camYaw: radians, sprint?: bool }
   */
  update(dt, inp = { ix: 0, iy: 0, camYaw: 0, sprint: false }) {
    const h = clamp(dt, 0, 0.05);
    this.simTime += h;
    const nLegs = this.legs.length;

    if (h > 0) {
      this._rebuildBasis();
      const mag = Math.min(1, Math.hypot(inp.ix || 0, inp.iy || 0));
      if (mag > 0.06) {
        const yaw = inp.camYaw || 0;
        const camF = new THREE.Vector3(-Math.sin(yaw), 0, -Math.cos(yaw));
        const camR = new THREE.Vector3(-camF.z, 0, camF.x);
        const intent = camF.multiplyScalar(inp.iy || 0).addScaledVector(camR, inp.ix || 0);
        const dir = intent.clone().addScaledVector(this.up, -intent.dot(this.up));
        if (dir.lengthSq() > 1e-5) {
          dir.normalize();
          this.moveDir.copy(dir);
          const targetSpd = this.baseSpeed * mag * (inp.sprint ? 1.45 : 1.0);
          this.curSpeed = lerp(this.curSpeed, targetSpd, 1 - Math.pow(0.002, h));
          this.pos.addScaledVector(dir, this.curSpeed * h);
          const turn = clamp(signedAngle(this.fwd, dir, this.up), -this.turnRate * h, this.turnRate * h);
          this.fwd.applyAxisAngle(this.up, turn);
          this._rebuildBasis();
        }
      } else {
        this.curSpeed = lerp(this.curSpeed, 0, 1 - Math.pow(0.0008, h));
      }
      this.activity = this.curSpeed / this.baseSpeed;

      // Support plane from planted feet (Newell normal + weighted height)
      let nx = 0;
      let ny = 0;
      let nz = 0;
      let swingCount = 0;
      for (let i = 0; i < nLegs; i++) {
        const A = this.legs[i].plant;
        const B = this.legs[(i + 1) % nLegs].plant;
        nx += (A.y - B.y) * (A.z + B.z);
        ny += (A.z - B.z) * (A.x + B.x);
        nz += (A.x - B.x) * (A.y + B.y);
        if (this.legs[i].stepping) swingCount++;
      }
      const feetN = new THREE.Vector3(nx, ny, nz);
      if (feetN.dot(this.up) < 0) feetN.negate();
      if (feetN.lengthSq() < 1e-6) feetN.copy(this.up);
      feetN.normalize();

      // Ground sample under body + forward anticipation
      let g = this.world.castAll(this.pos.clone().addScaledVector(this.up, 1.5), this.up.clone().negate(), this.rideClear + 6);
      if (!g) g = this.world.castAll(this.pos.clone().add(new THREE.Vector3(0, 3.0, 0)), DOWN, 16);

      if (g && this.curSpeed > 0.35) {
        const ahO = this.pos.clone().addScaledVector(this.moveDir, 0.95).addScaledVector(this.up, this.rideClear);
        const ah = this.world.castAll(ahO, this.up.clone().negate(), this.rideClear + 7);
        if (ah) {
          const dh = ah.point.clone().sub(g.point).dot(this.up);
          if (dh > 0) g.point.addScaledVector(this.up, Math.min(dh * 0.55, this.rideClear * 0.75));
        }
      }

      if (g) {
        const d = g.point.clone().sub(this.pos);
        const dl = d.length();
        const cap = (this.curSpeed * 1.7 + 8.0) * h;
        if (dl > cap) this.pos.addScaledVector(d.multiplyScalar(1 / dl), cap);
        else this.pos.copy(g.point);
      }

      const tH = this.world.heightAt(this.pos.x, this.pos.z);
      if (this.pos.y < tH - 0.15) this.pos.y = tH - 0.15;
      const bnd = this.world.bounds - 3.5;
      this.pos.x = clamp(this.pos.x, -bnd, bnd);
      this.pos.z = clamp(this.pos.z, -bnd, bnd);

      // Torso side de-penetration against boulders
      const torsoP = this.pos.clone().addScaledVector(this.up, this.rideClear);
      const R = this.bodyR + this.legRad;
      for (const c of this.world.colliders) {
        const cc = c.kind === 'sphere' ? c.c : c.p;
        if (torsoP.distanceTo(cc) > R + c.br + 0.8) continue;
        const cl = this.world.clearance(torsoP, c);
        const nu = cl.n.dot(this.up);
        if (cl.d < R && nu > -0.25 && nu < 0.72) {
          const pushAmt = Math.min(R - cl.d, 0.25);
          this.pos.addScaledVector(cl.n, pushAmt);
        }
      }

      // Smooth springy body pitch/roll matching surface + planted feet support plane
      const surfN = g ? g.n.clone() : Y_UP.clone();
      const fw = this.bodyConform ? this.conformTiltW : 0.2;
      const targetUp = surfN.multiplyScalar(1 - fw).addScaledVector(feetN, fw).normalize();
      this.up.lerp(targetUp, 1 - Math.pow(0.06, h));
      if (this.up.lengthSq() < 1e-6 || !isFinite(this.up.x)) this.up.copy(Y_UP);
      this.up.normalize();

      // Second-order spring vertical suspension bob driven by gait swing ratio
      const targetHeave = -swingCount * 0.045 + Math.sin(this.gaitPhase * TAU * 2) * 0.08 * this.activity;
      this.heaveSpring.step(h, targetHeave);
    }

    this._rebuildBasis();
    this.bodyOrigin.copy(this.pos).addScaledVector(this.up, this.rideClear + this.heaveSpring.y);
    this.heading = Math.atan2(this.fwd.x, this.fwd.z);
    this._updateAbdomen(h > 0 ? h : 1e-4);
    this._applyRoot();
    this._updateGait(h > 0 ? h : 1e-4);
    this._solveAndPoseLegs(h > 0 ? h : 1e-4);
    if (h > 0) {
      for (const a of this.antennae) a.step(h);
    }
  }

  _updateGait(dt) {
    const nLegs = this.legs.length;
    const act = Math.max(this.activity, 0.0001);
    const freq = this.baseFreq * clamp(act, 0.25, 1.8);
    if (act > 0.08) this.gaitPhase = frac(this.gaitPhase + dt * freq);
    const duty = this.duty;
    const stride = clamp((this.curSpeed / Math.max(freq, 0.25)) * 0.72, 0.22, this.maxStride);
    const swingDur = Math.max((1 - duty) / Math.max(freq, 0.35), 0.065);
    const maxReach = this.femur + this.tibia;

    let swinging = 0;
    const reqs = [];
    for (let i = 0; i < nLegs; i++) {
      const L = this.legs[i];
      if (L.stepping) { swinging++; continue; }
      const homeW = this.root.localToWorld(L.home.clone());
      const hg = this.footProbe(homeW);
      L._home = hg.point;
      const hipW = this.root.localToWorld(L.hip.clone());
      const reachFrac = hipW.distanceTo(L.plant) / maxReach;
      const lp = this.root.worldToLocal(L.plant.clone());
      const dAz = wrapPi(Math.atan2(lp.x, lp.z) - L.restAz);
      const r = Math.hypot(lp.x, lp.z);
      const blocked = this.world.occluded(hipW, L.plant);
      const outSec = dAz > L.ccw || dAz < -L.cw || r > L.rMax * 1.05 || r < L.rMin * 0.88 || reachFrac > 0.9 || blocked;
      const dHome = L.plant.distanceTo(hg.point);
      const legPhase = frac(this.gaitPhase + L.off);
      const phaseDue = act > 0.12 && legPhase > duty;
      if (phaseDue || dHome > this.stepThresh || outSec) {
        reqs.push({
          i,
          rf: reachFrac,
          bl: blocked,
          u: (outSec ? 2.4 : 0) + dHome * 0.55 + (phaseDue ? 1.1 : 0) + (reachFrac > 0.9 ? 3.0 : 0) + (blocked ? 2.5 : 0),
        });
      }
    }

    reqs.sort((a, b) => b.u - a.u);
    const maxConc = nLegs === 8 ? (act > 0.7 ? 4 : 3) : 2;

    for (const q of reqs) {
      const crit = q.rf > 0.94 || q.bl;
      const cap = crit ? maxConc + 1 : maxConc;
      if (swinging >= cap) continue;
      const i = q.i;
      const L = this.legs[i];
      // Cruse rule 1: prevent adjacent legs from lifting together (waived for critical replants)
      const prevBusy = this.legs[(i + nLegs - 1) % nLegs].stepping;
      const nextBusy = this.legs[(i + 1) % nLegs].stepping;
      if (!crit && (prevBusy || nextBusy)) continue;

      const desired = L._home.clone().addScaledVector(this.moveDir, stride * 0.58);
      let dl = this.root.worldToLocal(desired.clone());
      let az = L.restAz + clamp(wrapPi(Math.atan2(dl.x, dl.z) - L.restAz), -L.cw, L.ccw);
      let rr = clamp(Math.hypot(dl.x, dl.z), L.rMin, L.rMax);
      let w = this.root.localToWorld(new THREE.Vector3(Math.sin(az) * rr, dl.y, Math.cos(az) * rr));

      // Keep feet separated from planted neighbors
      for (let j = 0; j < nLegs; j++) {
        if (j === i || this.legs[j].stepping) continue;
        const f = this.legs[j].plant;
        const dx = w.x - f.x;
        const dy = w.y - f.y;
        const dz = w.z - f.z;
        const d = Math.hypot(dx, dy, dz);
        if (d < this.minFoot && d > 1e-3) {
          w.x = f.x + (dx / d) * this.minFoot;
          w.y = f.y + (dy / d) * this.minFoot;
          w.z = f.z + (dz / d) * this.minFoot;
        }
      }

      dl = this.root.worldToLocal(w.clone());
      az = L.restAz + clamp(wrapPi(Math.atan2(dl.x, dl.z) - L.restAz), -L.cw, L.ccw);
      rr = clamp(Math.hypot(dl.x, dl.z), L.rMin, L.rMax);
      w = this.root.localToWorld(new THREE.Vector3(Math.sin(az) * rr, dl.y, Math.cos(az) * rr));

      const hipC = this.root.localToWorld(L.hip.clone());
      let g = this.footProbe(w);
      let foot = g.point.clone();

      for (let ti = 0; ti < 5 && this.world.occluded(hipC, foot); ti++) {
        rr = Math.max(L.rMin * 0.72, rr * 0.75);
        const wc = this.root.localToWorld(new THREE.Vector3(Math.sin(az) * rr, dl.y, Math.cos(az) * rr));
        g = this.footProbe(wc);
        foot = g.point.clone();
      }

      const tv = foot.clone().sub(hipC);
      const dd = tv.length();
      const safe = maxReach * 0.88;
      if (dd > safe) foot = hipC.clone().addScaledVector(tv.multiplyScalar(1 / dd), safe);

      L.stepping = true;
      L.t = 0;
      L.from.copy(L.plant);
      L.to.copy(foot);
      L.toN.copy(g.n);
      swinging++;

      // Adaptive step height to clear rocks along swing chord
      let mp = 0;
      for (let s = 1; s < 5; s++) {
        _depP.copy(L.from).lerp(L.to, s / 5);
        for (const c of this.world.colliders) {
          const d = this.world.clearance(_depP, c).d;
          if (-d > mp) mp = -d;
        }
      }
      L.lift = Math.min(this.stepH + mp * 0.9, this.stepH + 0.95);
    }

    // Advance active swings
    for (const L of this.legs) {
      if (!L.stepping) continue;
      L.t += dt / swingDur;
      const t = clamp01(L.t);
      L.plant.lerpVectors(L.from, L.to, smooth(t));
      L.plant.addScaledVector(this.up, (L.lift || this.stepH) * Math.sin(Math.PI * Math.pow(t, 0.84)));
      if (t >= 1) {
        L.stepping = false;
        L.plant.copy(L.to);
        L.surfN.copy(L.toN);
        if (this.onFootStep) this.onFootStep(L.plant, L.surfN);
      }
    }
  }

  _solveAndPoseLegs() {
    const upv = this.up;
    const maxReach = this.femur + this.tibia;
    const maxR = maxReach - 0.03;

    for (const L of this.legs) {
      const hipW = this.root.localToWorld(L.hip.clone());
      const sN = L.surfN.clone().multiplyScalar(0.7).addScaledVector(upv, 0.3).normalize();
      if (sN.dot(upv) < 0.15) sN.copy(upv);

      const basePole = L.pole.clone().applyQuaternion(this.root.quaternion).normalize();
      const restAxisW = L.restAxisL.clone().applyQuaternion(this.root.quaternion).normalize();

      let nearC = null;
      for (const c of this.world.colliders) {
        const cc = c.kind === 'sphere' ? c.c : c.p;
        if (hipW.distanceTo(cc) < this.legReach + c.br + 1.0) {
          if (!nearC) nearC = [];
          nearC.push(c);
        }
      }

      const foot = L.plant.clone();
      if (nearC) {
        for (const c of nearC) {
          const cl = this.world.clearance(foot, c);
          const want = this.legRad * 0.55;
          if (cl.d < want) foot.addScaledVector(cl.n, want - cl.d);
        }
      }
      const th = this.world.heightAt(foot.x, foot.z);
      if (foot.y < th) foot.y = th;

      // 3-bone chain: ankle lifted along surface normal, 2-bone IK solves hip -> knee -> ankle
      let ankle = foot.clone().addScaledVector(sN, this.tarsus);
      const toA = ankle.clone().sub(hipW);
      const da = toA.length();
      if (da > maxR) ankle = hipW.clone().addScaledVector(toA.multiplyScalar(1 / da), maxR);

      let knee;
      if (!nearC) {
        knee = this._ikKnee(hipW, ankle, this.femur, this.tibia, basePole, restAxisW, new THREE.Vector3());
      } else {
        // Collision-avoiding knee swivel search
        const axis = ankle.clone().sub(hipW);
        const al = axis.length() || 1e-6;
        axis.multiplyScalar(1 / al);
        let best = 1e9;
        let bestK = null;
        const ns = 5;
        const rng = 2.2;
        for (let a = 0; a <= ns * 2; a++) {
          const ang = a === 0 ? 0 : (a & 1 ? 1 : -1) * Math.ceil(a / 2) * (rng / ns);
          const pole = basePole.clone().applyAxisAngle(axis, ang).normalize();
          const kk = this._ikKnee(hipW, ankle, this.femur, this.tibia, pole, restAxisW, new THREE.Vector3());
          const pen = segPen(this.world, hipW, kk, nearC, this.legRad + 0.04)
            + segPen(this.world, kk, ankle, nearC, this.legRad + 0.04);
          const score = pen + Math.abs(ang) * 0.01;
          if (score < best) { best = score; bestK = kk; }
        }
        knee = bestK || this._ikKnee(hipW, ankle, this.femur, this.tibia, basePole, restAxisW, new THREE.Vector3());
      }

      orientLimb(L.femurM, hipW, knee, this.legRad);
      orientLimb(L.tibiaM, knee, ankle, this.legRad * 0.82);
      orientLimb(L.tarsusM, ankle, foot, this.legRad * 0.65);
      L.hipM.position.copy(hipW);
      L.kneeM.position.copy(knee);
      L.ankleM.position.copy(ankle);
      L.padM.position.copy(foot).addScaledVector(sN, 0.03);
      L.padM.quaternion.setFromUnitVectors(Y_UP, sN);

      // Subtle glowing contact ring on ground when planted
      L.ringM.visible = !L.stepping;
      if (!L.stepping) {
        L.ringM.position.copy(foot).addScaledVector(sN, 0.025);
        L.ringM.quaternion.setFromUnitVectors(Y_UP, sN);
      }
    }
  }

  getLegContacts() {
    let planted = 0;
    for (const L of this.legs) if (!L.stepping) planted++;
    return { planted, total: this.legs.length };
  }

  dispose() {
    for (const a of this.antennae) a.dispose();
    if (this.group.parent) this.group.parent.remove(this.group);
    for (const g of Object.values(this.geo)) g.dispose();
    for (const m of Object.values(this.mat)) m.dispose();
  }
}
