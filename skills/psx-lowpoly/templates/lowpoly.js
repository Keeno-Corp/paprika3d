// Low-poly builder: superellipse cross-sections lofted into shells.
//
// ring(), Build.loft(), Build.mark() and Build.mirrorX() are ported from scripts/psx_build.py in
// IAmTheParsifal/Low-Poly-Modeling-Skill (MIT, see LICENSE-Low-Poly-Modeling-Skill), from Blender's
// +Z up to three.js's +Y up: a ring lies in the XZ plane at height y, a figure faces +Z with its feet
// on y = 0, in metres. Every shape is a table of numbers: change a number, re-run, look.
//
// It needs only THREE, so the same code runs in the page and, without the import line, in
// paprika3d's model_run (THREE is in scope there).
import * as THREE from 'three';

const TAU = Math.PI * 2;

/**
 * One closed cross-section. e is the superellipse exponent: 2 is a circle, higher is boxier.
 * Useful values: 2.1 limbs and head, 2.2 legs, 2.3 torso and belt, 2.6 palm.
 * axis 'Y' lays the ring in XZ at height cy (rx along X, rz along Z); axis 'X' lays it in YZ, for
 * limbs that run along X (rx along Z, rz along Y).
 */
export function ring( cx, cy, cz, rx, rz, n = 12, e = 2, axis = 'Y', phase = 0 ) {
  const pts = [];
  for ( let i = 0; i < n; i ++ ) {
    const a = phase + TAU * i / n, c = Math.cos( a ), s = Math.sin( a );
    const p = Math.sign( c ) * Math.abs( c ) ** ( 2 / e ) * rx;
    const q = Math.sign( s ) * Math.abs( s ) ** ( 2 / e ) * rz;
    pts.push( axis === 'X' ? [ cx, cy + q, cz + p ] : [ cx + p, cy, cz + q ] );
  }
  return pts;
}

const centre = ( r ) => r.reduce( ( s, p ) => [ s[ 0 ] + p[ 0 ] / r.length, s[ 1 ] + p[ 1 ] / r.length, s[ 2 ] + p[ 2 ] / r.length ], [ 0, 0, 0 ] );

// Newell's normal of a ring: the way it winds
function winding( r ) {
  const n = [ 0, 0, 0 ];
  for ( let i = 0; i < r.length; i ++ ) {
    const a = r[ i ], b = r[ ( i + 1 ) % r.length ];
    n[ 0 ] += ( a[ 1 ] - b[ 1 ] ) * ( a[ 2 ] + b[ 2 ] );
    n[ 1 ] += ( a[ 2 ] - b[ 2 ] ) * ( a[ 0 ] + b[ 0 ] );
    n[ 2 ] += ( a[ 0 ] - b[ 0 ] ) * ( a[ 1 ] + b[ 1 ] );
  }
  return n;
}

export class Build {

  constructor() { this.v = []; this.f = []; }

  /** Remember where the next part starts, for mirrorX. */
  mark() { return [ this.v.length, this.f.length ]; }

  /** Vertices and triangles you write by hand (a torso grid with a socket left open, a split rim). */
  add( verts, faces ) {
    const o = this.v.length;
    this.v.push( ...verts );
    for ( const t of faces ) this.f.push( t.map( ( i ) => i + o ) );
    return o;
  }

  /** Loft rings of equal count into a shell, faces outward whichever way the rings run. */
  loft( rings, { capStart = false, capEnd = false } = {} ) {
    const n = rings[ 0 ].length, o = this.v.length, faces = [];
    for ( const r of rings ) this.v.push( ...r );
    for ( let k = 0; k + 1 < rings.length; k ++ ) for ( let i = 0; i < n; i ++ ) {
      const a = o + k * n + i, b = o + k * n + ( i + 1 ) % n;
      const c = o + ( k + 1 ) * n + ( i + 1 ) % n, d = o + ( k + 1 ) * n + i;
      faces.push( [ a, c, b ], [ a, d, c ] );
    }
    if ( capStart ) {
      const ci = this.v.push( centre( rings[ 0 ] ) ) - 1;
      for ( let i = 0; i < n; i ++ ) faces.push( [ ci, o + i, o + ( i + 1 ) % n ] );
    }
    if ( capEnd ) {
      const L = ( rings.length - 1 ) * n, ci = this.v.push( centre( rings[ rings.length - 1 ] ) ) - 1;
      for ( let i = 0; i < n; i ++ ) faces.push( [ ci, o + L + ( i + 1 ) % n, o + L + i ] );
    }
    // the sides face out when the first ring winds against the direction the rings run
    const w = winding( rings[ 0 ] ), c0 = centre( rings[ 0 ] ), c1 = centre( rings[ 1 ] );
    if ( w[ 0 ] * ( c1[ 0 ] - c0[ 0 ] ) + w[ 1 ] * ( c1[ 1 ] - c0[ 1 ] ) + w[ 2 ] * ( c1[ 2 ] - c0[ 2 ] ) > 0 ) for ( const t of faces ) t.reverse();
    this.f.push( ...faces );
    return this;
  }

  /** Mirror everything built since mark() across x = 0, winding reversed. Returns the copy's vertex offset. */
  mirrorX( [ v0, f0 ] ) {
    const off = this.v.length, fEnd = this.f.length;
    for ( let i = v0; i < off; i ++ ) this.v.push( [ - this.v[ i ][ 0 ], this.v[ i ][ 1 ], this.v[ i ][ 2 ] ] );
    for ( let j = f0; j < fEnd; j ++ ) {
      const t = this.f[ j ];
      this.f.push( [ t[ 0 ] - v0 + off, t[ 2 ] - v0 + off, t[ 1 ] - v0 + off ] );
    }
    return off;
  }

  /**
   * The finished geometry: coincident vertices welded (a ring shared by two lofts becomes one seam),
   * smooth normals, or faceted with flat: true (hair, hard props).
   */
  geometry( { flat = false } = {} ) {
    const key = new Map(), remap = [], pos = [];
    for ( const p of this.v ) {
      const k = p.map( ( c ) => c.toFixed( 5 ) ).join();
      if ( ! key.has( k ) ) { key.set( k, pos.length / 3 ); pos.push( ...p ); }
      remap.push( key.get( k ) );
    }
    const index = this.f.map( ( t ) => t.map( ( i ) => remap[ i ] ) ).filter( ( t ) => t[ 0 ] !== t[ 1 ] && t[ 1 ] !== t[ 2 ] && t[ 0 ] !== t[ 2 ] ).flat();
    let g = new THREE.BufferGeometry();
    g.setAttribute( 'position', new THREE.Float32BufferAttribute( pos, 3 ) );
    g.setIndex( index );
    if ( flat ) g = g.toNonIndexed();
    g.computeVertexNormals();
    return g;
  }
}
