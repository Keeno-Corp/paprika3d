import * as SVG from 'three';

/**
 * Minimal materials module for the water harness: the templates import
 * `timeUniform` from here, and the harness needs one deck and one tile colour.
 * paprika3d: pass the stroked-toon / pixel-stroke look to get its toon
 * materials instead (same colours); the pixel preset keeps the standard ones.
 */
export const timeUniform = { value: 0 };

const std = (hex, opts = {}) =>
  new SVG.MeshStandardMaterial({
    color: new SVG.Color(hex),
    roughness: opts.roughness ?? 0.92,
    metalness: 0,
  });

export function createMaterials(look) {
  const make = look?.toon ? (hex) => look.toon(hex) : std;
  return {
    deck: make(0xb9b2a4),
    coping: make(0xe8e2d4),
    tile: look?.toon ? make(0x7fb3b5) : std(0x7fb3b5, { roughness: 0.6 }),
    tileDeep: make(0x2f5f66),
    skin: make(0xe8bd98),
    suit: make(0x2f7f8f),
    slabEdge: make(0x8b8b86),
  };
}
