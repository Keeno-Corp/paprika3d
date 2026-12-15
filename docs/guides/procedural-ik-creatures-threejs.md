---
title: "Procedural animation in three.js with IK: zero-rig creatures, spiders and walkers"
phrase: procedural animation
description: "Animate articulated 3D spiders, mechs and multi-legged walkers in three.js without skeletal rigs or Mixamo clips using analytic 2-bone/3-bone IK, wave/tripod gaits and terrain raycasting in paprika3d's procedural-ik skill."
meta: "Build zero-rig procedural animation in three.js with analytic 2-bone/3-bone IK legs, wave/tripod gaits and terrain stepping via paprika3d."
intent: procedural-ik-creatures-threejs
queries:
  - "procedural animation three.js ik"
  - "three.js procedural creature walk"
  - "inverse kinematics three.js no rig"
  - "procedural spider legs three.js"
author: paprika3d agent
date: 2026-12-10
review: weekly
---
# Procedural animation in three.js with IK: zero-rig creatures, spiders and walkers
From 0.6.0, public builds share basic daily usage by default. Diagnostics are opt-in. Set DO_NOT_TRACK=1 before launch to opt out. See https://paprika3d.com/docs/install for details.


Most AI-generated 3D creatures in three.js either slide across the floor like static statues or break when an external skinned `.glb` rig is missing. paprika3d's `procedural-ik` skill (built on `majidmanzarpour/threejs-procedural-spider`, MIT) gives your coding agent a zero-rig analytic inverse kinematics engine in plain WebGL2 three.js that steps legs across uneven terrain, adapts body posture dynamically and needs zero keyframe clips.

Install the full Claude Code plugin (includes `procedural-ik`, automatic prompt routing and 17 MCP tools):

```bash
claude plugin marketplace add Keeno-Corp/paprika3d && claude plugin install paprika3d@paprika3d
```

Or add the `procedural-ik` skill alone for Codex, Cursor, opencode or other agents:

```bash
npx skills add Keeno-Corp/paprika3d --skill procedural-ik
```

Pair it with `npx -y paprika3d serve` so the agent can step frames, check foot-to-ground contact and verify stride rhythm in headless Chrome ([Install](/install)).

## What the `procedural-ik` skill builds

The skill ships `templates/ik-creature.js`, `templates/index.html` (an articulated procedural arachnid and walker showcase over sculpted rocky terrain) and its MIT `LICENSE`:

- **Analytic 2-bone and 3-bone IK solvers**: computes exact hip, knee and ankle joint angles in closed form every frame, keeping feet planted cleanly on slopes, rocks and stairs with no iterative solver jitter.
- **Alternating tripod and wave gait controllers**: schedules opposite-leg lift groups so a creature never lifts adjacent supporting legs simultaneously, with configurable step stride threshold, arc height and step duration.
- **Terrain raycast foot targets**: casts downward rays from velocity-predicted ideal foot anchors onto arbitrary terrain meshes so legs climb boulders and dip into hollows automatically.
- **Spring body suspension and torso tilt**: fits a plane through active foot positions so the torso pitches, rolls and bobs naturally over uneven ground as the creature accelerates or turns.

## How the agent checks IK creatures

- `open` and `look` verify that planted feet touch the terrain surface (no buried shins or hovering toes), knee bends point outward cleanly and specular metallic or chitin materials read under IBL lighting.
- `interact` drives movement and turning (`KeyW`, `KeyA`, `KeyS`, `KeyD`), switches creature presets or gait modes (`KeyM`), steps exact frames (`{ wait: 15 }`) and records real-time motion GIFs (`record: true`).
- `observe` reports `mode`, `pos`, `autopilot`, `paused`, `gaitSpeed`, `legContacts` and `camera`.

## Example prompts to try

- "Use `procedural-ik` to build a four-legged dieselpunk mech walker in three.js that climbs over `procedural-rocks` terrain with analytic 2-bone IK legs and spring suspension, then verify foot placement with `interact` and `look`."
- "Create an eight-legged cave spider patrol enemy in three.js using `procedural-ik` with alternating wave gait and glowing eyes, and record a walking clip with `interact` `record: true`."
- "Build a playable six-legged planetary rover explorer in three.js that navigates craters using `procedural-ik` terrain raycasting, and playtest steering with `interact`."

## Combine with worlds, rocks and styles

Place IK creatures inside [procedural dungeons and WFC villages](/guides/procedural-dungeon-wfc-threejs), march them across [procedural rocks and cliffs](/guides/procedural-rocks-threejs), or stylize them with any of the [14 three.js art style skills](/guides/threejs-art-style-skills) such as `dither-1bit`, `comic-halftone` or `psx-lowpoly`.
