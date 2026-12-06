# Time of day and a Ghibli night

From ghibli-threejs's threejs-day-cycle-lighting and threejs-ghibli-night-mode, cut to the numbers that set the look.
The water, fish and lantern parts of the night skill are left out.

## One writer

`applySun(az, el)` writes the day state for that sun position, then the night blend on top, then weather on top.
The day cycle, a slider, the night toggle and a camera tour all call it, so nothing disagrees and nothing compounds.

- `sunDir = (sin a * cos e, sin e, -cos a * cos e)`; place the light up `sunDir` from a shadow focus point and aim its
  target there (move the focus with the view, snapped to 2 m, if the world is larger than the shadow frustum).
- `h = smoothstep(el, 4, 40)`: sun colour `lerp(0xff8a4a, noon, h)`; intensity `SUN * (.25 + .75 * smoothstep(el, 0, 25))`.
- Sky stops and the cloud mid and shade colours lerp toward the dusk palette by `1 - h`; fog toward `0xf0c49a` by
  `(1 - h) * .7`.
- Write `uSunDir`, `uSunColor` and `uSunLum` (luminance x intensity) on every call: the sky halo, clouds and toon ramp
  read them.
- The cycle: `phase = (phase + dt / 150 s) % 1`, `az = -75 + 230 * phase` degrees (east to west),
  `el = 3 + 70 * sin(pi * phase)`.
- For backlit shots keep the sun about 40 degrees to the side of the lens heading and about 30 degrees up, eased over a
  couple of seconds on the wrapped angle, changing sides only when it is more than 8 degrees from dead ahead.

Pitfalls: write absolute values from a stored base, never `x *= factor` inside a per-frame writer (a ray strength
reached 1e167). Several writers fighting over the sun (a cycle, a toggle that snaps it back to noon, a tour): one owner
writes the angles and calls `applySun`, the rest return early.

## Night as a blend

Night is a factor `k` (0 day, 1 night) and one `applyNight(k)` that lerps every live value from the day state toward
night constants, called from the same place the sun update runs. A bright, vibrant anime night, never black:

- Sky: zenith `0x1a1e5e` (deep indigo), mid `0x2f4c94` (a Ghibli night is bright blue), horizon `0x3f8a98` (teal, light
  enough for the treeline to read as a silhouette); fog `0x172642`. Extend the day sky shader and end with
  `mix(day, night, uNight)`.
- Moon: a painted disc (mottled maria from 2D fbm, a gentle limb falloff, a soft edge) about 10 degrees across, linear
  value .8-1.0 so it stays under the bloom threshold and the maria survive; a warm-silver halo carries the glow.
- Retarget the directional light to the moon, tinted `0xc9d6ff`, intensity at most about .55 (1/6 to 1/8 of the sun);
  above that, toon-ramped grass reads as daylight through a blue filter. The light uses `max(el, 10 degrees)`.
- Stars: one `THREE.Points` on the sky sphere, about 2600 dim static and 700 twinkling
  (`.55 + .45 * sin(t * 1.6 + phase)`), `gl_PointSize` at least about 2.4 px, a soft round alpha. A Milky Way band
  `exp(-d^2 / w^2)` (w about .13) brushed with fbm and split by a dark rift, about .075 linear.
- Light and grade: hemisphere `0x4a5cb0` / `0x54407a` at .6-.75 (a dark hex is tiny in linear space), a purple shadow
  fill, foliage SSS toward cool cyan `0x62e0f0`, the rim moon-blue. Grade: saturation up to about 1.28, mid-tones toward
  cool blue, shadows toward deep teal or purple, highlights toward silver; bloom threshold .85 linear, strength about .6.
- Exposure `lerp(.9, 1.15, k)` lifts the frame without new blooms (exposure comes after bloom); lower the moon disc to
  about .8 at the same time. Brightness comes from colour (lighter mid-blues), not from the moon.
- Night clouds go white fast: keep their lit colour in the mid-blues (`0xa3aed6`) and the moon glow narrow
  (`pow(nearMoon, 24)`).
- Warm pockets give the eye a focal point: a lit window, a lamp, fireflies. Create night lights at build time with
  intensity 0 and fade them with k: adding a `PointLight` later recompiles every patched material on that frame.

Check: drive `k` directly to 0 and 1 (through `setState`) and `look` at both; toggle day, night, day and confirm the day
values return exactly.
