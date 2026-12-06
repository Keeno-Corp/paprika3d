# Storybook vegetation at scale

From ghibli-threejs's threejs-procedural-vegetation, cut to what holds without its Blender pipeline. A Ghibli meadow is
dense, deep green and slightly oversized: blades and leaves big enough to read at 10 m, shrubs that rise out of the
grass, trees whose crowns read as one mass. Shade everything with `patch()` (wind, puff normals, SSS, flecks) and give
every swaying mesh a matching `customDepthMaterial`. Seed every random layout (`mulberry32` in `patch.js`).

## Instancing, culling, shadows

- One `InstancedMesh` per (species, 16-32 m cell); `computeBoundingSphere()` plus about .4-.5 m of padding for wind, so
  frustum culling works.
- Only instances inside the sun's shadow camera cast shadows; thousands of casting instances kill the shadow pass.
- LOD: keep whole cards or flowers by index decimation past about 33 m, never fragmented triangles.
- Far trees: lumpy icosphere blobs (`mergeVertices` before jittering), darker underneath, flecks, no shadows. Grass
  density falls off radially (`exp(-(d/11)^2)`), flowers sit inside noise-edged ellipses: no box boundaries.
- Thinning for weak GPUs: grass x.55 still reads as a meadow; a flower carpet reads thin below x.85.
- Measure with `perf` (`costs: true` lists triangles by named group; `variants` with `hide` times a species).

## Trees

- From a model: search `asset_search` first. Leaf cards need soft normals pointing outward from the crown and cards
  wound to agree, or `DoubleSide` flips half the sunlit cards dark. `addClusterCenters(geometry, 36)` gives baked
  foliage its clumps for puff normals. Dense crowns took 14-20 cm cards, not 8-14 cm.
- Hero trees that must read as one mass need cores at about .55 of the crown radius, normals bent downward so they shade
  as interior shadow. Smooth icosphere cores are the worst artefact: keep them at most .35 of the clump radius and buried.
- Built in code: lumpy core plus small leaf cards, the outline cut in the shader (`CANOPY_RIM`), a trunk with a flared
  base and three forks scaled `(g, h, g)`, `g = .75 + .05 h`, so no canopy floats on a stick.
- A new species as a shader: a sakura is the same tree with leaf colour swapped for two pinks (`0xf0a3bd`, `0xffe6ee`)
  mixed by object-space noise, about 10 % green kept, flecks off (their tint turns pink orange), SSS `0xffb8cc`, darker
  greyer bark `0x6e5a55`.
- Near trees that lose their slot to spacing are dropped, not drawn as blobs: "well spaced" means rejecting, not
  shrinking.

## Shrubs, flowers, water's edge

- Shrubs: 11-16 clumps in a (1, .8, 1) dome, about 1100 elliptic cards on the clumps' outward shells (normal = outward
  x.75 + up x.45 + noise, tips drooping 18 %), `clusterCenter` = clump centre, vertex colour deeper inside, yellow-green
  on sunny tips; about 900 triangles each. Bank shrubs are a walk along the bank every 3 m with jitter, scaled x1.45 or
  they vanish in .6 m grass.
- Wildflowers: shading relative to one head point (eye rings, throat, veins, translucency) in the fragment shader; white
  rays plus SSS bloom into blobs (daisy SSS about .22, albedo x.82). Flowers stand about .6 m: look down from 1.7 m.
- Bamboo beats a model when built in code: tapered culms with pale node bands, 40-60 cm lanceolate leaf sprays (real
  sizes vanish at 10 m).
- Falling sakura petals 3.5-4.5 cm (a real 1.5 cm petal is 3 px at 5 m), hidden from AO.
- Reeds by zone, lily pads on a polar grid with a curled rim; keep a lathe's normals (recomputing them on a non-indexed
  lathe gives facets).

## Check

From above: the meadow lush and deep green, no lime ground showing through. At eye level, 10 m away: blades, culms
and leaves still read; no balloon silhouettes. Shadows under trees move with the wind.
