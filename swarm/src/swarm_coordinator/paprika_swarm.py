"""Paprika Swarm: plug `paprika3d` into `swarm-coordinator` for 8–16 agent parallel 3D game builds.

Architecture:
1. Modular ES-module game scaffold (`index.html`, `src/main.js`, `src/state.js`, `src/registry.js`,
   `src/modules/<lane>.js`, `BRIEF.md`, `LOOK.md`, `DESIGN.md`, `CHARACTERS.md`, `game-tests.json`).
   Each worker owns its own disjoint `src/modules/<lane>.js` module (zero monolith merge conflicts).
2. Parallel Claude Code workers (`8` default, up to `16`) run in isolated worktrees via `run_swarm`
   with git-excluded `.claude/settings.local.json` coordinator hooks + `.mcp.json` (`paprika3d serve`).
3. Serialized `CheckpointMergeTrain` gates every commit with fail-closed `paprika3d check --ci`
   (asserting `game-tests.json` or `game-contract.json` exists so missing checks never exit 0).
4. After each parallel wave lands on green `swarm/integration`, one serialized Visual Critic / Judge
   inspects the integrated game against `BRIEF.md` / `LOOK.md` / `DESIGN.md`, tags the highest-scoring
   commit `paprika-swarm/best`, and fans out targeted Wave N+1 fix tasks to subsystem owners.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import hashlib
import itertools
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from swarm_coordinator.caller_repair import repair_landed_caller
from swarm_coordinator.structural_repair import StructuralRepairStore, StructuralRepairWatcher
from swarm_coordinator.decision_critic import grade_screenshots_with_decision_model, resolve_gemini_api_key
from swarm_coordinator.decision_wave import finish_decision_wave, record_wave_boundary
from swarm_coordinator.merge_train import CheckpointMergeTrain, ResolverCallback
from swarm_coordinator.paprika_checkpoint import append_spend_event, export_wave, read_spend_events, sum_spend_events
from swarm_coordinator.board import DeterministicBoard
from swarm_coordinator import event_contract, recovery, review, selective, policy as loop_policy
from swarm_coordinator.run_control import RunControl, contributions
from swarm_coordinator.sandbox import ExecResult, LocalWorktreeSandbox, SandboxBackend, SandboxHandle, SandboxPolicy, filter_sandbox_env
from swarm_coordinator.claude_oauth_config import maybe_isolated_claude_config_dir
from swarm_coordinator.structural_contract import reconcile_landed_contracts
from swarm_coordinator.swarm_runner import (
    WorkerTask,
    build_claude_worker_command,
    install_claude_worktree_hooks,
    parse_claude_json_usage,
    run_swarm,
)

DEFAULT_PAPRIKA_WORKERS = 8
MAX_PAPRIKA_WORKERS = 16
PAPRIKA_ADAPTER_ENV = (
    "PAPRIKA3D_BIN", "PAPRIKA3D_ENTERPRISE", "PAPRIKA3D_INFERENCE", "PAPRIKA3D_ALLOWED_HOSTS",
    "CLAUDE_CODE_USE_BEDROCK", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE",
    "CLAUDE_CODE_USE_VERTEX", "ANTHROPIC_VERTEX_PROJECT_ID", "CLOUD_ML_REGION", "GOOGLE_APPLICATION_CREDENTIALS",
)

_RE_SHARED_WRITE = re.compile(r"\bctx\.shared\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=(?!=)")
_RE_SHARED_READ = re.compile(r"\bctx\.shared\.([A-Za-z_$][A-Za-z0-9_$]*)(?!\s*=(?!=))")
_RE_STATE_WRITE = re.compile(r"\b(?:ctx\.)?state\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=(?!=)")
_BUILTIN_STATE_FIELDS = frozenset({"frame", "time", "ready", "phase", "score", "combo", "resources", "wave", "bounds", "player", "entities", "switches", "events", "meta", "_errors"})
_RE_EMIT_EVENT = re.compile(r"\bemitEvent\s*\(\s*['\"`]([A-Za-z0-9_.:-]+)['\"`]")
_RE_LISTEN_EVENT = re.compile(
    r"(?:\.kind\s*===?\s*['\"`]([A-Za-z0-9_.:-]+)['\"`]|case\s+['\"`]([A-Za-z0-9_.:-]+)['\"`]\s*:)"
)
_RE_MESH_NAME = re.compile(r"\.name\s*=\s*['\"`]([A-Za-z0-9_.:-]+)['\"`]")
_SINGLETON_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("camera.position", re.compile(r"\bcamera\.position\.(?:set|copy|x\s*=|y\s*=|z\s*=)")),
    ("camera.lookAt", re.compile(r"\bcamera\.lookAt\s*\(")),
    ("scene.background", re.compile(r"\bscene\.background\s*=(?!=)")),
    ("scene.fog", re.compile(r"\bscene\.fog\s*=(?!=)")),
    ("scene.environment", re.compile(r"\bscene\.environment\s*=(?!=)")),
    ("renderer.toneMappingExposure", re.compile(r"\brenderer\.toneMappingExposure\s*=(?!=)")),
)


def extract_js_bus_surface(source: str) -> dict[str, list[str]]:
    """Zero-dep static extraction of cross-lane runtime-bus contracts in a Paprika JS module."""
    text = source or ""
    shared_writes = sorted(set(_RE_SHARED_WRITE.findall(text)))
    shared_reads = sorted(set(_RE_SHARED_READ.findall(text)) - set(shared_writes))
    state_writes = sorted(set(_RE_STATE_WRITE.findall(text)) - _BUILTIN_STATE_FIELDS)
    events_emitted = sorted(set(_RE_EMIT_EVENT.findall(text)))
    events_listened = sorted({m[0] or m[1] for m in _RE_LISTEN_EVENT.findall(text) if (m[0] or m[1])})
    mesh_names = sorted(set(_RE_MESH_NAME.findall(text)))[:20]
    singletons = sorted(name for name, pat in _SINGLETON_PATTERNS if pat.search(text))
    return {
        "shared_writes": shared_writes[:24],
        "shared_reads": shared_reads[:24],
        "state_writes": state_writes[:16],
        "events_emitted": events_emitted[:24],
        "events_listened": events_listened[:24],
        "mesh_names": mesh_names,
        "singletons": singletons,
    }


def _collect_peer_js_surfaces(board: Any, agent_id: str) -> dict[str, dict[str, list[str]]]:
    """Read latest `js_bus` claim per peer agent from the shared SQLite board."""
    res = board.query_claims(topic="js_bus", limit=48)
    peers: dict[str, dict[str, list[str]]] = {}
    for item in res.get("claims", ()):
        aid = str(item.get("agent_id") or "")
        if not aid or aid == agent_id or aid in peers:
            continue
        raw = str(item.get("claim") or "")
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        if isinstance(parsed, dict):
            peers[aid] = parsed
    return peers


def format_js_bus_briefing(board: Any, agent_id: str) -> str:
    """Return a compact (<80 token) live peer contract index when peer lanes have published keys/events."""
    peers = _collect_peer_js_surfaces(board, agent_id)
    if not peers:
        return ""
    pub_shared: set[str] = set()
    pub_events: set[str] = set()
    pub_singletons: dict[str, list[str]] = {}
    pub_meshes: set[str] = set()
    for peer_id, surf in peers.items():
        pub_shared.update(surf.get("shared_writes") or ())
        pub_events.update(surf.get("events_emitted") or ())
        pub_meshes.update(surf.get("mesh_names") or ())
        for s in surf.get("singletons") or ():
            pub_singletons.setdefault(s, []).append(peer_id)

    if not (pub_shared or pub_events or pub_singletons):
        return ""
    sig = hashlib.sha1(
        json.dumps(
            [sorted(pub_shared), sorted(pub_events), sorted(pub_singletons.items())],
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:12]
    if not board.consume_alert_budget(agent_id, f"js_bus_index:{sig}", max_count=1):
        return ""

    lines = ["[Swarm Bus | live peer contracts]"]
    if pub_shared:
        lines.append(f"- ctx.shared keys published: {', '.join(sorted(pub_shared)[:12])}")
    if pub_events:
        lines.append(f"- emitEvent tags published: {', '.join(sorted(pub_events)[:12])}")
    if pub_singletons:
        owners = ", ".join(f"{k}({v[0]})" for k, v in sorted(pub_singletons.items())[:6])
        lines.append(f"- Three.js singletons already owned: {owners} (avoid clobbering)")
    if pub_meshes:
        lines.append(f"- Named scene objects: {', '.join(sorted(pub_meshes)[:10])}")
    return "\n".join(lines)


def sync_js_bus_claims(board: Any, agent_id: str, path: str, content: str | None) -> str:
    """Record a worker's JS runtime-bus surface on the board and return only actionable conflict/mismatch alerts."""
    norm = str(path or "").replace("\\", "/")
    if not norm.endswith(".js") or not content:
        return ""
    if "src/modules/" not in norm and not norm.endswith("src/state.js"):
        return ""

    surface = extract_js_bus_surface(content)
    if any(surface.values()):
        compact = json.dumps(surface, separators=(",", ":"))
        if len(compact) > 395:
            trimmed = {k: v[:6] for k, v in surface.items()}
            compact = json.dumps(trimmed, separators=(",", ":"))[:395]
        board.record_claim(agent_id, "js_bus", compact, paths=[norm], evidence=norm)

    alerts: list[str] = []
    # 0. Self-contained single-lane checks (run even before any peer has written)
    is_cam_owner = any(tok in agent_id for tok in ("lighting-look", "camera-feel", "surgeon", "solo"))
    for s in surface.get("singletons") or ():
        if s in ("camera.position", "camera.lookAt") and not is_cam_owner:
            key = f"js_bus_cam_auth:{s}"
            if board.consume_alert_budget(agent_id, key, max_count=1):
                alerts.append(
                    f"- Camera authority violation: `{s}` is owned exclusively by `lighting-look` / `camera-feel`; "
                    f"do not move the camera from `{agent_id}`."
                )

    if re.search(r"backdrop-filter|tilt-shift-vignette", content or "", re.IGNORECASE):
        key = f"js_bus_css_overlay:{norm}"
        if board.consume_alert_budget(agent_id, key, max_count=1):
            alerts.append(
                "- Visual tripwire: avoid full-screen CSS `backdrop-filter` / vignette overlay divs over the WebGL canvas "
                "(paprika3d flags persistent canvas-covering divs as blocking overlays); instead register a real WebGL post-pass "
                "via `ctx.setRenderPass((ctx) => composer.render())` using `EffectComposer` + `RenderPass` + `ShaderPass` + `OutputPass` "
                "(`three/addons/postprocessing/OutputPass.js` MUST be the final pass so ACES tone mapping & sRGB apply)."
            )
    if "EffectComposer" in (content or "") and "OutputPass" not in (content or ""):
        key = f"js_bus_output_pass:{norm}"
        if board.consume_alert_budget(agent_id, key, max_count=1):
            alerts.append(
                "- Visual tripwire: Three.js r170 `EffectComposer` requires `OutputPass` (`three/addons/postprocessing/OutputPass.js`) "
                "as the final pass (`composer.addPass(new OutputPass())`) so ACES tone mapping and sRGB output color space apply."
            )
    if "CanvasTexture" in (content or "") and "SRGBColorSpace" not in (content or ""):
        key = f"js_bus_srgb:{norm}"
        if board.consume_alert_budget(agent_id, key, max_count=1):
            alerts.append(
                "- Visual tripwire: tag every `THREE.CanvasTexture` with `.colorSpace = ctx.THREE.SRGBColorSpace` "
                "so textures do not render washed out."
            )
    if "world-terrain" in agent_id and re.search(r"\b(skybox|skydome|addSkybox|addSkyDome)\b", content or "", re.IGNORECASE):
        key = f"js_bus_sky_owner:{norm}"
        if board.consume_alert_budget(agent_id, key, max_count=1):
            alerts.append(
                "- Sky authority violation: do NOT create a `skybox` / `skyDome` mesh in `world-terrain` — "
                "sky, `scene.background`, and fog are owned exclusively by `lighting-look` (a terrain skybox clobbers the sky palette and triggers false camera occlusion)."
            )

    peers = _collect_peer_js_surfaces(board, agent_id)
    if peers:
        pub_shared: set[str] = set()
        pub_events: set[str] = set()
        peer_singletons: dict[str, list[str]] = {}
        peer_state_writers: dict[str, list[str]] = {}
        for peer_id, surf in peers.items():
            pub_shared.update(surf.get("shared_writes") or ())
            pub_events.update(surf.get("events_emitted") or ())
            for s in surf.get("singletons") or ():
                peer_singletons.setdefault(s, []).append(peer_id)
            for sf in surf.get("state_writes") or ():
                peer_state_writers.setdefault(sf, []).append(peer_id)

        # 1. Singleton clobbers (two lanes both mutating camera/fog/background/exposure)
        for s in surface.get("singletons") or ():
            if s in ("camera.position", "camera.lookAt") and not is_cam_owner:
                continue
            if s in peer_singletons:
                owners = ", ".join(sorted(peer_singletons[s])[:3])
                key = f"js_bus_singleton:{s}:{owners}"
                if board.consume_alert_budget(agent_id, key, max_count=1):
                    alerts.append(f"- Singleton conflict: `{s}` is also written by {owners}; avoid clobbering it.")

        # 1b. Dual-writer conflicts on custom `state.<field>` (prevents schema clobbers like activeCrates)
        for sf in surface.get("state_writes") or ():
            if sf in peer_state_writers:
                owners = ", ".join(sorted(peer_state_writers[sf])[:3])
                key = f"js_bus_state_writer:{sf}:{owners}"
                if board.consume_alert_budget(agent_id, key, max_count=1):
                    alerts.append(
                        f"- Dual state writer conflict: `state.{sf}` is already written by {owners}; "
                        f"use a separate state key or preserve their object schema."
                    )

        # 2. Dangling ctx.shared reads when peers have published shared keys
        unmatched_shared = sorted(set(surface.get("shared_reads") or ()) - pub_shared - set(surface.get("shared_writes") or ()))
        if unmatched_shared and pub_shared:
            key = f"js_bus_shared:{','.join(unmatched_shared[:4])}:{','.join(sorted(pub_shared)[:4])}"
            if board.consume_alert_budget(agent_id, key, max_count=1):
                alerts.append(
                    f"- Unmatched ctx.shared reads ({', '.join(unmatched_shared[:5])}); "
                    f"peers currently publish: {', '.join(sorted(pub_shared)[:10])}."
                )

        # 3. Dangling event listeners when peers have published emitEvent tags
        unmatched_events = sorted(set(surface.get("events_listened") or ()) - pub_events - set(surface.get("events_emitted") or ()))
        if unmatched_events and pub_events:
            key = f"js_bus_events:{','.join(unmatched_events[:4])}:{','.join(sorted(pub_events)[:4])}"
            if board.consume_alert_budget(agent_id, key, max_count=1):
                alerts.append(
                    f"- Unmatched event listeners ({', '.join(unmatched_events[:5])}); "
                    f"peers emit: {', '.join(sorted(pub_events)[:10])}."
                )

    if not alerts:
        return ""
    return "[Swarm Bus | cross-lane contract warning]\n" + "\n".join(alerts)


@dataclass(frozen=True)
class PaprikaLane:
    """One disjoint subsystem lane in a modular three.js game."""

    lane_id: str
    title: str
    owned_paths: tuple[str, ...]
    responsibility: str


# First 8 lanes run by default; lanes 9..16 activate smoothly when workers > 8 (up to 16).
PAPRIKA_LANES: tuple[PaprikaLane, ...] = (
    PaprikaLane(
        lane_id="world-terrain",
        title="World, Ground, Arena/Platforms & Static Architecture",
        owned_paths=("src/modules/world-terrain.js",),
        responsibility="Build the primary ground/court/arena, elevation, tiered platforms, boundaries, arches/landmarks, and ALL static environment structures specified in `BRIEF.md` and `SCENE_BOM` (all meshes named, castShadow/receiveShadow set, textured with `tex.noise`/`tex.wood`/`tex.bricks` using `color: 0xffffff` so textures are never darkened). NEVER add a `skybox`/`skyDome` mesh here (sky and fog belong exclusively to `lighting-look`); tag foreground occluder meshes with `mesh.userData.occluder = true` and call `ctx.refreshWorld()`.",
    ),
    PaprikaLane(
        lane_id="player-controls",
        title="Player Avatar, Equipment & Input Controls",
        owned_paths=("src/modules/player-controls.js",),
        responsibility="Build the named primary subject mesh (`player`, loading any hero GLB via `ctx.loadGLB` + `gltf.fitHeight(targetH)` with strictly uniform scale on an outer pivot Group — NEVER mutate inner bone/SkinnedMesh scales or apply non-uniform squash-and-stretch to a rigged GLB!), wire snappy responsive controls (<= 4-frame ramp) and core movement/action/jump-combo mechanics via `onInput` and `step(ctx, dt)`, and update `ctx.state.player` & `ctx.state.cameraRig.target`.",
    ),
    PaprikaLane(
        lane_id="entities-ai",
        title="Dynamic Opponents, NPCs, Collectibles & Enemies",
        owned_paths=("src/modules/entities-ai.js",),
        responsibility="Spawn and update dynamic named entities (opponents, collectibles, NPCs, enemies, interactive props) using canonical `PINOUT` constructors from `src/state.js` and deterministic `Math.random` behavior. NEVER duplicate static terrain or architecture owned by `world-terrain`.",
    ),
    PaprikaLane(
        lane_id="gameplay-loop",
        title="Core Rules, Objectives, Win/Loss & Scoring",
        owned_paths=("src/modules/gameplay-loop.js",),
        responsibility="Implement scoring, rallies/combos, objectives, pickup/combat/match rules using `PINOUT` constructors from `src/state.js`, win/loss transitions, and restart handling in `ctx.state` (keeping `state.phase === 'playing'` during active play; store sub-states in `state.subphase`).",
    ),
    PaprikaLane(
        lane_id="lighting-look",
        title="Lighting, Sky, Camera Framing & WebGL Post-Processing",
        owned_paths=("src/modules/lighting-look.js",),
        responsibility="Apply `LOOK.md` palette (preserve vivid sky hexes without muddy haze), directional key/fill/rim lights, tightly fitted shadows, fog/sky backdrop, tune `ctx.state.cameraRig` (offset, FOV, damping; leave `ditherOcclusion` enabled and reuse host `ctx.applyDitherOcclusion(mat)` + `ctx.world.occluders` for screen-door fade instead of replacing `onBeforeCompile`), and register WebGL post-processing (`EffectComposer` + `RenderPass` + `ShaderPass` + final `OutputPass` from `three/addons/postprocessing/OutputPass.js`) using `ctx.setRenderPass(fn)`.",
    ),
    PaprikaLane(
        lane_id="hud-menus",
        title="HUD, Scoreboard, Controls & Styled Overlays",
        owned_paths=("src/modules/hud-menus.js",),
        responsibility="Render crisp genre-authentic HUD counters, scoreboard/combo cues, non-truncated controls legend, and win/loss banner inside `#hud` without blocking frame-1 play (NEVER add RPG HP bars or minimaps unless `BRIEF.md` asks for them).",
    ),
    PaprikaLane(
        lane_id="audio-juice",
        title="Synthesized WebAudio SFX & Hit/Action Juice",
        owned_paths=("src/modules/audio-juice.js",),
        responsibility="Add lightweight procedural WebAudio SFX (graceful headless fallback) plus micro-shake, scale-pop, and particle feedback on state events.",
    ),
    PaprikaLane(
        lane_id="tests-perf",
        title="Playability Checks, `window.__game` & Perf Hygiene",
        owned_paths=("src/modules/tests-perf.js", "game-tests.json"),
        responsibility="Maintain deterministic `game-tests.json` keypoints (every keypoint MUST include `\"state\": {}` as an object plus `id`, `title`, `frames`, `actions`, `expect`) covering boot, controls, and scoring/action state transitions, plus triangle/draw-call hygiene.",
    ),
    # Lanes 9..16 for 9..16 parallel worker scaling
    PaprikaLane(
        lane_id="vfx-particles",
        title="Particles, Trails & Environmental VFX",
        owned_paths=("src/modules/vfx-particles.js",),
        responsibility="Add pooled instanced particles (steam puffs, paper confetti, spell sparks, dust trails) staged after frame 1.",
    ),
    PaprikaLane(
        lane_id="camera-feel",
        title="Camera Rig, Framing, Tilt-Shift & Zoom",
        owned_paths=("src/modules/camera-feel.js",),
        responsibility="Refine isometric/tilt-shift framing, smooth follow/pan/zoom, aspect-safe bounds, and micro trauma shake without jitter.",
    ),
    PaprikaLane(
        lane_id="props-env",
        title="Dressing Props, Trees, Buildings & Landmarks",
        owned_paths=("src/modules/props-env.js",),
        responsibility="Populate detailed secondary props (trees, stations, rocks, ruins, banners) using instanced meshes with distinct silhouettes.",
    ),
    PaprikaLane(
        lane_id="characters-cast",
        title="Secondary Characters, Bosses & Hero Animations",
        owned_paths=("src/modules/characters-cast.js",),
        responsibility="Build articulated procedural animations (bob, stride, attack swing, wheel spin, flag flutter) for hero and cast.",
    ),
    PaprikaLane(
        lane_id="level-layout",
        title="Routes, Biomes, Lanes & Encounter Waves",
        owned_paths=("src/modules/level-layout.js",),
        responsibility="Author structured level geometry/waypoints (track loops & switches, resource nodes & choke points, dungeon rooms & shrines).",
    ),
    PaprikaLane(
        lane_id="shader-post",
        title="Stylized Shading, Outlines & Depth-of-Field Feel",
        owned_paths=("src/modules/shader-post.js",),
        responsibility="Apply lightweight custom material tweaks (tilt-shift vignette/blur feel, folded-paper crease normals, dungeon torchlight flicker).",
    ),
    PaprikaLane(
        lane_id="tutorial-onboarding",
        title="Diegetic Controls Hints & First-10-Seconds Polish",
        owned_paths=("src/modules/tutorial-onboarding.js",),
        responsibility="Add unobtrusive diegetic markers, waypoint rings, and compact keybind badges so controls read at a glance without modal blockers.",
    ),
    PaprikaLane(
        lane_id="perf-polish",
        title="Instancing, Shadow Fit & Draw-Call Optimization",
        owned_paths=("src/modules/perf-polish.js",),
        responsibility="Audit geometry sharing, shadow camera bounds, and cleanup hooks to stay well inside desktop/headless budgets.",
    ),
)

PAPRIKA_GAME_PRESETS: dict[str, dict[str, str]] = {
    "tilt-shift-train": {
        "title": "Mini Tilt-Shift Train",
        "prompt": (
            "A charming miniature tilt-shift 3D train game on a sunlit toy tabletop diorama. "
            "Drive and route a glossy steam locomotive pulling colorful passenger/cargo cars around a looping "
            "wooden-bridge and alpine-tunnel track network with interactive track switches (Space / 1-3 keys or click), "
            "speed throttle (ArrowUp/ArrowDown or W/S), station cargo pickups, steam puffs, tiny pine trees, "
            "red-roofed village houses, and warm golden-hour miniature depth-of-field tilt-shift framing."
        ),
        "look": (
            "Warm golden-hour miniature diorama palette: cream sky (#f4ebd0), sage meadow (#6e9c58), "
            "terracotta roofs (#c9563c), brass & crimson locomotive (#b83227, #e0a938), dark walnut sleepers (#4a3222). "
            "High-angle 42-degree orthographic-feel telephoto camera with crisp sunlit shadows and subtle tilt-shift edge vignette."
        ),
        "design": (
            "Core loop: throttle the miniature train (ArrowUp/ArrowDown), toggle track switches (Space / Digit1-Digit3) "
            "to route between Timber Mill, Alpine Village, and Harbor Station, pick up and deliver colored cargo crates "
            "before station timers expire to build score and combo multipliers; avoid colliding with derail bumpers."
        ),
    },
    "papercraft-rts": {
        "title": "Papercraft RTS",
        "prompt": (
            "A tactile folded-paper / origami 3D real-time strategy game on a layered corrugated-cardboard tabletop battlefield. "
            "Select and command squads of folded-paper knights, archers, and origami catapults (WASD/Arrows pan camera, "
            "left-click select / right-click or Space order attack-move, Digit1-Digit3 train units at the Paper Keep), "
            "gather folded gold origami stars from paper-crystal nodes, capture 3 paper Watchtowers, and defeat rival crimson paper squads."
        ),
        "look": (
            "Crisp handmade papercraft aesthetic: matte off-white cardstock (#f5f0e1), kraft cardboard cliffs (#c49a6c), "
            "cobalt player faction (#2f6690), crimson enemy faction (#c14953), sage folded-paper pines (#52796f), "
            "faceted flat-shaded low-poly folds with warm studio rim lighting and soft paper-cutout contact shadows."
        ),
        "design": (
            "Core loop: pan camera (WASD/Arrows), train paper units (Digit1 Knight, Digit2 Archer, Digit3 Catapult) using gathered paper-gold, "
            "select units (click or Tab) and issue move/attack orders (Space / click target) to capture the 3 neutral/enemy Watchtowers "
            "and destroy the Crimson Paper Citadel."
        ),
    },
    "diablo-rpg": {
        "title": "Diablo-Style Dungeon RPG",
        "prompt": (
            "A moody isometric dark-fantasy action RPG set in a torchlit stone crypt courtyard. "
            "Move a cloaked knight hero (WASD / Arrow keys), slash with melee cleave (Space / left-click), "
            "cast a fiery nova skill (KeyQ) and dash-roll (ShiftLeft / KeyE) against waves of skeleton warriors and a Crypt Warden boss, "
            "collecting glowing gold piles, ruby health orbs, and rarity-colored loot chests with floating damage/pickup feedback and an ornate Gothic red/blue HP/mana orb HUD."
        ),
        "look": (
            "Atmospheric dark-fantasy isometric palette: obsidian dungeon shadows (#121018), weathered slate flagstones (#323442), "
            "warm flickering amber torchlight (#ff9233), crimson health/blood accents (#c92a2a), arcane sapphire mana (#228be6), "
            "and gold legendary loot beams (#ffd43b). Steep 48-degree isometric follow camera with dramatic point-light falloff."
        ),
        "design": (
            "Core loop: explore stone crypt chambers (WASD/Arrows), defeat skeleton packs with cleave (Space), fire nova (KeyQ), "
            "and dash (KeyE), pick up health orbs and glowing loot drops to level up attack power, clear 3 waves, and defeat the Crypt Warden boss."
        ),
    },
}


def _git(cwd: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=check,
    )


def validate_worker_count(workers: int) -> int:
    n = int(workers)
    if n < 1 or n > MAX_PAPRIKA_WORKERS:
        raise ValueError(f"Paprika Swarm workers must be between 1 and {MAX_PAPRIKA_WORKERS} (got {workers}).")
    return n


def build_paprika_test_cmd(
    *,
    paprika_bin: str = "npx -y paprika3d",
    url: str = "index.html",
    syntax_check: bool = True,
    external_contract: Path | None = None,
    require_checks: bool = True,
) -> str:
    """Fail-closed merge-train verification command for Paprika Swarm games.

    Explicitly requires `game-tests.json` or `game-contract.json` because `paprika3d check --ci`
    exits 0 with 'No saved checks' when neither file exists.
    """
    parts: list[str] = []
    if syntax_check:
        parts.append(
            "node -e \"const fs=require('fs'),cp=require('child_process');"
            "for(const f of ['src/main.js','src/state.js','src/registry.js']){if(fs.existsSync(f))cp.execFileSync(process.execPath,['--check',f]);}"
            "if(fs.existsSync('src/modules')){for(const f of fs.readdirSync('src/modules').filter(x=>x.endsWith('.js'))){"
            "cp.execFileSync(process.execPath,['--check','src/modules/'+f]);}}\""
        )
    contract_arg = ""
    if external_contract is None:
        parts.append("(test -f game-tests.json || test -f game-contract.json)")
    else:
        contract = shlex.quote(str(external_contract.resolve()))
        parts.append(f"test -r {contract}")
        contract_arg = f" --contract {contract} --strict"
    check = f"{paprika_bin} check --cwd . --url {shlex.quote(url)} --ci --json{contract_arg}"
    if external_contract is None and not require_checks:
        # shortcut: a game that came with no saved checks merges on syntax alone, and the critic judges each wave.
        # The checks gate every merge as soon as a worker adds them.
        parts[-1] = f"if test -f game-tests.json || test -f game-contract.json; then {check}; fi"
    else:
        parts.append(check)
    return " && ".join(parts)


def install_paprika_worktree_mcp(
    worktree: Path,
    git_common_dir: Path,
    *,
    paprika_cmd: Sequence[str] = ("npx", "-y", "paprika3d", "serve"),
    shared_node_modules: Path | None = None,
) -> Path:
    """Write a git-excluded `.mcp.json` giving a worker worktree its own `paprika3d` MCP server."""
    exclude_file = git_common_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    lines = set(existing.splitlines())
    additions = [p for p in (".mcp.json", "paprika3d/", "paprika-loop/", "paprika-swarm/", "node_modules/") if p not in lines]
    if additions:
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude_file.write_text(existing + prefix + "\n".join(additions) + "\n", encoding="utf-8")

    # Symlink shared node_modules into linked worktree so Three.js importmap works with zero duplicate installs
    nm_src = shared_node_modules or (git_common_dir.parent / "node_modules")
    nm_dst = worktree / "node_modules"
    if nm_src.is_dir() and not nm_dst.exists() and not nm_dst.is_symlink():
        try:
            nm_dst.symlink_to(nm_src.resolve())
        except OSError:
            pass

    cmd_list = list(paprika_cmd)
    if not cmd_list:
        raise ValueError("paprika_cmd must be non-empty")
    mcp_payload = {
        "mcpServers": {
            "paprika3d": {
                "command": cmd_list[0],
                "args": cmd_list[1:],
            }
        }
    }
    target = worktree / ".mcp.json"
    target.write_text(json.dumps(mcp_payload, indent=2) + "\n", encoding="utf-8")
    return target


def _render_module_stub(lane: PaprikaLane) -> str:
    if lane.lane_id == "lighting-look":
        return (
            "// Made with paprika3d · https://paprika3d.com\n"
            "// Paprika Swarm lane: lighting-look (Lighting, Camera, Atmosphere & Shader Look)\n"
            "// Seeded with working EffectComposer + RenderPass + OutputPass baseline so Frame 0 already has active post-processing.\n\n"
            "import * as StateMod from '../state.js';\n"
            "import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';\n"
            "import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';\n"
            "import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';\n\n"
            "let composer = null;\n\n"
            "export default {\n"
            "  id: \"lighting-look\",\n"
            "  init(ctx) {\n"
            "    const { THREE, renderer, scene, camera } = ctx;\n"
            "    const pal = StateMod.PALETTE || {};\n"
            "    const skyHex = pal.sky || '#cfe4f7';\n"
            "    const fogHex = pal.fog || skyHex;\n"
            "    scene.background = new THREE.Color(skyHex);\n"
            "    scene.fog = new THREE.FogExp2(fogHex, 0.012);\n"
            "    scene.environmentIntensity = 0.28;\n"
            "    composer = new EffectComposer(renderer);\n"
            "    composer.addPass(new RenderPass(scene, camera));\n"
            "    composer.addPass(new OutputPass());\n"
            "    ctx.setRenderPass(() => { if (composer) composer.render(); });\n"
            "    window.addEventListener('resize', () => {\n"
            "      if (composer) composer.setSize(window.innerWidth, window.innerHeight);\n"
            "    });\n"
            "  },\n"
            "  step(ctx, dt) {},\n"
            "  onInput(ctx, input) {},\n"
            "  observe(ctx) {\n"
            "    return { postPassActive: Boolean(composer) };\n"
            "  },\n"
            "};\n"
        )
    return (
        f"// Made with paprika3d · https://paprika3d.com\n"
        f"// Paprika Swarm lane: {lane.lane_id} ({lane.title})\n"
        f"// Responsibility: {lane.responsibility}\n\n"
        f"export default {{\n"
        f"  id: {json.dumps(lane.lane_id)},\n"
        f"  init(ctx) {{\n"
        f"    // Add named THREE.Object3D meshes to ctx.scene and initialize lane state.\n"
        f"  }},\n"
        f"  step(ctx, dt) {{\n"
        f"    // Advance deterministic simulation using dt (<=0.1s) and Math.random().\n"
        f"  }},\n"
        f"  onInput(ctx, input) {{\n"
        f"    // React to {{ key, down }} or mouse/action inputs routed through window.__game.act.\n"
        f"  }},\n"
        f"  observe(ctx) {{\n"
        f"    return {{}};\n"
        f"  }},\n"
        f"}};\n"
    )


_INDEXED_ASSET_EXTS = frozenset({".glb", ".gltf", ".usdz", ".hdr", ".exr", ".png", ".jpg", ".jpeg", ".webp"})


def _build_asset_manifest(root: Path) -> dict[str, str]:
    """Index `assets/` (models, HDRIs, PBR textures) with stem-affinity keys so workers never 404 hashed names."""
    asset_manifest: dict[str, str] = {}
    assets_dir = root / "assets"
    if not assets_dir.is_dir():
        return asset_manifest
    for asset_file in sorted(assets_dir.rglob("*")):
        if not asset_file.is_file() or asset_file.suffix.lower() not in _INDEXED_ASSET_EXTS:
            continue
        rel = asset_file.relative_to(root).as_posix()
        name = asset_file.name
        stem = asset_file.stem
        base_stem = re.sub(r"-[0-9a-f]{5,}$", "", stem, flags=re.IGNORECASE)
        asset_manifest.setdefault(rel, rel)
        if asset_file.parent != assets_dir:
            parent_name = asset_file.parent.name
            asset_manifest.setdefault(f"{parent_name}/{name}", rel)
            asset_manifest.setdefault(f"{parent_name}/{stem}", rel)
        asset_manifest.setdefault(name, rel)
        asset_manifest.setdefault(stem, rel)
        asset_manifest.setdefault(f"{base_stem}{asset_file.suffix}", rel)
        asset_manifest.setdefault(base_stem, rel)
    return asset_manifest


def _find_branch_worktree(repo_root: Path, branch: str) -> Path | None:
    """Return the checked-out worktree path for `branch`, or None if not checked out."""
    res = _git(repo_root, "worktree", "list", "--porcelain")
    if res.returncode != 0:
        return None
    target_ref = f"refs/heads/{branch}"
    cur_wt: Path | None = None
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            cur_wt = Path(line[len("worktree "):].strip())
        elif line.startswith("branch ") and cur_wt is not None:
            if line[len("branch "):].strip() == target_ref:
                return cur_wt
        elif not line.strip():
            cur_wt = None
    return None


def _reset_integration_branch(root: Path, integration_branch: str, target_sha: str, *, int_wt: Path | None = None) -> bool:
    """Move `integration_branch` to `target_sha` even when checked out in a linked worktree."""
    if int_wt is not None and int_wt.is_dir():
        cur_branch = _git(int_wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if cur_branch == integration_branch:
            r = _git(int_wt, "reset", "--hard", target_sha)
            if r.returncode == 0:
                return True
    r = _git(root, "branch", "-f", integration_branch, target_sha)
    if r.returncode == 0:
        return True
    wt_list = _git(root, "worktree", "list", "--porcelain")
    cur_wt: Path | None = None
    for line in wt_list.stdout.splitlines():
        if line.startswith("worktree "):
            cur_wt = Path(line.split(" ", 1)[1].strip())
        elif line.startswith("branch refs/heads/") and line.split("branch refs/heads/", 1)[1].strip() == integration_branch:
            if cur_wt is not None and cur_wt.is_dir():
                return _git(cur_wt, "reset", "--hard", target_sha).returncode == 0
    return False


def _sync_asset_manifest_on_branch(repo_root: Path, branch: str) -> dict[str, str]:
    """Rebuild `assets.json` and inline `ASSET_MANIFEST` in `src/main.js` on `branch` after Stage 0 downloads assets."""
    root = Path(repo_root).resolve()
    if _git(root, "rev-parse", "--verify", branch).returncode != 0:
        return {}
    existing_wt = _find_branch_worktree(root, branch)
    temp_wt: Path | None = None
    wt = existing_wt
    if wt is None:
        temp_wt = root / ".git" / "swarm-coordinator" / f"asset-sync-{int(time.time() * 1000)}"
        temp_wt.parent.mkdir(parents=True, exist_ok=True)
        add_res = _git(root, "worktree", "add", str(temp_wt), branch)
        if add_res.returncode != 0:
            return {}
        wt = temp_wt
    try:
        manifest = _build_asset_manifest(wt)
        if not manifest:
            return {}
        changed: list[str] = []
        assets_json = wt / "assets.json"
        new_assets_json = json.dumps(manifest, indent=2) + "\n"
        if not assets_json.is_file() or assets_json.read_text(encoding="utf-8", errors="replace") != new_assets_json:
            assets_json.write_text(new_assets_json, encoding="utf-8")
            changed.append("assets.json")
        main_js = wt / "src" / "main.js"
        if main_js.is_file():
            src_txt = main_js.read_text(encoding="utf-8", errors="replace")
            replacement = f"const ASSET_MANIFEST = {json.dumps(manifest)};"
            updated_txt, n_sub = re.subn(
                r"^const ASSET_MANIFEST = \{.*?\};$",
                lambda _m: replacement,
                src_txt,
                count=1,
                flags=re.MULTILINE,
            )
            if n_sub > 0 and updated_txt != src_txt:
                main_js.write_text(updated_txt, encoding="utf-8")
                changed.append("src/main.js")
        if changed:
            _git(wt, "add", "--", *changed)
            _git(
                wt,
                "-c", "user.name=Paprika Swarm",
                "-c", "user.email=paprika-swarm@local",
                "commit", "-m", "chore(assets): refresh ASSET_MANIFEST after Stage 0 pre-production",
            )
        return manifest
    finally:
        if temp_wt is not None:
            _git(root, "worktree", "remove", "--force", str(temp_wt))


def _has_paprika_make_sheets(root: Path) -> bool:
    """Return True when the folder already has genuine `paprika-make` sheets (`LOOK.md` Checks + `CHARACTERS.md` Sources or `LOOK.png`)."""
    if (root / "refs" / "sheets" / "LOOK.png").is_file():
        return True
    brief = root / "BRIEF.md"
    look = root / "LOOK.md"
    chars = root / "CHARACTERS.md"
    design = root / "DESIGN.md"
    if not all(p.is_file() and p.stat().st_size > 20 for p in (brief, look, chars, design)):
        return False
    look_txt = look.read_text(encoding="utf-8", errors="replace")
    chars_txt = chars.read_text(encoding="utf-8", errors="replace")
    return ("## Checks" in look_txt) and ("Source:" in chars_txt or "picked by" in chars_txt or "assets/" in chars_txt)


def _ensure_paprika_helpers(repo_root: Path, paprika_root: Path | str | None) -> list[str]:
    """Copy `fx.js` and `geo.js` from a local `paprika3d` checkout so cold-start runs never 404 `../../fx.js`."""
    if not paprika_root:
        nm_pkg = repo_root / "node_modules" / "paprika3d"
        if not nm_pkg.is_dir():
            return []
        paprika_root = nm_pkg
    proot = Path(paprika_root).resolve()
    copied: list[str] = []
    candidates = {
        "fx.js": (proot / "fx" / "dist" / "fx.js", proot / "fx.js"),
        "geo.js": (proot / "geo" / "dist" / "geo.js", proot / "geo.js"),
    }
    for name, paths in candidates.items():
        dst = repo_root / name
        if dst.is_file():
            continue
        for src in paths:
            if src.is_file():
                shutil.copy2(src, dst)
                copied.append(name)
                break
    return copied


def scaffold_paprika_game(
    repo_root: Path | str,
    *,
    title: str,
    prompt: str,
    workers: int = DEFAULT_PAPRIKA_WORKERS,
    look_notes: str = "",
    design_notes: str = "",
    preset: str | None = None,
    preserve_existing_sheets: bool = True,
    paprika_root: Path | str | None = None,
    init_git: bool = True,
) -> dict[str, Any]:
    """Create a modular ES-module three.js game repo ready for 8–16 parallel Paprika Swarm agents."""
    n_workers = validate_worker_count(workers)
    if preset:
        if preset not in PAPRIKA_GAME_PRESETS:
            raise ValueError(f"Unknown preset {preset!r}; choose from {sorted(PAPRIKA_GAME_PRESETS)}")
        p = PAPRIKA_GAME_PRESETS[preset]
        title = title or p["title"]
        prompt = prompt or p["prompt"]
        look_notes = look_notes or p["look"]
        design_notes = design_notes or p["design"]

    root = Path(repo_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    active_lanes = PAPRIKA_LANES[:n_workers]

    if init_git and not (root / ".git").exists():
        _git(root, "init", "-b", "main", check=True)
        _git(root, "config", "user.email", "paprika-swarm@local")
        _git(root, "config", "user.name", "Paprika Swarm")

    # .gitignore keeps screenshots/runs, generated helper copies, and node_modules out of git while preserving `paprika3d/sourcing.json`, `refs/`, and `assets/`
    gitignore = root / ".gitignore"
    kept_ignores = gitignore.read_text(encoding="utf-8").rstrip() + "\n" if gitignore.is_file() else ""
    gitignore.write_text(
        kept_ignores + "node_modules/\npaprika3d/runs/\npaprika3d/state.json\npaprika3d/*.png\npaprika-loop/\npaprika-swarm/\n.mcp.json\n.claude/settings.local.json\ngeo.js\nfx.js\nfx.d.ts\nnavmesh.js\n",
        encoding="utf-8",
    )

    # Stem-affinity asset manifest (`assets.json`) so workers never 404 hashed GLBs, HDRIs, or PBR textures
    _ensure_paprika_helpers(root, paprika_root)
    asset_manifest = _build_asset_manifest(root)
    (root / "assets.json").write_text(json.dumps(asset_manifest, indent=2) + "\n", encoding="utf-8")

    # package.json for `three` (preserve existing package.json if it already declares three)
    pkg_path = root / "package.json"
    keep_pkg = pkg_path.is_file() and '"three"' in pkg_path.read_text(encoding="utf-8", errors="replace")
    if not keep_pkg:
        pkg_path.write_text(
            json.dumps(
                {
                    "name": (title or "paprika-game").lower().replace(" ", "-"),
                    "private": True,
                    "type": "module",
                    "dependencies": {"three": "^0.170.0"},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    # Contract sheets (`BRIEF.md`, `LOOK.md`, `DESIGN.md`, `CHARACTERS.md`) — preserve existing `paprika-make` sheets verbatim!
    preserved_sheets: list[str] = []

    def _write_sheet_if_missing(filename: str, content: str) -> None:
        fp = root / filename
        if preserve_existing_sheets and fp.is_file() and fp.read_text(encoding="utf-8", errors="replace").strip():
            preserved_sheets.append(filename)
            return
        fp.write_text(content, encoding="utf-8")

    _write_sheet_if_missing(
        "BRIEF.md",
        f"# {title}\n\n"
        f"## What it is\n{prompt}\n\n"
        f"## Must have\n"
        f"1. Starts playing immediately on frame 1 (no blocking modal or title screen).\n"
        f"2. Looks cohesive as `LOOK.md` specifies, with readable silhouettes and clean shadows.\n"
        f"3. Plays smoothly as `DESIGN.md` specifies, with deterministic `window.__game` (`describe`, `observe`, `act`, `setState`).\n"
        f"4. Passes all saved headless gameplay keypoints in `game-tests.json` via `paprika3d check --ci`.\n\n"
        f"## Sheets\nLOOK.md · DESIGN.md · CHARACTERS.md\n\n"
        f"## Parallel Lanes ({n_workers})\n"
        + "\n".join(f"- `{l.lane_id}` -> `{', '.join(l.owned_paths)}`: {l.responsibility}" for l in active_lanes)
        + "\n",
    )
    _write_sheet_if_missing(
        "LOOK.md",
        f"# Look Sheet — {title}\n\n"
        f"## Palette, Light & Camera\n{look_notes or 'Cohesive stylized palette, clear key+fill+rim lighting, readable subject silhouette, clean shadows.'}\n\n"
        f"## Checks\n"
        f"1. Primary subject (`player`) stands out cleanly against the ground at frame 0.\n"
        f"2. Zero floating, sunken, or z-fighting meshes.\n"
        f"3. Styled HUD in `#hud` is crisp, legible, and does not cover the play subject.\n"
        f"4. Warm/atmospheric lighting matches the genre mood with shadows fitted to the play area.\n",
    )
    _write_sheet_if_missing(
        "DESIGN.md",
        f"# Design Sheet — {title}\n\n"
        f"## Core Loop & Controls\n{design_notes or prompt}\n\n"
        f"## Shared State Contract (`src/state.js`)\n"
        f"- `frame`: integer frame counter (increments every `step(dt)`)\n"
        f"- `ready`: boolean (`true` once scene initialized)\n"
        f"- `score`: numeric score / progress counter\n"
        f"- `phase`: `'playing' | 'won' | 'lost'`\n"
        f"- `player`: `{{ x, y, z, vx, vz, hp, maxHp, facing }}`\n"
        f"- `entities`: array of lightweight entity descriptors\n"
        f"- `events`: array of recent event tags (for audio/juice/VFX listeners)\n",
    )
    _write_sheet_if_missing(
        "CHARACTERS.md",
        f"# Characters & Key Props — {title}\n\n"
        f"- **Hero / Primary Subject (`player`):** Procedural multi-part Three.js mesh built in `src/modules/player-controls.js` (by design: procedural stylized hero).\n"
        f"- **World & Cast:** Built modularly across `src/modules/` with distinct named Three.js groups.\n",
    )

    # index.html
    (root / "index.html").write_text(
        "<!doctype html>\n"
        "<!-- Made with paprika3d · https://paprika3d.com -->\n"
        "<html lang=\"en\">\n"
        "<head>\n"
        "  <meta charset=\"utf-8\">\n"
        f"  <title>{title}</title>\n"
        "  <style>\n"
        "    html, body { margin: 0; width: 100%; height: 100%; overflow: hidden; background: #161822; font-family: system-ui, -apple-system, sans-serif; }\n"
        "    canvas { display: block; width: 100%; height: 100%; }\n"
        "    #hud { position: fixed; inset: 0; pointer-events: none; color: #f5f5f7; z-index: 10; }\n"
        "  </style>\n"
        "  <script type=\"importmap\">\n"
        "    {\n"
        "      \"imports\": {\n"
        "        \"three\": \"./node_modules/three/build/three.module.js\",\n"
        "        \"three/addons/\": \"./node_modules/three/examples/jsm/\"\n"
        "      }\n"
        "    }\n"
        "  </script>\n"
        "</head>\n"
        "<body>\n"
        "  <div id=\"hud\"></div>\n"
        "  <script type=\"module\" src=\"./src/main.js\"></script>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )

    src_dir = root / "src"
    mod_dir = src_dir / "modules"
    mod_dir.mkdir(parents=True, exist_ok=True)

    # src/state.js (includes host-safe claimSlot and default contract exports so named imports NEVER throw even if Stage 1A stalls!)
    (src_dir / "state.js").write_text(
        "// Made with paprika3d · https://paprika3d.com\n"
        "export const WORLD_BOUNDS = { radius: 16, minY: 0, maxY: 12 };\n"
        "export const CAMERA_SPEC = { offset: [0, 10, 15], lookOffset: [0, 0.5, 0], fov: 38, damping: 6, followPlayer: true };\n"
        "export const SIGHTLINE_CORRIDOR = { playerStart: [0, 0, 0], clearRadius: 3.5, forbiddenZones: [] };\n"
        "export const LAYER_Y = { ground: 0.0, surface: 0.04, lines: 0.075, shadows: 0.09, platforms: 0.14, props: 0.16 };\n"
        "export const PALETTE = { sky: 0xd8e8f5, fog: 0xd8e8f5, ground: 0xd8ccb4, accent: 0xe85d04, primary: 0x3b82f6, secondary: 0x2d6a4f, danger: 0xdc2626, gold: 0xf5c542 };\n"
        "export const PINOUT = { createEntity: (id, type = 'item', pos = [0, 0, 0]) => ({ id: String(id || 'ent'), type, x: pos[0] || 0, y: pos[1] || 0, z: pos[2] || 0, collected: false }) };\n"
        "export const CONTRACT = { sharedKeys: [], events: [], landmarks: [], controls: {} };\n"
        "export const SCENE_BOM = {};\n\n"
        "const _claimedSlots = new WeakMap();\n"
        "export function claimSlot(scene, laneId, slotName, obj) {\n"
        "  if (!scene || !slotName) return false;\n"
        "  let reg = _claimedSlots.get(scene);\n"
        "  if (!reg) { reg = new Map(); _claimedSlots.set(scene, reg); }\n"
        "  if (SCENE_BOM[slotName] && SCENE_BOM[slotName] !== laneId) {\n"
        "    console.warn(`[claimSlot] ${laneId} skipped ${slotName} (owned by ${SCENE_BOM[slotName]})`);\n"
        "    return false;\n"
        "  }\n"
        "  if (reg.has(slotName)) return false;\n"
        "  reg.set(slotName, { laneId, obj });\n"
        "  // Pure ownership registry: NEVER call scene.add(obj) on already-parented children or plain JS objects!\n"
        "  return true;\n"
        "}\n\n"
        "export function createInitialState() {\n"
        "  return {\n"
        "    frame: 0,\n"
        "    time: 0,\n"
        "    ready: true,\n"
        "    phase: 'playing',\n"
        "    score: 0,\n"
        "    combo: 0,\n"
        "    resources: 100,\n"
        "    wave: 1,\n"
        "    bounds: { ...WORLD_BOUNDS },\n"
        "    player: { x: 0, y: 0, z: 0, vx: 0, vy: 0, vz: 0, grounded: true, jumpCombo: 0, actionState: 'idle', hp: 100, maxHp: 100, mana: 100, facing: 0, speed: 0 },\n"
        "    entities: [],\n"
        "    switches: [0, 0, 0],\n"
        "    events: [],\n"
        "    meta: {},\n"
        "  };\n"
        "}\n\n"
        "export function emitEvent(state, kind, payload = {}) {\n"
        "  state.events.push({ kind, ...payload, frame: state.frame });\n"
        "  if (state.events.length > 32) state.events.splice(0, state.events.length - 32);\n"
        "}\n"
        "export default { WORLD_BOUNDS, CAMERA_SPEC, SIGHTLINE_CORRIDOR, LAYER_Y, PALETTE, PINOUT, CONTRACT, SCENE_BOM, claimSlot, createInitialState, emitEvent };\n",
        encoding="utf-8",
    )

    # src/modules/<lane>.js stubs
    for lane in active_lanes:
        (mod_dir / f"{lane.lane_id}.js").write_text(_render_module_stub(lane), encoding="utf-8")

    # src/registry.js pre-imports all active lane modules with universal default/named normalization so named exports NEVER fail!
    imports = [f"import * as ns_{i} from './modules/{lane.lane_id}.js';" for i, lane in enumerate(active_lanes)]
    mod_entries = ", ".join(f"_norm(ns_{i}, {json.dumps(lane.lane_id)})" for i, lane in enumerate(active_lanes))
    (src_dir / "registry.js").write_text(
        "// Made with paprika3d · https://paprika3d.com\n"
        + "\n".join(imports)
        + "\n\nfunction _norm(ns, fallbackId) {\n"
        "  let raw = (ns && ns.default && typeof ns.default === 'object') ? ns.default : null;\n"
        "  if (!raw && ns && (typeof ns.init === 'function' || typeof ns.setup === 'function' || typeof ns.step === 'function' || typeof ns.update === 'function' || typeof ns.onInput === 'function' || typeof ns.observe === 'function')) {\n"
        "    raw = ns;\n"
        "  }\n"
        "  if (!raw) {\n"
        "    for (const v of Object.values(ns || {})) {\n"
        "      if (v && typeof v === 'object' && (typeof v.init === 'function' || typeof v.setup === 'function' || typeof v.step === 'function' || typeof v.update === 'function')) { raw = v; break; }\n"
        "    }\n"
        "  }\n"
        "  if (!raw) return { id: fallbackId };\n"
        "  const initFn = raw.init || raw.setup || raw.mount;\n"
        "  const stepFn = raw.step || raw.update || raw.tick;\n"
        "  const inputFn = raw.onInput || raw.handleInput || raw.input;\n"
        "  const obsFn = raw.observe || raw.getState;\n"
        "  let handle = null;\n"
        "  return {\n"
        "    id: raw.id || (ns && ns.id) || fallbackId,\n"
        "    init(ctx) {\n"
        "      if (typeof initFn === 'function') {\n"
        "        const res = initFn.call(raw, ctx);\n"
        "        if (res && typeof res === 'object') handle = res;\n"
        "      }\n"
        "    },\n"
        "    step(ctx, dt) {\n"
        "      const fn = (handle && (handle.step || handle.update || handle.tick)) || stepFn;\n"
        "      if (typeof fn === 'function') {\n"
        "        const target = (handle && (handle.step || handle.update || handle.tick)) ? handle : raw;\n"
        "        if (fn.length === 1 && target === handle) fn.call(target, dt);\n"
        "        else fn.call(target, ctx, dt);\n"
        "      }\n"
        "    },\n"
        "    onInput(ctx, input) {\n"
        "      const fn = (handle && (handle.onInput || handle.handleInput || handle.input)) || inputFn;\n"
        "      if (typeof fn === 'function') {\n"
        "        const target = (handle && (handle.onInput || handle.handleInput || handle.input)) ? handle : raw;\n"
        "        fn.call(target, ctx, input);\n"
        "      }\n"
        "    },\n"
        "    observe(ctx) {\n"
        "      const fn = (handle && (handle.observe || handle.getState)) || obsFn;\n"
        "      if (typeof fn === 'function') {\n"
        "        const target = (handle && (handle.observe || handle.getState)) ? handle : raw;\n"
        "        return fn.call(target, ctx);\n"
        "      }\n"
        "      return {};\n"
        "    },\n"
        "  };\n"
        "}\n"
        + f"\nexport const MODULES = [{mod_entries}];\n",
        encoding="utf-8",
    )

    # src/main.js: clean Three.js bootstrap + paused/seeded rAF loop + window.__game contract
    (src_dir / "main.js").write_text(
        "// Made with paprika3d · https://paprika3d.com\n"
        "import * as THREE from 'three';\n"
        "import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';\n"
        "import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';\n"
        "import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';\n"
        "import * as StateMod from './state.js';\n"
        "import { createInitialState, emitEvent } from './state.js';\n"
        "import { MODULES } from './registry.js';\n\n"
        "const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });\n"
        "renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));\n"
        "renderer.setSize(window.innerWidth, window.innerHeight);\n"
        "renderer.shadowMap.enabled = true;\n"
        "renderer.shadowMap.type = THREE.PCFSoftShadowMap;\n"
        "renderer.toneMapping = THREE.ACESFilmicToneMapping;\n"
        "renderer.toneMappingExposure = 1.05;\n"
        "document.body.appendChild(renderer.domElement);\n\n"
        "const scene = new THREE.Scene();\n"
        "scene.background = new THREE.Color(0x1b2030);\n"
        "// Pre-baked neutral studio PMREM so metallic PBR materials never render black\n"
        "const pmrem = new THREE.PMREMGenerator(renderer);\n"
        "scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;\n"
        "scene.environmentIntensity = 0.20;\n"
        "pmrem.dispose();\n"
        "const camSpec = StateMod.CAMERA_SPEC || {};\n"
        "const initFov = Number(camSpec.fov) > 5 ? Number(camSpec.fov) : 34;\n"
        "const camera = new THREE.PerspectiveCamera(initFov, window.innerWidth / Math.max(1, window.innerHeight), 0.1, 250);\n"
        "const initPos = Array.isArray(camSpec.position) ? camSpec.position : [0, 14, 16];\n"
        "const initTgt = Array.isArray(camSpec.target) ? camSpec.target : [0, 0, 0];\n"
        "const initOff = Array.isArray(camSpec.offset) ? camSpec.offset : [initPos[0] - initTgt[0], initPos[1] - initTgt[1], initPos[2] - initTgt[2]];\n"
        "camera.position.set(initTgt[0] + initOff[0], initTgt[1] + initOff[1], initTgt[2] + initOff[2]);\n"
        "camera.lookAt(initTgt[0], initTgt[1], initTgt[2]);\n\n"
        "// Baseline fallback light + ground + subject so frame 0 is always visible even before modules finish\n"
        "const hemi = new THREE.HemisphereLight(0xfff5e4, 0x2a3244, 0.85);\n"
        "hemi.name = 'base_hemi_light';\n"
        "scene.add(hemi);\n"
        "const sun = new THREE.DirectionalLight(0xfff2d6, 1.4);\n"
        "sun.name = 'base_sun_light';\n"
        "sun.position.set(12, 20, 10);\n"
        "sun.castShadow = true;\n"
        "sun.shadow.mapSize.set(1024, 1024);\n"
        "scene.add(sun);\n\n"
        "const heldKeys = new Set();\n"
        "const state = createInitialState();\n"
        "state._errors = [];\n"
        "state.cameraRig = state.cameraRig || {\n"
        "  target: [...initTgt],\n"
        "  offset: [...initOff],\n"
        "  lookOffset: Array.isArray(camSpec.lookOffset) ? [...camSpec.lookOffset] : [0, 0.4, 0],\n"
        "  fov: initFov,\n"
        "  damping: Number(camSpec.damping) > 0 ? Number(camSpec.damping) : 6,\n"
        "  followPlayer: camSpec.followPlayer !== false,\n"
        "};\n"
        "function recordModuleError(mod, hook, err) {\n"
        "  const msg = `${mod?.id || 'unknown'}.${hook}: ${err?.message || String(err)}`;\n"
        "  if (state._errors.length < 16) state._errors.push(msg);\n"
        "  console.error('[paprika-swarm]', msg);\n"
        "}\n"
        "let customRenderPass = null;\n"
        f"const ASSET_MANIFEST = {json.dumps(asset_manifest)};\n"
        "function resolveAsset(nameOrStem) {\n"
        "  if (!nameOrStem) return '';\n"
        "  const raw = String(nameOrStem).trim();\n"
        "  const clean = raw.replace(/^\\.\\//, '').replace(/^assets\\//, '');\n"
        "  if (ASSET_MANIFEST[clean]) return ASSET_MANIFEST[clean];\n"
        "  const noExt = clean.replace(/\\.(glb|gltf|usdz|hdr|exr)$/i, '');\n"
        "  if (ASSET_MANIFEST[noExt]) return ASSET_MANIFEST[noExt];\n"
        "  const stripped = noExt.replace(/-[0-9a-f]{5,}$/i, '');\n"
        "  if (ASSET_MANIFEST[stripped]) return ASSET_MANIFEST[stripped];\n"
        "  for (const [k, v] of Object.entries(ASSET_MANIFEST)) {\n"
        "    if (k.toLowerCase().includes(stripped.toLowerCase())) return v;\n"
        "  }\n"
        "  if (!raw.includes('/') && !/^https?:/i.test(raw) && /\\.(glb|gltf|usdz|hdr|exr|png|jpg|jpeg|webp)$/i.test(raw)) {\n"
        "    return `assets/${clean}`;\n"
        "  }\n"
        "  return raw;\n"
        "}\n"
        "const _gltfLoader = new GLTFLoader();\n"
        "_gltfLoader.setMeshoptDecoder(MeshoptDecoder);\n"
        "function loadGLB(nameOrStem) {\n"
        "  let url = resolveAsset(nameOrStem);\n"
        "  if (url && !url.includes('/') && !/^https?:/i.test(url) && !/\\.(glb|gltf)$/i.test(url)) {\n"
        "    url = `assets/${url}.glb`;\n"
        "  }\n"
        "  return new Promise((resolve, reject) => {\n"
        "    if (!url) { reject(new Error('empty asset url')); return; }\n"
        "    _gltfLoader.load(url, (gltf) => {\n"
        "      gltf.fitHeight = (targetH = 1.5) => {\n"
        "        const pivot = new THREE.Group();\n"
        "        pivot.name = `${gltf.scene?.name || 'glb'}_pivot`;\n"
        "        pivot.add(gltf.scene);\n"
        "        pivot.updateMatrixWorld(true);\n"
        "        const box = new THREE.Box3().setFromObject(gltf.scene);\n"
        "        const sz = box.getSize(new THREE.Vector3());\n"
        "        const h = sz.y > 1e-4 ? sz.y : Math.max(sz.x, sz.z, 1);\n"
        "        const s = targetH / h;\n"
        "        pivot.scale.setScalar(s);\n"
        "        pivot.updateMatrixWorld(true);\n"
        "        const box2 = new THREE.Box3().setFromObject(pivot);\n"
        "        if (Number.isFinite(box2.min.y)) pivot.position.y -= box2.min.y;\n"
        "        return pivot;\n"
        "      };\n"
        "      resolve(gltf);\n"
        "    }, undefined, reject);\n"
        "  });\n"
        "}\n"
        "const _ditherUniforms = new Map();\n"
        "function applyDitherOcclusion(mat) {\n"
        "  if (!mat || !mat.uuid) return { value: 1.0 };\n"
        "  if (_ditherUniforms.has(mat.uuid)) return _ditherUniforms.get(mat.uuid);\n"
        "  const u = { value: 1.0 };\n"
        "  const prev = mat.onBeforeCompile;\n"
        "  mat.onBeforeCompile = (shader, r) => {\n"
        "    if (prev) prev(shader, r);\n"
        "    shader.uniforms.uDitherAlpha = u;\n"
        "    shader.fragmentShader = 'uniform float uDitherAlpha;\\n' + shader.fragmentShader;\n"
        "    shader.fragmentShader = shader.fragmentShader.replace(\n"
        "      '#include <dithering_fragment>',\n"
        "      '#include <dithering_fragment>\\n' +\n"
        "      'if (uDitherAlpha < 0.999) {\\n' +\n"
        "      '  vec2 bp = floor(gl_FragCoord.xy);\\n' +\n"
        "      '  float b2 = fract(bp.x * 0.5 + bp.y * bp.y * 0.75);\\n' +\n"
        "      '  vec2 bp2 = floor(bp * 0.5);\\n' +\n"
        "      '  float b4 = fract(bp2.x * 0.5 + bp2.y * bp2.y * 0.75) * 0.25 + b2;\\n' +\n"
        "      '  if (uDitherAlpha < b4) discard;\\n' +\n"
        "      '}\\n'\n"
        "    );\n"
        "  };\n"
        "  mat.customProgramCacheKey = () => 'paprika-bayer4-dither';\n"
        "  mat.needsUpdate = true;\n"
        "  _ditherUniforms.set(mat.uuid, u);\n"
        "  return u;\n"
        "}\n"
        "const worldIndex = {\n"
        "  colliders: [],\n"
        "  occluders: [],\n"
        "  surfaces: [],\n"
        "  bounds: new THREE.Box3(new THREE.Vector3(-12, 0, -12), new THREE.Vector3(12, 6, 12)),\n"
        "  groundAt(x, z, maxY = 100) {\n"
        "    let best = 0;\n"
        "    for (const c of this.colliders) {\n"
        "      if (x >= c.minX && x <= c.maxX && z >= c.minZ && z <= c.maxZ && c.maxY <= maxY + 0.35 && c.maxY > best) {\n"
        "        best = c.maxY;\n"
        "      }\n"
        "    }\n"
        "    return best;\n"
        "  },\n"
        "  surfaceAt(x, z, maxY = 100) {\n"
        "    let best = this.groundAt(x, z, maxY);\n"
        "    for (const s of this.surfaces) {\n"
        "      if (x >= s.minX && x <= s.maxX && z >= s.minZ && z <= s.maxZ && s.maxY <= maxY + 0.35 && s.maxY > best) {\n"
        "        best = s.maxY;\n"
        "      }\n"
        "    }\n"
        "    return best;\n"
        "  },\n"
        "  resolveMove(pos, radius = 0.4, height = 1.4) {\n"
        "    let hitWall = null;\n"
        "    for (const c of this.colliders) {\n"
        "      if (pos.y + 0.25 >= c.maxY || pos.y + height <= c.minY) continue;\n"
        "      const cx = Math.max(c.minX, Math.min(pos.x, c.maxX));\n"
        "      const cz = Math.max(c.minZ, Math.min(pos.z, c.maxZ));\n"
        "      const dx = pos.x - cx, dz = pos.z - cz;\n"
        "      const d2 = dx * dx + dz * dz;\n"
        "      if (d2 < radius * radius) {\n"
        "        const d = Math.sqrt(d2) || 0.0001;\n"
        "        const nx = dx / d, nz = dz / d;\n"
        "        pos.x = cx + nx * radius;\n"
        "        pos.z = cz + nz * radius;\n"
        "        hitWall = [nx, 0, nz];\n"
        "      }\n"
        "    }\n"
        "    return hitWall;\n"
        "  },\n"
        "};\n"
        "const hud = document.getElementById('hud');\n"
        "const ctx = {\n"
        "  THREE,\n"
        "  renderer,\n"
        "  scene,\n"
        "  camera,\n"
        "  hud,\n"
        "  state,\n"
        "  heldKeys,\n"
        "  isPressed: (code) => heldKeys.has(code),\n"
        "  world: worldIndex,\n"
        "  worldIndex,\n"
        "  resolveAsset,\n"
        "  loadGLB,\n"
        "  applyDitherOcclusion,\n"
        "  refreshWorld: null,\n"
        "  emitEvent: (kind, payload) => emitEvent(state, kind, payload),\n"
        "  setRenderPass: (fn) => { customRenderPass = typeof fn === 'function' ? fn : null; },\n"
        "  shared: {},\n"
        "};\n\n"
        "for (const mod of MODULES) {\n"
        "  if (mod && typeof mod.init === 'function') {\n"
        "    const _pre = new Set();\n"
        "    scene.traverse((o) => _pre.add(o));\n"
        "    try { mod.init(ctx); } catch (err) { recordModuleError(mod, 'init', err); }\n"
        "    scene.traverse((o) => { if (!_pre.has(o) && !o.userData.__ownerLane) o.userData.__ownerLane = mod.id; });\n"
        "  }\n"
        "}\n\n"
        "// Ensure named ground and player exist ONLY if modules haven't created a wide floor/table or player yet\n"
        "let _hasWideFloor = Boolean(scene.getObjectByName('ground'));\n"
        "if (!_hasWideFloor) {\n"
        "  const _fb = new THREE.Box3(), _fs = new THREE.Vector3();\n"
        "  scene.traverse((o) => {\n"
        "    if (_hasWideFloor || !o.isMesh || !o.visible) return;\n"
        "    _fb.setFromObject(o);\n"
        "    if (_fb.isEmpty()) return;\n"
        "    _fb.getSize(_fs);\n"
        "    if (_fs.x * _fs.z >= 16 && _fb.min.y <= 0.35 && _fb.max.y >= -0.35) _hasWideFloor = true;\n"
        "  });\n"
        "}\n"
        "if (!_hasWideFloor) {\n"
        "  const g = new THREE.Mesh(\n"
        "    new THREE.PlaneGeometry(48, 48).rotateX(-Math.PI / 2),\n"
        "    new THREE.MeshStandardMaterial({ color: 0x355e3b, roughness: 0.9 })\n"
        "  );\n"
        "  g.name = 'ground';\n"
        "  g.position.y = -0.04;\n"
        "  g.receiveShadow = true;\n"
        "  scene.add(g);\n"
        "}\n"
        "if (!scene.getObjectByName('player')) {\n"
        "  const p = new THREE.Mesh(\n"
        "    new THREE.BoxGeometry(0.9, 0.9, 0.9),\n"
        "    new THREE.MeshStandardMaterial({ color: 0xe85d04, roughness: 0.5 })\n"
        "  );\n"
        "  p.name = 'player';\n"
        "  p.position.set(0, 0.45, 0);\n"
        "  p.castShadow = true;\n"
        "  scene.add(p);\n"
        "}\n\n"
        "let _grainTex = null;\n"
        "function getSubtleGrainTex() {\n"
        "  if (_grainTex) return _grainTex;\n"
        "  const c = document.createElement('canvas');\n"
        "  c.width = 128; c.height = 128;\n"
        "  const g = c.getContext('2d');\n"
        "  if (g) {\n"
        "    const img = g.createImageData(128, 128);\n"
        "    for (let y = 0; y < 128; y++) {\n"
        "      for (let x = 0; x < 128; x++) {\n"
        "        const i = (y * 128 + x) * 4;\n"
        "        const fine = (((i * 2654435761) >>> 24) & 31);\n"
        "        const coarse = Math.round((Math.sin(x * 0.25) * Math.cos(y * 0.25) + 1) * 10);\n"
        "        const n = Math.min(255, 204 + fine + coarse);\n"
        "        img.data[i] = n; img.data[i + 1] = n; img.data[i + 2] = n; img.data[i + 3] = 255;\n"
        "      }\n"
        "    }\n"
        "    g.putImageData(img, 0, 0);\n"
        "  }\n"
        "  _grainTex = new THREE.CanvasTexture(c);\n"
        "  _grainTex.wrapS = _grainTex.wrapT = THREE.RepeatWrapping;\n"
        "  _grainTex.repeat.set(6, 6);\n"
        "  _grainTex.colorSpace = THREE.SRGBColorSpace;\n"
        "  return _grainTex;\n"
        "}\n"
        "let _contactShadowTex = null;\n"
        "function getContactShadowTex() {\n"
        "  if (_contactShadowTex) return _contactShadowTex;\n"
        "  const c = document.createElement('canvas');\n"
        "  c.width = 64; c.height = 64;\n"
        "  const g = c.getContext('2d');\n"
        "  if (g) {\n"
        "    const gr = g.createRadialGradient(32, 32, 3, 32, 32, 30);\n"
        "    gr.addColorStop(0, 'rgba(12,16,24,0.48)');\n"
        "    gr.addColorStop(0.6, 'rgba(12,16,24,0.20)');\n"
        "    gr.addColorStop(1, 'rgba(12,16,24,0)');\n"
        "    g.fillStyle = gr;\n"
        "    g.fillRect(0, 0, 64, 64);\n"
        "  }\n"
        "  _contactShadowTex = new THREE.CanvasTexture(c);\n"
        "  _contactShadowTex.colorSpace = THREE.SRGBColorSpace;\n"
        "  return _contactShadowTex;\n"
        "}\n"
        "const _autoShadows = [];\n"
        "const _shadowWorldPos = new THREE.Vector3();\n"
        "function syncContactShadows() {\n"
        "  for (const entry of _autoShadows) {\n"
        "    if (!entry.target.visible || !entry.target.parent) { entry.disc.visible = false; continue; }\n"
        "    entry.disc.visible = true;\n"
        "    entry.target.getWorldPosition(_shadowWorldPos);\n"
        "    const gy = worldIndex.surfaceAt(_shadowWorldPos.x, _shadowWorldPos.z, _shadowWorldPos.y + 0.4);\n"
        "    const h = Math.max(0, _shadowWorldPos.y - gy);\n"
        "    const s = Math.max(0.45, 1.0 - h * 0.12);\n"
        "    entry.disc.position.set(_shadowWorldPos.x, gy + 0.028, _shadowWorldPos.z);\n"
        "    entry.disc.scale.set(entry.radius * s, entry.radius * s, 1);\n"
        "    entry.disc.material.opacity = Math.max(0.28, 0.85 - h * 0.10);\n"
        "  }\n"
        "}\n"
        "const _ditherMeshUniforms = new Map();\n"
        "const _ditherRay = new THREE.Raycaster();\n"
        "const _ditherTarget = new THREE.Vector3();\n"
        "const _ditherDir = new THREE.Vector3();\n"
        "let _ditherOccludedCount = 0;\n"
        "function syncDitherOcclusion(dt) {\n"
        "  const rig = state.cameraRig;\n"
        "  if (!rig || rig.followPlayer === false || rig.ditherOcclusion === false || _ditherMeshUniforms.size === 0) { _ditherOccludedCount = 0; return; }\n"
        "  const pObj = scene.getObjectByName('player');\n"
        "  if (!pObj) { _ditherOccludedCount = 0; return; }\n"
        "  pObj.getWorldPosition(_pWorld);\n"
        "  const hitSet = new Set();\n"
        "  for (const dy of [0.45, 1.05, 1.55]) {\n"
        "    _ditherTarget.set(_pWorld.x, _pWorld.y + dy, _pWorld.z);\n"
        "    _ditherDir.copy(_ditherTarget).sub(camera.position);\n"
        "    const dist = _ditherDir.length();\n"
        "    if (dist <= 0.6) continue;\n"
        "    _ditherRay.set(camera.position, _ditherDir.normalize());\n"
        "    _ditherRay.near = 0.1;\n"
        "    _ditherRay.far = Math.max(0.1, dist - 0.35);\n"
        "    const hits = _ditherRay.intersectObjects(worldIndex.occluders, false);\n"
        "    for (const h of hits) hitSet.add(h.object);\n"
        "  }\n"
        "  let count = 0;\n"
        "  const stepIn = Math.min(1, Math.max(dt, 1 / 60) * 14);\n"
        "  const stepOut = Math.min(1, Math.max(dt, 1 / 60) * 8);\n"
        "  for (const [mesh, uniforms] of _ditherMeshUniforms.entries()) {\n"
        "    const blocked = hitSet.has(mesh);\n"
        "    const goal = blocked ? 0.24 : 1.0;\n"
        "    const rate = blocked ? stepIn : stepOut;\n"
        "    let active = false;\n"
        "    for (const u of uniforms) {\n"
        "      u.value += (goal - u.value) * rate;\n"
        "      if (u.value < 0.92) active = true;\n"
        "    }\n"
        "    if (blocked || active) count += 1;\n"
        "  }\n"
        "  _ditherOccludedCount = count;\n"
        "}\n"
        "// Deterministic post-init lowering pass (`lowerSceneIR`): build live Box3 colliders, fix coplanar & box-wall z-fighting, anti-glare clamp, contact shadows, fit base_sun_light shadow frustum\n"
        "function lowerSceneIR() {\n"
        "  scene.updateMatrixWorld(true);\n"
        "  const playerObj = scene.getObjectByName('player');\n"
        "  const isPlayerDesc = (o) => { let cur = o; while (cur) { if (cur === playerObj) return true; cur = cur.parent; } return false; };\n"
        "  const colliders = [];\n"
        "  const occluders = [];\n"
        "  const flatSurfaces = [];\n"
        "  const wallBoxes = [];\n"
        "  const sceneBounds = new THREE.Box3();\n"
        "  const box = new THREE.Box3();\n"
        "  const sz = new THREE.Vector3();\n"
        "  scene.traverse((obj) => {\n"
        "    if (!obj.isMesh || !obj.visible || obj.userData?.ignoreIR) return;\n"
        "    const nm = String(obj.name || '');\n"
        "    box.setFromObject(obj);\n"
        "    const hasBox = !box.isEmpty();\n"
        "    if (hasBox) box.getSize(sz);\n"
        "    const isWideFloor = hasBox && sz.x * sz.z > 9 && sz.y < 0.5 && !obj.userData?.glossy && !/water|ice|glass|mirror|lake|pond/i.test(nm);\n"
        "    const mats = Array.isArray(obj.material) ? obj.material : (obj.material ? [obj.material] : []);\n"
        "    for (const m of mats) {\n"
        "      if (m && m.isMeshStandardMaterial) {\n"
        "        if (!m.map && !m.transparent && (!m.emissiveIntensity || m.emissiveIntensity < 0.5)) {\n"
        "          m.map = getSubtleGrainTex();\n"
        "          m.needsUpdate = true;\n"
        "        }\n"
        "        if (isWideFloor) {\n"
        "          if ((m.roughness ?? 0.5) < 0.78) m.roughness = 0.78;\n"
        "          if ((m.envMapIntensity ?? 1.0) > 0.18) m.envMapIntensity = 0.18;\n"
        "          if ((m.metalness ?? 0) > 0.15) m.metalness = 0.08;\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "    if (isPlayerDesc(obj)) return;\n"
        "    if (/sky|shadow|aura|halo|particle|petal|spark|bolt|moon/i.test(nm)) return;\n"
        "    if (!hasBox) return;\n"
        "    if (nm !== 'ground' && sz.x < 40 && sz.z < 40) sceneBounds.union(box);\n"
        "    if (sz.y < 0.08 && sz.x > 0.25 && sz.z > 0.25 && flatSurfaces.length < 64) {\n"
        "      flatSurfaces.push({ obj, y: (box.min.y + box.max.y) * 0.5, maxY: box.max.y, minX: box.min.x, maxX: box.max.x, minZ: box.min.z, maxZ: box.max.z });\n"
        "    } else if (sz.y >= 0.08 && sz.y < 4.0 && (sz.x > 1.0 || sz.z > 1.0) && wallBoxes.length < 48) {\n"
        "      wallBoxes.push({ obj, maxY: box.max.y, area: sz.x * sz.z, minX: box.min.x, maxX: box.max.x, minZ: box.min.z, maxZ: box.max.z });\n"
        "    }\n"
        "    if (nm !== 'ground' && obj.userData?.solid !== false && !obj.userData?.nonSolid && sz.y >= 0.12 && sz.x < 24 && sz.z < 24) {\n"
        "      colliders.push({ name: nm, minX: box.min.x, maxX: box.max.x, minY: box.min.y, maxY: box.max.y, minZ: box.min.z, maxZ: box.max.z, obj });\n"
        "    }\n"
        "    if (nm !== 'ground' && (obj.userData?.occluder || (sz.y >= 1.2 && sz.x < 16 && sz.z < 16))) {\n"
        "      occluders.push(obj);\n"
        "    }\n"
        "  });\n"
        "  // Auto-lift coplanar horizontal overlaps by +0.006 to eliminate z-fighting at $0 cost\n"
        "  for (let i = 0; i < flatSurfaces.length; i++) {\n"
        "    const a = flatSurfaces[i];\n"
        "    for (let j = i + 1; j < flatSurfaces.length; j++) {\n"
        "      const b = flatSurfaces[j];\n"
        "      if (Math.abs(a.y - b.y) < 0.014 && a.minX < b.maxX && a.maxX > b.minX && a.minZ < b.maxZ && a.maxZ > b.minZ) {\n"
        "        const liftTarget = (a.maxX - a.minX) * (a.maxZ - a.minZ) < (b.maxX - b.minX) * (b.maxZ - b.minZ) ? a : b;\n"
        "        liftTarget.obj.position.y += 0.006;\n"
        "        liftTarget.y += 0.006;\n"
        "        liftTarget.maxY += 0.006;\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  // Auto-offset intersecting rim/wall box corners sharing top face plane (e.g. trayWallFar vs trayWallLeft/Right)\n"
        "  for (let i = 0; i < wallBoxes.length; i++) {\n"
        "    const a = wallBoxes[i];\n"
        "    for (let j = i + 1; j < wallBoxes.length; j++) {\n"
        "      const b = wallBoxes[j];\n"
        "      if (Math.abs(a.maxY - b.maxY) < 0.014 && a.minX < b.maxX + 0.01 && a.maxX > b.minX - 0.01 && a.minZ < b.maxZ + 0.01 && a.maxZ > b.minZ - 0.01) {\n"
        "        const target = a.area <= b.area ? a : b;\n"
        "        target.obj.position.y -= 0.005;\n"
        "        target.obj.scale.x *= 0.996;\n"
        "        target.obj.scale.z *= 0.996;\n"
        "        target.maxY -= 0.005;\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  // Attach dynamic ground contact shadows to player and key named actors if none already attached\n"
        "  if (_autoShadows.length === 0) {\n"
        "    const actorTargets = [];\n"
        "    if (playerObj && !scene.getObjectByName('playerShadow')) actorTargets.push({ target: playerObj, radius: 0.72, name: 'autoShadow_player' });\n"
        "    for (const key of ['opponent', 'aiOpponent', 'ball', 'tennisBall']) {\n"
        "      const obj = scene.getObjectByName(key);\n"
        "      const existingShadow = scene.getObjectByName(`${key}Shadow`);\n"
        "      if (obj && !existingShadow && !actorTargets.some((t) => t.target === obj)) {\n"
        "        actorTargets.push({ target: obj, radius: /ball/i.test(key) ? 0.36 : 0.72, name: `autoShadow_${key}` });\n"
        "      }\n"
        "    }\n"
        "    for (const item of actorTargets) {\n"
        "      const disc = new THREE.Mesh(\n"
        "        new THREE.PlaneGeometry(1, 1),\n"
        "        new THREE.MeshBasicMaterial({ map: getContactShadowTex(), transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2 })\n"
        "      );\n"
        "      disc.rotation.x = -Math.PI / 2;\n"
        "      disc.name = item.name;\n"
        "      disc.userData.ignoreIR = true;\n"
        "      scene.add(disc);\n"
        "      _autoShadows.push({ ...item, disc });\n"
        "    }\n"
        "  }\n"
        "  worldIndex.colliders = colliders;\n"
        "  if (Array.isArray(ctx.shared?.occluders)) {\n"
        "    for (const extra of ctx.shared.occluders) {\n"
        "      if (extra && extra.isMesh && !/sky|shadow|aura|halo/i.test(String(extra.name || '')) && !occluders.includes(extra)) {\n"
        "        occluders.push(extra);\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  worldIndex.occluders = occluders;\n"
        "  worldIndex.surfaces = flatSurfaces.map((f) => ({ minX: f.minX, maxX: f.maxX, minZ: f.minZ, maxZ: f.maxZ, maxY: f.maxY }));\n"
        "  // Host-native Bayer 4x4 camera occlusion dither: auto-patch all occluders for 3rd-person chase-cam games\n"
        "  if (state.cameraRig?.followPlayer !== false && state.cameraRig?.ditherOcclusion !== false) {\n"
        "    for (const occ of occluders) {\n"
        "      if (_ditherMeshUniforms.has(occ)) continue;\n"
        "      const mats = Array.isArray(occ.material) ? occ.material : (occ.material ? [occ.material] : []);\n"
        "      const us = [];\n"
        "      for (const m of mats) {\n"
        "        if (m && m.isMaterial && !m.transparent) us.push(applyDitherOcclusion(m));\n"
        "      }\n"
        "      if (us.length) _ditherMeshUniforms.set(occ, us);\n"
        "    }\n"
        "  }\n"
        "  ctx.shared.ditherUniformCount = _ditherMeshUniforms.size;\n"
        "  syncContactShadows();\n"
        "  if (!sceneBounds.isEmpty()) {\n"
        "    worldIndex.bounds.copy(sceneBounds);\n"
        "    const bSz = sceneBounds.getSize(new THREE.Vector3());\n"
        "    const half = Math.max(12, Math.min(28, Math.max(bSz.x, bSz.z) * 0.65));\n"
        "    sun.shadow.camera.left = -half;\n"
        "    sun.shadow.camera.right = half;\n"
        "    sun.shadow.camera.top = half;\n"
        "    sun.shadow.camera.bottom = -half;\n"
        "    sun.shadow.camera.near = 0.5;\n"
        "    sun.shadow.camera.far = 90;\n"
        "    sun.shadow.bias = -0.0005;\n"
        "    sun.shadow.camera.updateProjectionMatrix();\n"
        "  }\n"
        "}\n"
        "ctx.refreshWorld = lowerSceneIR;\n"
        "lowerSceneIR();\n\n"
        "const _camGoal = new THREE.Vector3();\n"
        "const _camLook = new THREE.Vector3();\n"
        "const _pWorld = new THREE.Vector3();\n"
        "function syncCameraRig(dt, snap) {\n"
        "  const rig = state.cameraRig;\n"
        "  if (!rig || rig.enabled === false) return;\n"
        "  if (Number(rig.fov) > 5 && Math.abs(camera.fov - Number(rig.fov)) > 0.05) {\n"
        "    camera.fov = Number(rig.fov);\n"
        "    camera.updateProjectionMatrix();\n"
        "  }\n"
        "  const hint = ctx.shared.cameraFollowHint;\n"
        "  let tx = rig.target?.[0] ?? 0, ty = rig.target?.[1] ?? 0, tz = rig.target?.[2] ?? 0;\n"
        "  if (hint && typeof hint.x === 'number' && typeof hint.z === 'number') {\n"
        "    tx = hint.x; ty = hint.y ?? 0; tz = hint.z;\n"
        "  } else if (rig.followPlayer !== false) {\n"
        "    const pObj = scene.getObjectByName('player');\n"
        "    if (pObj) {\n"
        "      pObj.getWorldPosition(_pWorld);\n"
        "      tx = _pWorld.x; ty = _pWorld.y; tz = _pWorld.z;\n"
        "    } else if (state.player) {\n"
        "      tx = state.player.x || 0; ty = state.player.y || 0; tz = state.player.z || 0;\n"
        "    }\n"
        "  }\n"
        "  const off = Array.isArray(rig.offset) ? rig.offset : [0, 14, 16];\n"
        "  const lo = Array.isArray(rig.lookOffset) ? rig.lookOffset : [0, 0.4, 0];\n"
        "  _camGoal.set(tx + off[0], ty + off[1], tz + off[2]);\n"
        "  _camLook.set(tx + lo[0], ty + lo[1], tz + lo[2]);\n"
        "  if (snap) {\n"
        "    camera.position.copy(_camGoal);\n"
        "  } else {\n"
        "    const alpha = 1 - Math.exp(-Math.max(1, Number(rig.damping) || 6) * Math.max(dt, 1 / 60));\n"
        "    camera.position.lerp(_camGoal, alpha);\n"
        "  }\n"
        "  camera.lookAt(_camLook);\n"
        "}\n"
        "syncCameraRig(1 / 60, true);\n"
        "// Deterministic Frame-0 Unclip Guard: for fixed diorama/court cams, back out slightly if player is clipped by viewport edge\n"
        "(() => {\n"
        "  const rig = state.cameraRig;\n"
        "  const pObj = scene.getObjectByName('player');\n"
        "  if (!rig || rig.enabled === false || rig.followPlayer !== false || !pObj || !Array.isArray(rig.offset)) return;\n"
        "  const pBox = new THREE.Box3().setFromObject(pObj);\n"
        "  if (pBox.isEmpty()) return;\n"
        "  const v = new THREE.Vector3();\n"
        "  for (let step = 0; step < 5; step++) {\n"
        "    camera.updateMatrixWorld();\n"
        "    let clipped = false;\n"
        "    for (const cx of [pBox.min.x, pBox.max.x]) for (const cy of [pBox.min.y, pBox.max.y]) for (const cz of [pBox.min.z, pBox.max.z]) {\n"
        "      v.set(cx, cy, cz).project(camera);\n"
        "      if (v.x < -0.90 || v.x > 0.90 || v.y < -0.90 || v.y > 0.90) clipped = true;\n"
        "    }\n"
        "    if (!clipped) break;\n"
        "    rig.offset = [rig.offset[0] * 1.09, rig.offset[1] * 1.09, rig.offset[2] * 1.09];\n"
        "    syncCameraRig(1 / 60, true);\n"
        "  }\n"
        "})();\n\n"
        "window.addEventListener('resize', () => {\n"
        "  camera.aspect = window.innerWidth / Math.max(1, window.innerHeight);\n"
        "  camera.updateProjectionMatrix();\n"
        "  renderer.setSize(window.innerWidth, window.innerHeight);\n"
        "});\n\n"
        "function act(input) {\n"
        "  if (!input || typeof input !== 'object') return;\n"
        "  const code = typeof input.code === 'string' && input.code ? input.code : (typeof input.key === 'string' ? input.key : '');\n"
        "  const down = input.down !== undefined ? input.down !== false : (input.type !== 'keyup');\n"
        "  const ev = code ? { ...input, key: code, code, down, type: input.type || (down ? 'keydown' : 'keyup') } : input;\n"
        "  if (code) {\n"
        "    if (!down) heldKeys.delete(code);\n"
        "    else heldKeys.add(code);\n"
        "  }\n"
        "  for (const mod of MODULES) {\n"
        "    if (mod && typeof mod.onInput === 'function') {\n"
        "      try { mod.onInput(ctx, ev); } catch (err) { recordModuleError(mod, 'onInput', err); }\n"
        "    }\n"
        "  }\n"
        "}\n"
        "window.addEventListener('keydown', (e) => { if (!e.repeat) act({ key: e.code, code: e.code, down: true, type: 'keydown' }); });\n"
        "window.addEventListener('keyup', (e) => act({ key: e.code, code: e.code, down: false, type: 'keyup' }));\n"
        "window.addEventListener('blur', () => heldKeys.clear());\n\n"
        "let last = null;\n"
        "function loop(now) {\n"
        "  requestAnimationFrame(loop);\n"
        "  const dt = last === null ? 1 / 60 : Math.min(Math.max((now - last) / 1000, 0), 0.1);\n"
        "  last = now;\n"
        "  state.frame += 1;\n"
        "  state.time = +(state.time + dt).toFixed(4);\n"
        "  for (const mod of MODULES) {\n"
        "    if (mod && typeof mod.step === 'function') {\n"
        "      try { mod.step(ctx, dt); } catch (err) { recordModuleError(mod, 'step', err); }\n"
        "    }\n"
        "  }\n"
        "  syncContactShadows();\n"
        "  syncCameraRig(dt, state.frame <= 1);\n"
        "  syncDitherOcclusion(dt);\n"
        "  if (typeof customRenderPass === 'function') {\n"
        "    try {\n"
        "      if (customRenderPass.length >= 3) customRenderPass(renderer, scene, camera, ctx, dt);\n"
        "      else customRenderPass(ctx, dt);\n"
        "    } catch (err) {\n"
        "      recordModuleError({ id: 'renderPass' }, 'render', err);\n"
        "      renderer.setRenderTarget(null);\n"
        "      renderer.render(scene, camera);\n"
        "    }\n"
        "  } else {\n"
        "    renderer.setRenderTarget(null);\n"
        "    renderer.render(scene, camera);\n"
        "  }\n"
        "}\n"
        "requestAnimationFrame(loop);\n\n"
        "function computeSceneTelemetry() {\n"
        "  camera.updateMatrixWorld();\n"
        "  const frustum = new THREE.Frustum();\n"
        "  const proj = new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);\n"
        "  frustum.setFromProjectionMatrix(proj);\n"
        "  const visibleMeshes = [];\n"
        "  const offscreenMeshes = [];\n"
        "  const meshRoster = [];\n"
        "  const flatSurfaces = [];\n"
        "  const occluders = [];\n"
        "  let lightCount = 0;\n"
        "  let texturedMaterialCount = 0;\n"
        "  const tmpBox = new THREE.Box3();\n"
        "  const tmpSize = new THREE.Vector3();\n"
        "  const playerObj = scene.getObjectByName('player');\n"
        "  const isPlayerDesc = (o) => { let cur = o; while (cur) { if (cur === playerObj) return true; cur = cur.parent; } return false; };\n"
        "  scene.traverse((obj) => {\n"
        "    if (obj.isLight) { lightCount += 1; return; }\n"
        "    if (!obj.isMesh || !obj.visible || !obj.name) return;\n"
        "    const m0 = Array.isArray(obj.material) ? obj.material[0] : obj.material;\n"
        "    const hasMap = Boolean(m0 && m0.map);\n"
        "    if (hasMap) texturedMaterialCount += 1;\n"
        "    tmpBox.setFromObject(obj);\n"
        "    if (tmpBox.isEmpty()) return;\n"
        "    const onScreen = frustum.intersectsBox(tmpBox);\n"
        "    if (onScreen) {\n"
        "      if (visibleMeshes.length < 16) visibleMeshes.push(obj.name);\n"
        "    } else if (offscreenMeshes.length < 12) {\n"
        "      offscreenMeshes.push(obj.name);\n"
        "    }\n"
        "    if (meshRoster.length < 16) {\n"
        "      meshRoster.push(`${obj.userData?.__ownerLane || 'host'}:${obj.name}${onScreen ? '' : '(off)'}`);\n"
        "    }\n"
        "    tmpBox.getSize(tmpSize);\n"
        "    if (tmpSize.y < 0.08 && tmpSize.x > 0.25 && tmpSize.z > 0.25 && flatSurfaces.length < 48) {\n"
        "      flatSurfaces.push({ name: obj.name, y: (tmpBox.min.y + tmpBox.max.y) * 0.5, minX: tmpBox.min.x, maxX: tmpBox.max.x, minZ: tmpBox.min.z, maxZ: tmpBox.max.z });\n"
        "    }\n"
        "    if (playerObj && !isPlayerDesc(obj) && obj.name !== 'ground' && occluders.length < 120) occluders.push(obj);\n"
        "  });\n"
        "  const coplanarPairs = [];\n"
        "  for (let i = 0; i < flatSurfaces.length && coplanarPairs.length < 6; i++) {\n"
        "    const a = flatSurfaces[i];\n"
        "    for (let j = i + 1; j < flatSurfaces.length && coplanarPairs.length < 6; j++) {\n"
        "      const b = flatSurfaces[j];\n"
        "      if (Math.abs(a.y - b.y) < 0.015 && a.minX < b.maxX && a.maxX > b.minX && a.minZ < b.maxZ && a.maxZ > b.minZ) {\n"
        "        coplanarPairs.push(`${a.name} vs ${b.name} (y=${a.y.toFixed(3)})`);\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  let playerScreenPct = 0;\n"
        "  let playerEdgeClipped = false;\n"
        "  let playerOccluded = false;\n"
        "  let playerOccludedBy = '';\n"
        "  if (playerObj) {\n"
        "    const pBox = new THREE.Box3().setFromObject(playerObj);\n"
        "    if (!pBox.isEmpty()) {\n"
        "      let minX = 1, maxX = -1, minY = 1, maxY = -1;\n"
        "      const v = new THREE.Vector3();\n"
        "      for (const cx of [pBox.min.x, pBox.max.x]) for (const cy of [pBox.min.y, pBox.max.y]) for (const cz of [pBox.min.z, pBox.max.z]) {\n"
        "        v.set(cx, cy, cz).project(camera);\n"
        "        if (v.x < -0.96 || v.x > 0.96 || v.y < -0.96 || v.y > 0.96) playerEdgeClipped = true;\n"
        "        minX = Math.min(minX, Math.max(-1, v.x)); maxX = Math.max(maxX, Math.min(1, v.x));\n"
        "        minY = Math.min(minY, Math.max(-1, v.y)); maxY = Math.max(maxY, Math.min(1, v.y));\n"
        "      }\n"
        "      if (maxX > minX && maxY > minY) playerScreenPct = +(((maxX - minX) * (maxY - minY) / 4) * 100).toFixed(3);\n"
        "      const pCenter = pBox.getCenter(new THREE.Vector3());\n"
        "      const toP = pCenter.clone().sub(camera.position);\n"
        "      const dist = toP.length();\n"
        "      if (dist > 0.1 && occluders.length) {\n"
        "        const rc = new THREE.Raycaster(camera.position, toP.normalize(), 0.1, Math.max(0.1, dist - 0.35));\n"
        "        const hits = rc.intersectObjects(occluders, false);\n"
        "        if (hits.length > 0) { playerOccluded = true; playerOccludedBy = hits[0].object.name || 'unnamed'; }\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  return { visibleMeshes, offscreenMeshes, meshRoster, lightCount, texturedMaterialCount, playerScreenPct, playerEdgeClipped, playerOccluded, playerOccludedBy, ditherOccludedCount: _ditherOccludedCount, coplanarPairs, hasCustomRenderPass: typeof customRenderPass === 'function', cameraPos: camera.position.toArray().map((n) => +n.toFixed(2)), sharedKeys: Object.keys(ctx.shared).slice(0, 16) };\n"
        "}\n\n"
        "window.__game = {\n"
        "  subject: 'player',\n"
        f"  describe: () => ({{ name: {json.dumps(title)}, units: 'world units, y up', lanes: MODULES.map((m) => m.id) }}),\n"
        "  observe: () => {\n"
        "    const extra = {};\n"
        "    for (const mod of MODULES) {\n"
        "      if (mod && typeof mod.observe === 'function') {\n"
        "        const v = mod.observe(ctx);\n"
        "        if (v && typeof v === 'object') Object.assign(extra, v);\n"
        "      }\n"
        "    }\n"
        "    const isRpg = state.meta?.genre === 'rpg' || state.meta?.exposeVitals === true;\n"
        "    const basePlayer = {\n"
        "      x: +state.player.x.toFixed(3),\n"
        "      y: +state.player.y.toFixed(3),\n"
        "      z: +state.player.z.toFixed(3),\n"
        "      ...(isRpg ? { hp: state.player.hp, mana: state.player.mana } : {}),\n"
        "    };\n"
        "    return {\n"
        "      ...extra,\n"
        "      frame: state.frame,\n"
        "      time: state.time,\n"
        "      ready: state.ready,\n"
        "      phase: state.phase,\n"
        "      score: state.score,\n"
        "      ...(isRpg ? { resources: state.resources, wave: state.wave } : {}),\n"
        "      player: basePlayer,\n"
        "      entityCount: state.entities.length,\n"
        "      errorCount: state._errors.length,\n"
        "      errors: state._errors.slice(0, 4),\n"
        "      _scene: computeSceneTelemetry(),\n"
        "    };\n"
        "  },\n"
        "  act,\n"
        "  setState: (partial) => {\n"
        "    if (!partial || typeof partial !== 'object') return;\n"
        "    if (partial.player && typeof partial.player === 'object') Object.assign(state.player, partial.player);\n"
        "    for (const [k, v] of Object.entries(partial)) {\n"
        "      if (k !== 'player' && k in state) state[k] = v;\n"
        "    }\n"
        "  },\n"
        "  probeCoupling: () => {\n"
        "    const s = computeSceneTelemetry();\n"
        "    return {\n"
        "      heroScreenPct: s.playerScreenPct,\n"
        "      visibleCount: s.visibleMeshes.length,\n"
        "      offscreenCount: s.offscreenMeshes.length,\n"
        "      coplanarCount: s.coplanarPairs.length,\n"
        "      hasCustomRenderPass: s.hasCustomRenderPass,\n"
        "      colliderCount: worldIndex.colliders.length,\n"
        "      occluderCount: worldIndex.occluders.length,\n"
        "      errorCount: state._errors.length,\n"
        "      lightCount: s.lightCount,\n"
        "    };\n"
        "  },\n"
        "};\n",
        encoding="utf-8",
    )

    # Baseline game-tests.json (valid schema for `paprika3d check --ci`)
    (root / "game-tests.json").write_text(
        json.dumps(
            {
                "v": 1,
                "keypoints": [
                    {
                        "id": "boot-ready",
                        "title": "game boots cleanly and advances 5 frames",
                        "frames": 5,
                        "actions": [],
                        "state": {},
                        "expect": [
                            {"path": "ready", "op": "==", "value": True},
                            {"path": "frame", "op": ">=", "value": 5},
                            {"path": "phase", "op": "==", "value": "playing"},
                            {"path": "errorCount", "op": "==", "value": 0},
                        ],
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    if init_git:
        _git(root, "add", ".", check=True)
        status = _git(root, "status", "--porcelain").stdout.strip()
        if status:
            _git(
                root,
                "-c",
                "user.name=Paprika Swarm",
                "-c",
                "user.email=paprika-swarm@local",
                "commit",
                "-m",
                f"scaffold: {title} ({n_workers}-lane modular three.js game)",
                check=True,
            )

    return {
        "repo_root": str(root),
        "title": title,
        "workers": n_workers,
        "lanes": [l.lane_id for l in active_lanes],
        "head_sha": _git(root, "rev-parse", "HEAD").stdout.strip() if init_git else "",
        "preserved_sheets": preserved_sheets,
        "look_board": "refs/sheets/LOOK.png" if (root / "refs" / "sheets" / "LOOK.png").is_file() else "",
        "has_sourcing": (root / "paprika3d" / "sourcing.json").is_file(),
        "asset_count": len(set(asset_manifest.values())),
    }


_SPINE_LANES = frozenset({"world-terrain", "lighting-look"})
_POST_MERGE_LANES = frozenset({"tests-perf"})
_HEAVY_GEOMETRY_LANES = frozenset({"world-terrain", "lighting-look", "player-controls", "entities-ai"})
_WAVE2_PRIORITY_ORDER: tuple[str, ...] = (
    "lighting-look",
    "world-terrain",
    "player-controls",
    "entities-ai",
    "gameplay-loop",
    "hud-menus",
    "audio-juice",
    "tests-perf",
)


def build_solo_paprika_task(
    repo_root: Path | str,
    *,
    wave: int = 1,
    critique_items: Mapping[str, list[str]] | None = None,
    requirements: Sequence[Mapping[str, Any]] | None = None,
    scratchpad_text: str = "",
    claude_model: str | None = None,
    max_turns: int = 45,
    command_override: str | None = None,
    paprika_root: Path | str | None = None,
    style_skills: Sequence[str] = (),
    timeout_s: float = 900.0,
) -> WorkerTask:
    """Build one single-agent solo task owning the full game for head-to-head solo vs swarm benchmarks."""
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="medium",
        strict_mcp=False,
        mcp_config=".mcp.json",
        setting_sources="project,local",
        no_session_persistence=True,
    )
    all_mod_paths = tuple(l.owned_paths[0] for l in PAPRIKA_LANES[:DEFAULT_PAPRIKA_WORKERS])
    owned = ("src/state.js", *all_mod_paths, "game-tests.json")
    if wave > 1 and critique_items:
        notes = [item for items in critique_items.values() for item in items][:12]
        focus = "Critic polish targets for this wave:\n" + "\n".join(f"- {item}" for item in notes)
    else:
        focus = (
            "Build the complete playable 3D game cleanly across src/state.js, src/modules/*.js, and game-tests.json "
            "(with 4-6 deterministic gameplay keypoints covering boot, controls, and scoring/action transitions)."
        )
    skill_packet = _compile_style_skill_packet(paprika_root, style_skills, lane_id=None)
    req_handoff = _format_requirements_handoff(requirements, scratchpad_text, lane_id=None)
    prompt = (
        f"You are the Solo Paprika Builder on Wave {wave}.\n"
        f"Read BRIEF.md, LOOK.md, DESIGN.md, CHARACTERS.md, assets.json, src/state.js, and src/main.js first.\n"
        f"{focus}\n"
        f"{req_handoff}"
        f"{skill_packet}"
        f"Keep index.html, src/main.js, and src/registry.js intact; edit src/state.js, src/modules/*.js, and game-tests.json.\n"
        f"Use `ctx.loadGLB('<stem>')` / `ctx.resolveAsset('<stem>')` for assets in `assets.json`, `../fx.js` (`stage`, `tex`, `post`, `sfx`, `burst`, `trail`, `shake`) and `../geo.js` where helpful.\n"
        f"Use `paprika3d` MCP (`open`, `look`, `interact`, `feel`) to inspect your live render and fix framing, lighting, z-fighting, or control bugs.\n"
        f"Every keypoint in game-tests.json MUST include `\"state\": {{}}` as an object.\n"
        f"Verify syntax with `node --check` on modified JS files and run `paprika3d check --cwd . --url index.html --ci --json` if available.\n"
        f"Commit cleanly using: `git add src/ game-tests.json && git -c user.name='Paprika-Solo' -c user.email='solo@paprika.local' commit -m 'feat(solo): wave {wave} game build'`"
    )
    return WorkerTask(
        agent_id=f"w{wave}-solo",
        command=cmd,
        task=prompt,
        branch=f"swarm/w{wave}-solo",
        paths=owned,
        timeout_s=timeout_s,
    )


_CONTROL_CORE_LANES: tuple[str, ...] = ("world-terrain", "lighting-look", "player-controls")


def build_control_core_task(
    repo_root: Path | str,
    *,
    claude_model: str | None = None,
    max_turns: int = 18,
    attempt: int = 1,
    command_override: str | None = None,
) -> WorkerTask:
    """Stage 1A Sighted CPU Control Core: builds and visually verifies the playable core in Chrome before parallel fanout."""
    cmd = command_override or build_claude_worker_command(model=claude_model, max_turns=max_turns)
    owned = (
        "src/state.js",
        "src/modules/lighting-look.js",
        "src/modules/world-terrain.js",
        "src/modules/player-controls.js",
    )
    agent_id = "w1-control-core" if attempt == 1 else f"w1-control-core-r{attempt}"
    prompt = (
        "You are Paprika Swarm Stage 1A **Sighted CPU Control Core Architect** (`w1-control-core`).\n"
        "Your job is to build a **visually verified, joyful, playable vertical slice** in Chrome BEFORE 4+ parallel specialist cores fan out on top of your foundation (`entities-ai`, `gameplay-loop`, `hud-menus`, `audio-juice`, `tests-perf`).\n"
        "Read BRIEF.md, LOOK.md, DESIGN.md, CHARACTERS.md, assets.json, and src/main.js first.\n"
        "OWNERSHIP RULE: Edit ONLY `src/state.js`, `src/modules/lighting-look.js`, `src/modules/world-terrain.js`, and `src/modules/player-controls.js`.\n"
        "Do NOT edit index.html, src/main.js, src/registry.js, or the Stage 1B lanes (`entities-ai`, `gameplay-loop`, `hud-menus`, `audio-juice`, `tests-perf`).\n\n"
        "WHAT MAKES PAPRIKA3D GREAT — USE EVERY TOOL YOU HAVE:\n"
        "1. **Run `open` (url: `index.html`) EARLY** — `open` automatically writes `geo.js`, `fx.js`, `fx.d.ts`, and `navmesh.js` into the project folder! "
        "Import and USE `fx.js` (`import { stage, tex, post, foliage, crown, water, uv } from '../fx.js'`) and `geo.js` (`import { geo } from '../geo.js'`) so ground, stone, wood, gravel, court, foliage, lighting, and post-processing look handcrafted instead of flat untextured boxes!\n"
        "2. **Load pre-downloaded GLB assets cleanly (`assets.json`):** Check `assets.json` first. Load any `.glb` with `GLTFLoader` + `MeshoptDecoder` using `ctx.resolveAsset('<stem>')` so filenames NEVER 404! Keep a fast fallback visible only while loading and remove it cleanly on load.\n"
        "3. **Build the coherent 4-file core:**\n"
        "   - `src/state.js`: Export `WORLD_BOUNDS`, `CAMERA_SPEC` (choose a genre-accurate camera: low behind-the-back chase cam `fov: 50-58` for 3D platformers, elevated telephoto diorama framing the ENTIRE court + both players + trees for miniature/tennis games!), `LAYER_Y` (>= 0.03 vertical spacing), `PALETTE` (rich warm cohesive hexes, NEVER washed-out grey/monochrome orange!), `SCENE_BOM`, `claimSlot`, `PINOUT`, `CONTRACT`, `createInitialState()`, and `emitEvent()`.\n"
        "   - `src/modules/lighting-look.js`: Remove/replace `base_sun_light` or tune it with a wide player-following shadow frustum, sky/fog/hemisphere + warm key + cool rim lighting (or `stage()` from `../fx.js`), AND implement the brief's **signature visual effect** cleanly:\n"
        "     * For tilt-shift / pixel-art diorama: use `post(ctx.renderer, ctx.scene, ctx.camera, { pixelate: ..., dof: ..., grade: ..., vignette: ... })` from `../fx.js` OR a WebGL2-safe `EffectComposer` + `RenderPass` + `ShaderPass` + `OutputPass` via `ctx.setRenderPass((ctx, dt) => ...)` (NO dynamic GLSL array indexing like `m[idx]`; use pure arithmetic `bayer4`!).\n"
        "     * For camera occlusion dither: use `ctx.applyDitherOcclusion(mat)` on occluder materials and raycast camera->player every frame to fade blocking geometry cleanly.\n"
        "   - `src/modules/world-terrain.js`: Build rich, textured (`tex.noise`, `tex.wood`, `tex.bricks`, `foliage`, `crown`) playable architecture/court/platforms/landmarks/bonsai/arches with clear silhouette contrast and `userData.solid = true` on collidable platforms/walls (remember `ctx.refreshWorld()` updates `ctx.world` colliders!).\n"
        "   - `src/modules/player-controls.js`: Build the expressive hero (`player` — GLB or multi-part articulated character with contact shadow) + responsive controls + real `ctx.world.groundAt(x, z, p.y)` / `ctx.world.resolveMove(p, 0.4, 1.4)` platform & wall collision + all core movement/action inputs so Stage 1B lanes plug straight into live player movement/events!\n"
        "4. **MANDATORY VISUAL & PLAYABILITY GATE BEFORE COMMITTING:**\n"
        "   - Call `open` (`url: 'index.html'`) -> confirm **zero 404s** and **zero console errors**.\n"
        "   - Call `look` -> inspect the actual screenshot! Fix any `Lighting:` shadow gap, `Never visible:` key landmark/tree/court side, flat untextured surface (`detail < 2`), or weak signature shader BEFORE finishing!\n"
        "   - Call `interact` with real movement/action keys (`KeyW`, `KeyD`, `Space`, etc.) -> confirm `player` moves/acts cleanly and `errorCount === 0`.\n"
        "5. Verify syntax with `node --check src/state.js src/modules/lighting-look.js src/modules/world-terrain.js src/modules/player-controls.js` and commit ONLY your 4 owned files:\n"
        "`git add src/state.js src/modules/lighting-look.js src/modules/world-terrain.js src/modules/player-controls.js && "
        "git -c user.name='Paprika-control-core' -c user.email='control-core@paprika.local' commit -m 'feat(control-core): sighted playable vertical slice'`"
    )
    return WorkerTask(
        agent_id=agent_id,
        command=cmd,
        task=prompt,
        branch=f"swarm/{agent_id}",
        paths=owned,
        timeout_s=420.0,
    )


def _disable_js_hook(source: str, hook_name: str) -> str | None:
    """Deterministically stub out a single method (`step`, `onInput`, `observe`) inside `export default { ... }`."""
    pattern = re.compile(rf"(^\s*{re.escape(hook_name)}\s*\([^)]*\)\s*\{{)", re.MULTILINE)
    m = pattern.search(source)
    if not m:
        return None
    brace_start = m.end() - 1
    depth = 0
    i = brace_start
    n = len(source)
    in_str: str | None = None
    while i < n:
        ch = source[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return source[: brace_start + 1] + " /* spliced by ddmin */ }" + source[i + 1 :]
        i += 1
    return None


def _disable_set_render_pass(source: str) -> str | None:
    """Deterministically bypass `ctx.setRenderPass(...)` calls while preserving lighting/sky/shadows in `init`."""
    idx = source.find("setRenderPass(")
    if idx < 0:
        return None
    start = source.rfind("ctx.", max(0, idx - 8), idx)
    call_start = start if start >= 0 else idx
    paren_start = source.find("(", idx)
    depth = 0
    i = paren_start
    n = len(source)
    in_str: str | None = None
    while i < n:
        ch = source[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    if end < n and source[end] == ";":
                        end += 1
                    return source[:call_start] + "/* setRenderPass spliced by ddmin */" + source[end:]
        i += 1
    return None


def _fix_module_relative_imports(source: str) -> str | None:
    """Fix common relative/default import typos & MeshoptDecoder path typos inside `src/modules/<lane>.js`."""
    patched = re.sub(r"""(['"])(?:\.\./\.\./|\./)state\.js\1""", r"\1../state.js\1", source)
    patched = re.sub(r"""(['"])(?:\.\./|\./)fx\.js\1""", r"\1../../fx.js\1", patched)
    patched = re.sub(r"""(['"])(?:\.\./|\./)geo\.js\1""", r"\1../../geo.js\1", patched)
    patched = re.sub(
        r"""(['"])three/addons/libs/(?:MeshoptDecoder(?:\.module)?|meshopt_decoder)\.js\1""",
        r"\1three/addons/libs/meshopt_decoder.module.js\1",
        patched,
    )
    patched = re.sub(r"""\bimport\s+([A-Za-z_$][\w$]*)\s+from\s+(['"])\.\./state\.js\2""", r"import * as \1 from \2../state.js\2", patched)
    return patched if patched != source else None


def _fix_boot_phase(source: str) -> str | None:
    """Keep `state.phase === 'playing'` at boot by redirecting match sub-phase writes (`serve`/`ready`/`aim`/`idle`) to `state.subphase`."""
    patched = re.sub(
        r"""\b((?:ctx\.)?state)\.phase\s*=\s*(['"])(serve|serving|ready|aim|aiming|idle|waiting|title|intro|pre_serve|pre-serve)\2""",
        r"\1.subphase = \2\3\2",
        source,
    )
    return patched if patched != source else None


def build_ddmin_js_resolver() -> ResolverCallback:
    """Zero-LLM delta-debugging block splicer for failing single-module JS commits.

    When a single `src/modules/<lane>.js` commit fails `paprika3d check --ci`, progressively splices
    out the single faulting hook (`setRenderPass`, `step`, `onInput`) via fast local checks instead
    of discarding the entire module back to a 19-line stub.
    """

    def _resolve(
        wt: Path,
        brief: str,
        merge_state: dict[str, Any],
        verification_failure: str | None,
        verify_fn: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        if not verification_failure:
            return {"strategy": "ddmin_skip", "reason": "no_verification_failure"}
        diff_out = _git(wt, "diff", "--name-only", "HEAD").stdout
        js_mods = [
            p.strip()
            for p in diff_out.splitlines()
            if p.strip().startswith("src/modules/") and p.strip().endswith(".js")
        ]
        if len(js_mods) != 1:
            return {"strategy": "ddmin_skip", "reason": f"expected 1 module, got {len(js_mods)}"}
        target = wt / js_mods[0]
        if not target.is_file():
            return {"strategy": "ddmin_skip", "reason": "missing_file"}
        orig = target.read_text(encoding="utf-8")
        if len(orig.splitlines()) < 30:
            return {"strategy": "ddmin_skip", "reason": "stub_too_short"}

        fixed_imports = _fix_module_relative_imports(orig)
        fixed_phase = _fix_boot_phase(orig)
        candidates: list[tuple[str, str | None]] = [
            ("fix_relative_imports", fixed_imports),
            ("fix_boot_phase", fixed_phase),
            ("fix_imports_and_phase", _fix_boot_phase(fixed_imports) if fixed_imports else None),
            ("splice_render_pass", _disable_set_render_pass(orig)),
            ("splice_step", _disable_js_hook(orig, "step")),
            ("splice_on_input", _disable_js_hook(orig, "onInput")),
        ]
        # Combined fallback: splice both setRenderPass and step if both faulted
        rp_off = candidates[3][1]
        if rp_off:
            candidates.append(("splice_render_pass_and_step", _disable_js_hook(rp_off, "step")))

        for name, patched in candidates:
            if not patched or patched == orig:
                continue
            target.write_text(patched, encoding="utf-8")
            syn = subprocess.run(["node", "--check", str(target)], capture_output=True, text=True, check=False)
            if syn.returncode != 0:
                continue
            v = verify_fn()
            if v.get("passed"):
                return {
                    "strategy": "ddmin_js_splice",
                    "splice": name,
                    "path": js_mods[0],
                    "kept_lines": len(patched.splitlines()),
                    "orig_lines": len(orig.splitlines()),
                }

        target.write_text(orig, encoding="utf-8")
        return {"strategy": "ddmin_exhausted", "path": js_mods[0]}

    return _resolve


def _read_repo_file_at_ref(repo_root: Path | str, rel_path: str, ref: str | None = None) -> str:
    """Read a repo file from a git ref (`swarm/integration`), falling back to the working tree."""
    root = Path(repo_root).resolve()
    if ref:
        res = _git(root, "show", f"{ref}:{rel_path}")
        if res.returncode == 0:
            return res.stdout
    fp = root / rel_path
    if fp.is_file():
        try:
            return fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    return ""


def _compile_live_context_packet(
    repo_root: Path | str,
    files: Sequence[tuple[str, int]],
    *,
    ref: str | None = None,
    numbered: bool = False,
) -> str:
    """Push-compile bounded live repo files directly into `$SWARM_TASK` so workers write on Turn 1 with 0 Reads."""
    blocks: list[str] = []
    for rel_path, max_chars in files:
        text = _read_repo_file_at_ref(repo_root, rel_path, ref=ref).strip()
        if not text:
            continue
        if numbered:
            lines = [f"{i + 1:3d}: {ln}" for i, ln in enumerate(text.splitlines())]
            text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n... (truncated)"
        blocks.append(f"=== {rel_path} ===\n{text}")
    if not blocks:
        return ""
    return "\n\nPRE-COMPILED LIVE CONTEXT (already current at HEAD — do NOT waste turns re-reading these files):\n" + "\n\n".join(blocks) + "\n"


_STYLE_SKILL_NAMES = frozenset({
    "pixel-diorama",
    "papercraft",
    "psx-lowpoly",
    "painterly",
    "ghibli-anime",
    "dither-1bit",
    "moebius-sable",
    "claymation",
    "comic-halftone",
    "voxel-art",
    "inkworks",
    "crosshatch-sketch",
    "living-ascii",
    "pixelcore",
})
_ASSET_SKILL_NAMES = frozenset({
    "ez-tree",
    "procedural-buildings",
    "procedural-worlds",
    "procedural-ik",
    "procedural-rocks",
    "prop-craft",
})
_STYLE_SKILL_LANES = frozenset({"lighting-look", "world-terrain", "player-controls", "surgeon"})
_ASSET_SKILL_LANES = frozenset({"world-terrain", "entities-ai", "player-controls", "surgeon"})


def _compile_style_skill_packet(
    paprika_root: Path | str | None,
    style_skills: Sequence[str],
    *,
    lane_id: str,
    max_chars_per_skill: int = 2400,
) -> str:
    """Inject bounded excerpts of matched `paprika3d` v0.4.7 art-style / procedural-asset skills for a lane."""
    if not paprika_root or not style_skills:
        return ""
    skills_dir = Path(paprika_root).resolve() / "skills"
    if not skills_dir.is_dir():
        return ""
    blocks: list[str] = []
    for raw in style_skills:
        name = str(raw).strip()
        if not name or name == "threejs-game":
            continue
        is_style = name in _STYLE_SKILL_NAMES
        is_asset = name in _ASSET_SKILL_NAMES
        if is_style and lane_id not in _STYLE_SKILL_LANES:
            continue
        if is_asset and lane_id not in _ASSET_SKILL_LANES:
            continue
        if not is_style and not is_asset and lane_id != "surgeon":
            continue
        skill_md = skills_dir / name / "SKILL.md"
        if not skill_md.is_file():
            continue
        txt = skill_md.read_text(encoding="utf-8", errors="replace").strip()
        if len(txt) > max_chars_per_skill:
            txt = txt[:max_chars_per_skill] + "\n... (truncated — read full SKILL.md or example/ if needed)"
        extras: list[str] = []
        for sub in ("example", "templates", "references"):
            sub_dir = skills_dir / name / sub
            if sub_dir.is_dir():
                sample_files = [str(p.relative_to(skills_dir / name)) for p in sorted(sub_dir.rglob("*")) if p.is_file()][:6]
                if sample_files:
                    extras.append(f"{sub}: {', '.join(sample_files)}")
        extra_line = f"\nTemplate/reference files under `{skills_dir / name}`: {'; '.join(extras)}" if extras else ""
        blocks.append(f"=== MATCHED PAPRIKA3D SKILL: {name} (`{skill_md}`) ===\n{txt}{extra_line}")
        if len(blocks) >= 2:
            break
    if not blocks:
        return ""
    return (
        "\n\nMATCHED PAPRIKA3D STYLE / ASSET SKILLS (reuse these verified shaders, look contracts, and generators instead of reinventing from scratch!):\n"
        + "\n\n".join(blocks)
        + "\n"
    )


def build_preprod_refs_task(
    repo_root: Path | str,
    *,
    claude_model: str | None = None,
    max_turns: int = 8,
    paprika_root: Path | str | None = None,
    command_override: str | None = None,
    source_ref: str | None = None,
) -> WorkerTask:
    """Stage 0A (parallel) Visual Reference Gatherer (`w0-refs`): follows `paprika-make/refs.md` into `refs/`."""
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="low",
        strict_mcp=True,
        setting_sources="project,local",
        no_session_persistence=True,
    )
    owned = ("refs",)
    context_packet = _compile_live_context_packet(
        repo_root,
        [("BRIEF.md", 2200), ("LOOK.md", 1200)],
        ref=source_ref,
    )
    refs_doc = ""
    if paprika_root:
        refs_md = Path(paprika_root).resolve() / "skills" / "paprika-make" / "refs.md"
        if refs_md.is_file():
            refs_doc = "\nREFERENCE RULES (`skills/paprika-make/refs.md`):\n" + refs_md.read_text(encoding="utf-8", errors="replace").strip()[:1600] + "\n"
    prompt = (
        "You are Paprika Swarm Stage 0A **Visual Reference Gatherer** (`w0-refs`, `paprika-make` Step 2).\n"
        "FAST & DISJOINT (<= 6 tool calls, < 90s): Edit ONLY files under `refs/`.\n"
        f"{refs_doc}"
        "1. Search Wikimedia Commons and/or Openverse (no API key required) for 3–4 crisp, high-signal bitmap images matching the theme/style/environment in BRIEF.md.\n"
        "2. Download them into `refs/01.<ext>`, `refs/02.<ext>`, ... (use Wikimedia `thumburl` at 1280px; skip any 429/failed download immediately — never stall!).\n"
        "3. Write a concise `refs/study-notes.md` listing each kept `refs/0N.<ext>` path, what it shows, its licence, source URL, and 3–4 concrete color/composition cues for `LOOK.md`.\n"
        "4. If network search returns nothing, still write `refs/study-notes.md` noting `no web references fetched` and exit cleanly.\n"
        "5. Commit ONLY `refs/`:\n"
        "`git add refs && git -c user.name='Paprika-refs' -c user.email='refs@paprika.local' commit -m 'chore(preprod): gather visual references and study notes'`\n"
        f"{context_packet}"
    )
    return WorkerTask(
        agent_id="w0-refs",
        command=cmd,
        task=prompt,
        branch="swarm/w0-refs",
        paths=owned,
        timeout_s=180.0,
    )


def build_preprod_assets_task(
    repo_root: Path | str,
    *,
    claude_model: str | None = None,
    max_turns: int = 12,
    paprika_root: Path | str | None = None,
    style_skills: Sequence[str] = (),
    command_override: str | None = None,
    source_ref: str | None = None,
) -> WorkerTask:
    """Stage 0A (parallel) Asset Sourcer & Vetter (`w0-assets`): `asset_search` + mandatory `model_audit`/`model_look` + optional `decision_critic vet`."""
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="medium",
        strict_mcp=True,
        mcp_config=".mcp.json",
        setting_sources="project,local",
        no_session_persistence=True,
    )
    owned = ("assets", "assets.json", "CREDITS.md", "paprika3d")
    context_packet = _compile_live_context_packet(
        repo_root,
        [("BRIEF.md", 2400), ("LOOK.md", 1200), ("CHARACTERS.md", 1000), ("assets.json", 600)],
        ref=source_ref,
    )
    skill_line = f"Matched paprika3d style/asset skills: {', '.join(style_skills)}.\n" if style_skills else ""
    prompt = (
        "You are Paprika Swarm Stage 0A **Asset Sourcer & Vetter** (`w0-assets`, `paprika-make` Step 2–3).\n"
        "DISJOINT OWNERSHIP: Edit ONLY `assets/`, `assets.json`, `CREDITS.md`, and `paprika3d/sourcing.json` (do NOT touch `refs/` or `*.md` sheets — `w0-refs` and `w0-sheets` own those!).\n"
        f"{skill_line}"
        "EXECUTION STEPS (<= 10 tool calls):\n"
        "1. Use `asset_search` + `pick` into `assets/` for 2–4 key visual items from BRIEF.md (hero character if requested, 1 key landmark/tree, 1 PBR ground texture `kind: 'texture'`, optional HDRI `kind: 'hdri'`). Keep `CREDITS.md` and `paprika3d/sourcing.json`.\n"
        "2. **MANDATORY PRE-BUILD ASSET VETTING (do NOT skip!):**\n"
        "   - Run `model_audit` on EVERY picked `.glb` in `assets/`. Reject and delete any GLB with > 20 MB textures, > 80k triangles, or broken extreme axis ratios (e.g., 1000:1 scale mismatch) — pick a cleaner alternative or leave that item procedural.\n"
        "   - Run `model_look` on the primary hero/landmark GLB to visually verify orientation and style fit (reject photoreal/muddy scans that clash with a bright stylized prompt!). If `GEMINI_API_KEY` is set, you may also run `python3 -m swarm_coordinator.decision_critic vet --item '<name>' --style '<style>' <preview.png>`.\n"
        "3. Refresh `assets.json` so every kept file in `assets/` is indexed, then commit ONLY your owned paths:\n"
        "`for p in assets assets.json CREDITS.md paprika3d/sourcing.json; do [ -e \"$p\" ] && git add \"$p\"; done; "
        "git -c user.name='Paprika-assets' -c user.email='assets@paprika.local' commit -m 'chore(preprod): source and audit vetted 3D assets'`\n"
        f"{context_packet}"
    )
    return WorkerTask(
        agent_id="w0-assets",
        command=cmd,
        task=prompt,
        branch="swarm/w0-assets",
        paths=owned,
        timeout_s=300.0,
    )


def build_preprod_sheets_task(
    repo_root: Path | str,
    *,
    claude_model: str | None = None,
    max_turns: int = 16,
    paprika_root: Path | str | None = None,
    style_skills: Sequence[str] = (),
    command_override: str | None = None,
    source_ref: str | None = None,
) -> WorkerTask:
    """Stage 0B Sheet Author & Look Board Director (`w0-sheets`): writes sheets from `refs/` + vetted `assets/`, renders visual `LOOK.png`, verifies `sheet({ check: true })`."""
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="medium",
        strict_mcp=True,
        mcp_config=".mcp.json",
        setting_sources="project,local",
        no_session_persistence=True,
    )
    owned = ("BRIEF.md", "LOOK.md", "DESIGN.md", "CHARACTERS.md", "refs/sheets")
    context_packet = _compile_live_context_packet(
        repo_root,
        [
            ("BRIEF.md", 2400),
            ("refs/study-notes.md", 1600),
            ("assets.json", 1000),
            ("paprika3d/sourcing.json", 800),
            ("assets/CREDITS.md", 600),
        ],
        ref=source_ref,
    )
    skill_line = f"Matched paprika3d skills: {', '.join(style_skills)}.\n" if style_skills else ""
    sheets_ref = (
        f"Follow `{Path(paprika_root).resolve() / 'skills' / 'paprika-make' / 'sheets.md'}` section 'With no person, or without a tool' (auto-pick free sources and log `picked by builder`).\n"
        if paprika_root
        else ""
    )
    prompt = (
        "You are Paprika Swarm Stage 0B **Sheet Author & Look Board Director** (`w0-sheets`, `paprika-make` Steps 3–4).\n"
        "Stage 0A already gathered visual references under `refs/` and audited GLB/texture assets under `assets/`.\n"
        f"{sheets_ref}{skill_line}"
        "EXECUTION STEPS (batch writes fast so you ALWAYS reach step 3 & 4 with turns to spare!):\n"
        "1. In turns 1–2, batch-write ALL FOUR sheets in parallel using `refs/study-notes.md` and `assets/` from the context below (do NOT waste turns reading `refs/` one by one):\n"
        "   - `LOOK.md`: Concrete hex palette, lighting rig, camera framing, signature post-pass/style contract, and **`## Checks`** with 3–5 exact visual checks verifiable in `look`.\n"
        "   - `CHARACTERS.md`: Every key character and hero prop with silhouette, colors, scale, and an explicit **`Source:`** line matching the audited `assets/<file>.glb` (or `by design: procedural ...`). Never list deleted/unloaded assets!\n"
        "   - `DESIGN.md`: `## Core Loop`, `## Controls`, `## Scoring & Win/Loss`, and `## Decision log` (`builder, unasked`).\n"
        "   - `BRIEF.md`: Update `## Must have` and `## Sheets` so they bind `LOOK.md` Checks, `CHARACTERS.md` Sources, `DESIGN.md` Core Loop & Controls, and `refs/sheets/LOOK.png`.\n"
        "2. **MANDATORY — Render a REAL visual moodboard (`refs/sheets/LOOK.png`):** Immediately after writing the 4 markdown sheets, call `sheet` (free canvas mode) passing the actual `refs/01.*` pictures (if present) alongside your sampled hex palette so `refs/sheets/LOOK.png` exists on disk — NEVER exit without creating `refs/sheets/LOOK.png`!\n"
        "3. **Mandatory completeness gate (`sheet({ check: true })`):** Call `sheet` with `{ check: true }`; fix any missing sheet/check/source/decision-log line it reports before committing!\n"
        "4. Commit ONLY your owned sheet files (explicitly including `refs/sheets/LOOK.png`):\n"
        "`git add BRIEF.md LOOK.md DESIGN.md CHARACTERS.md && [ -d refs/sheets ] && git add refs/sheets || true; "
        "git -c user.name='Paprika-sheets' -c user.email='sheets@paprika.local' commit -m 'chore(preprod): write verified paprika-make sheets and LOOK.png'`\n"
        f"{context_packet}"
    )
    return WorkerTask(
        agent_id="w0-sheets",
        command=cmd,
        task=prompt,
        branch="swarm/w0-sheets",
        paths=owned,
        timeout_s=300.0,
    )


def build_preproduction_task(
    repo_root: Path | str,
    *,
    claude_model: str | None = None,
    max_turns: int = 16,
    paprika_root: Path | str | None = None,
    style_skills: Sequence[str] = (),
    command_override: str | None = None,
    source_ref: str | None = None,
) -> WorkerTask:
    """Stage 0 Headless `paprika-make` Pre-Production: `asset_search` picks, optional `model_run` hero, standard sheets + `LOOK.png`."""
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="medium",
        strict_mcp=True,
        mcp_config=".mcp.json",
        setting_sources="project,local",
        no_session_persistence=True,
    )
    owned = (
        "BRIEF.md",
        "LOOK.md",
        "DESIGN.md",
        "CHARACTERS.md",
        "CREDITS.md",
        "assets.json",
        "assets",
        "refs",
        "paprika3d",
    )
    context_packet = _compile_live_context_packet(
        repo_root,
        [("BRIEF.md", 2600), ("LOOK.md", 1600), ("DESIGN.md", 1600), ("CHARACTERS.md", 1000), ("assets.json", 800)],
        ref=source_ref,
    )
    skill_line = (
        f"Matched paprika3d skills for this request: {', '.join(style_skills)}.\n"
        if style_skills
        else ""
    )
    sheets_ref = (
        f"Follow `{Path(paprika_root).resolve() / 'skills' / 'paprika-make' / 'sheets.md'}` section 'With no person, or without a tool' (no AskUserQuestion; auto-pick recommended free sources and log `picked by builder`).\n"
        if paprika_root
        else "Follow standard paprika-make headless pre-production rules (no AskUserQuestion; auto-pick recommended free sources and log `picked by builder`).\n"
    )
    prompt = (
        "You are Paprika Swarm Stage 0 **Pre-Production Director** (`w0-preprod`, standard `paprika-make` Steps 2–4).\n"
        "Prepare rich, concrete reference sheets and real library assets BEFORE Stage 1A/1B parallel coding lanes start! Do NOT write JS game modules.\n"
        f"{sheets_ref}"
        f"{skill_line}"
        "EXECUTION STEPS (<= 14 tool calls, stay focused and fast):\n"
        "1. **Source real assets first (`asset_search`):** Search `paprika3d`'s hosted library (`asset_search` + `pick` into `assets/`) for 2–4 key visual items from BRIEF.md (hero/character, key environment landmark/tree/prop, PBR ground texture `kind: 'texture'`, or HDRI sky `kind: 'hdri'`). Keep `CREDITS.md` and `paprika3d/sourcing.json`.\n"
        "2. **Custom hero bench (only if `asset_search` lacks a fit for the main hero):** Optionally build and verify the hero from 4 angles with `model_run` + `model_look` and save it into `assets/`.\n"
        "3. **Write standard `paprika-make` sheets:**\n"
        "   - `LOOK.md`: Concrete hex palette, lighting rig, camera framing, signature post-pass/style contract, and **`## Checks`** with 3–5 exact visual checks verifiable in `look`.\n"
        "   - `CHARACTERS.md`: Every key character and hero prop with silhouette, colors, scale, and an explicit **`Source:`** line (`assets/<file>.glb` picked via `asset_search`, `model_run`, or `by design: procedural ...`).\n"
        "   - `DESIGN.md`: `## Core Loop`, `## Controls`, `## Scoring & Win/Loss`, and `## Decision log` (`builder, unasked`).\n"
        "   - `BRIEF.md`: Update `## Must have` so it binds `LOOK.md` Checks, `CHARACTERS.md` Sources, and `DESIGN.md` Core Loop & Controls.\n"
        "4. **Make a free look board (`refs/sheets/LOOK.png`):** If you have references or rendered previews, call `sheet` (free canvas mode, no paid key) to write `refs/sheets/LOOK.png`.\n"
        "5. **Refresh `assets.json`** (run a 1-line python snippet or update `assets.json` so every file in `assets/` is mapped by filename & stem), then commit all pre-production artifacts cleanly:\n"
        "`git add BRIEF.md LOOK.md DESIGN.md CHARACTERS.md assets.json && "
        "for p in CREDITS.md assets refs paprika3d/sourcing.json; do [ -e \"$p\" ] && git add \"$p\"; done; "
        "git -c user.name='Paprika-preprod' -c user.email='preprod@paprika.local' commit -m 'chore(preprod): paprika-make sheets, assets, and look board'`\n"
        f"{context_packet}"
    )
    return WorkerTask(
        agent_id="w0-preprod",
        command=cmd,
        task=prompt,
        branch="swarm/w0-preprod",
        paths=owned,
        timeout_s=480.0,
    )


def build_contract_task(
    repo_root: Path | str,
    *,
    claude_model: str | None = None,
    max_turns: int = 8,
    attempt: int = 1,
    command_override: str | None = None,
    source_ref: str | None = None,
) -> WorkerTask:
    """Stage 1A Fast MCP-free Executable Contract Architect: defines `src/state.js` schema in ~25s (`--effort low`)."""
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="low",
        strict_mcp=True,
        setting_sources="project,local",
        no_session_persistence=True,
    )
    owned = ("src/state.js",)
    agent_id = "w1-contract" if attempt == 1 else f"w1-contract-r{attempt}"
    context_packet = _compile_live_context_packet(
        repo_root,
        [
            ("BRIEF.md", 2600),
            ("LOOK.md", 1600),
            ("DESIGN.md", 1600),
            ("CHARACTERS.md", 1400),
            ("assets.json", 800),
            ("paprika3d/sourcing.json", 800),
            ("src/state.js", 2200),
        ],
        ref=source_ref,
    )
    prompt = (
        "You are Paprika Swarm Stage 1A **Executable Spatial & State Contract Architect** (`w1-contract`).\n"
        "FINISH ON TURN 1-2 (<30s) — BRIEF.md, LOOK.md, DESIGN.md, assets.json, and src/state.js are PRE-COMPILED below, so emit `Write` on `src/state.js` immediately without extra Read calls!\n"
        "ALL 7 parallel teammates (`world-terrain`, `lighting-look`, `player-controls`, `entities-ai`, `gameplay-loop`, `hud-menus`, `audio-juice`) launch immediately after your commit!\n"
        "OWNERSHIP RULE: Edit ONLY `src/state.js`. Do NOT edit any other file.\n"
        "In `src/state.js`, keep `WORLD_BOUNDS`, `createInitialState()`, and `emitEvent()`, and export:\n"
        "1. `CAMERA_SPEC`: `{ offset: [dx, dy, dz], lookOffset: [0, 0.4, 0], fov: 30, damping: 6, followPlayer: true }` — "
        "`src/main.js` AUTOMATICALLY drives `state.cameraRig` from `CAMERA_SPEC`! Choose a **genre-accurate** camera:\n"
        "   - For 3D action platformers: low behind-the-back chase cam (`offset: [0, 3.8, 8.2]`, `lookOffset: [0, 1.2, 0]`, `fov: 50`, `followPlayer: true`) so sky, platforms, vertical height, hero (`>= 2%` of frame), and foreground occluders read clearly.\n"
        "   - For miniature diorama / court sports (tennis, RTS, train): elevated three-quarter telephoto framing the ENTIRE court/stage + BOTH chunky characters (`>= 1.6` units tall, UNCLIPPED from bottom edge!) + BOTH baselines + ALL 4 tray rims + bonsai/lantern/bench (`followPlayer: false` for fixed court sports like tennis, `offset: [0, 10.5, 16.0]`, `lookOffset: [0, 0.2, 0.4]`, `fov: 30`, `target: [0, 0.2, 0.4]`)!\n"
        "2. `SIGHTLINE_CORRIDOR`: `{ playerStart: [x, y, z], clearRadius: 4.5, cameraPos: [...], forbiddenZones: [...] }` — "
        "explicitly reserve a clear, unoccluded corridor between camera and `playerStart` so NO building or tree blocks the hero at Frame 0!\n"
        "3. `LAYER_Y`: disjoint vertical stacking heights (`ground: 0.0, water: 0.025, trackBed: 0.06, shadows: 0.095, platforms: 0.14, buildings: 0.16, rails: 0.19`) "
        "so no two horizontal surfaces ever coplanar z-fight!\n"
        "4. `SCENE_BOM`: a flat single-owner dictionary mapping EVERY required signature visual asset from `BRIEF.md` to EXACTLY ONE lane ID "
        "(adapted strictly to this game's `BRIEF.md` — NEVER invent assets from other genres like train tracks or RPG HP bars!), "
        "PLUS KEEP the pre-baked host-safe `claimSlot(scene, laneId, slotName, obj)` ownership registry intact — NEVER call `scene.add(obj)` inside `claimSlot` (modules add their own meshes or parent them to characters; reparenting inside `claimSlot` breaks hand-held items and non-Object3D buses)!\n"
        "   - For any arena/court/tray/platform layout, ALWAYS export explicit axis-named bounds (e.g. `COURT = { halfX, halfZ }` where players/camera align along `Z` and sidelines run along `Z` at `x = ±halfX`, NEVER ambiguous `width`/`length`!) so `world-terrain`, `player-controls`, and `entities-ai` never rotate the court 90 degrees relative to lines or players!\n"
        "5. `PINOUT`: pure canonical constructors & formatters shared across lanes (e.g. `createEntity`/`createBall`/`createCollectible` always returning non-empty `id`, `type`, `label`, `color`, `x, y, z` so undefined labels never appear).\n"
        "6. `PALETTE`: concrete hex colors from `LOOK.md` (`sky`, `fog`, `ground`, `accent`, `primary`, `secondary`, `danger`, `gold`).\n"
        "7. `CONTRACT`: concrete typed schema listing exact `sharedKeys`, exact `events`, exact `landmarks` (strictly OUTSIDE `SIGHTLINE_CORRIDOR` and INSIDE `WORLD_BOUNDS`), exact `controls`, and `authority` (single-owner write table so parallel lanes never fight over ball/player/score state — e.g. `player-controls` owns player kinematics + swing/jump events; `entities-ai` owns opponent/NPC/collectible AI & active ball return swings; `gameplay-loop` owns ball/objective physics, scoring, and auto-play start within <=30 frames with NO blocking 'PRESS SPACE TO SERVE' gate).\n"
        "8. Populate initial game-specific fields cleanly inside `createInitialState()` (preserving `frame`, `time`, `ready`, `phase: 'playing'` — NEVER change `phase` away from `'playing'` at boot, use `subphase` or `meta.matchPhase` for serve/rally states — plus `score`, `combo`, `resources`, `wave`, `bounds`, `player`, `entities`, `switches`, `events`, `meta`), and end with `export default { WORLD_BOUNDS, CAMERA_SPEC, SIGHTLINE_CORRIDOR, LAYER_Y, SCENE_BOM, PINOUT, PALETTE, CONTRACT, claimSlot, createInitialState, emitEvent };` so both named and default imports of `../state.js` always work!\n"
        f"{context_packet}"
        "Verify syntax with `node --check src/state.js` and commit immediately using:\n"
        "`git add src/state.js && git -c user.name='Paprika-contract' -c user.email='contract@paprika.local' commit -m 'feat(contract): executable spatial and state contract in src/state.js'`"
    )
    return WorkerTask(
        agent_id=agent_id,
        command=cmd,
        task=prompt,
        branch=f"swarm/{agent_id}",
        paths=owned,
    )


build_spine_task = build_contract_task


def build_tests_perf_task(
    repo_root: Path | str,
    *,
    wave: int = 1,
    claude_model: str | None = None,
    max_turns: int = 8,
    paprika_bin: str = "npx -y paprika3d",
    command_override: str | None = None,
    source_ref: str | None = None,
) -> WorkerTask:
    """Stage 1C Post-Merge `tests-perf` task: runs AFTER all gameplay lanes merge to write real keypoints fast (<60s, `--effort low`)."""
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=min(max_turns, 8),
        effort="low",
        strict_mcp=True,
        setting_sources="project,local",
        no_session_persistence=True,
    )
    owned = ("src/modules/tests-perf.js", "game-tests.json")
    context_packet = _compile_live_context_packet(
        repo_root,
        [
            ("DESIGN.md", 1200),
            ("src/state.js", 3500),
            ("game-tests.json", 1200),
            ("src/modules/player-controls.js", 2500),
            ("src/modules/gameplay-loop.js", 2000),
        ],
        ref=source_ref,
    )
    prompt = (
        f"You are Paprika Swarm Stage 1C **Post-Merge QA Engineer** (`tests-perf`) on Wave {wave}.\n"
        "FINISH FAST (<= 3 tool calls, < 60s — do NOT call MCP tools or read unrelated files) — `DESIGN.md`, `src/state.js`, `game-tests.json`, `src/modules/player-controls.js`, and `src/modules/gameplay-loop.js` are PRE-COMPILED below!\n"
        "OWNERSHIP RULE: Edit ONLY `src/modules/tests-perf.js` and `game-tests.json`.\n"
        "1. Keep `src/modules/tests-perf.js` tiny (< 25 lines) exposing clean diagnostic metrics in `observe(ctx)` without breaking existing keys.\n"
        "2. In `game-tests.json`: keep `boot-ready` (with `errorCount: 0`, `_scene.hasCustomRenderPass == true`) and add 3-4 REAL deterministic gameplay keypoints exercising actual controls AND at least ONE end-to-end core-loop assertion from `DESIGN.md` (e.g. score/rally/combo/pickup/ball-in-play transition, not just keypress movement!) plus `_scene.lightCount >= 1`.\n"
        "CRITICAL `game-tests.json` ACTIONS SCHEMA (use ONLY these valid paprika3d step objects — NEVER `{\"type\":\"keydown\"}`!):\n"
        "- Hold key N frames: `{\"key\": \"ArrowRight\", \"frames\": 10}` or `{\"key\": \"KeyD\", \"frames\": 6}` or `{\"key\": \"Space\", \"frames\": 4}`\n"
        "- Press/release key: `{\"key\": \"KeyJ\", \"down\": true}` / `{\"key\": \"KeyJ\", \"down\": false}`\n"
        "- Step simulation: `{\"wait\": 15}` | Custom act: `{\"action\": \"serve\"}`\n"
        "Every keypoint MUST include `\"state\": {}` as an object plus `id`, `title`, `frames`, `actions`, `expect`.\n"
        f"{context_packet}"
        f"3. Run ONE fast CLI check: `{paprika_bin} check --cwd . --url index.html --ci --json` to confirm 100% pass, then commit IMMEDIATELY:\n"
        "`git add src/modules/tests-perf.js game-tests.json && "
        "git -c user.name='Paprika-tests-perf' -c user.email='tests-perf@paprika.local' commit -m 'test(tests-perf): add real gameplay keypoints'`"
    )
    return WorkerTask(
        agent_id=f"w{wave}-tests-perf",
        command=cmd,
        task=prompt,
        branch=f"swarm/w{wave}-tests-perf",
        paths=owned,
        timeout_s=180.0,
    )


def build_paprika_tasks(
    repo_root: Path | str,
    *,
    workers: int = DEFAULT_PAPRIKA_WORKERS,
    wave: int = 1,
    critique_items: Mapping[str, list[str]] | None = None,
    requirements: Sequence[Mapping[str, Any]] | None = None,
    scratchpad_text: str = "",
    claude_model: str | None = None,
    max_turns: int = 20,
    command_override: str | None = None,
    exclude_lanes: Sequence[str] = (),
    include_lanes: Sequence[str] | None = None,
    stage_note: str = "",
    heavy_timeout_s: float = 900.0,
    light_timeout_s: float = 420.0,
    source_ref: str | None = None,
    builder_paprika_mcp: bool = False,
    paprika_root: Path | str | None = None,
    style_skills: Sequence[str] = (),
) -> list[WorkerTask]:
    """Generate 1..16 disjoint subsystem WorkerTasks (default 8) with push-compiled live context and `--effort medium`."""
    n_workers = validate_worker_count(workers)
    if n_workers == 1:
        return [
            build_solo_paprika_task(
                repo_root,
                wave=wave,
                critique_items=critique_items,
                requirements=requirements,
                scratchpad_text=scratchpad_text,
                claude_model=claude_model,
                max_turns=max(max_turns, 45),
                command_override=command_override,
                paprika_root=paprika_root,
                style_skills=style_skills,
                timeout_s=max(heavy_timeout_s, 900.0),
            )
        ]

    excluded = set(exclude_lanes)
    included = set(include_lanes) if include_lanes is not None else None
    active_lanes = [
        l
        for l in PAPRIKA_LANES[:n_workers]
        if l.lane_id not in excluded and (included is None or l.lane_id in included)
    ]
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="medium",
        strict_mcp=not builder_paprika_mcp,
        mcp_config=".mcp.json" if builder_paprika_mcp else None,
        setting_sources="project,local",
        no_session_persistence=True,
    )
    shared_packet = _compile_live_context_packet(
        repo_root,
        [
            ("BRIEF.md", 2200),
            ("LOOK.md", 1400),
            ("CHARACTERS.md", 1400),
            ("DESIGN.md", 1400),
            ("assets.json", 800),
            ("paprika3d/sourcing.json", 600),
            ("src/state.js", 5200),
        ],
        ref=source_ref,
    )

    reqs_by_lane = _requirements_by_lane(requirements, [l.lane_id for l in active_lanes])
    tasks: list[WorkerTask] = []
    for lane in active_lanes:
        lane_reqs = reqs_by_lane.get(lane.lane_id) or []
        regressed_lane_reqs = [r for r in lane_reqs if r.get("status") == "regressed"]
        if wave > 1 and critique_items is not None:
            lane_notes = list(critique_items.get(lane.lane_id) or critique_items.get("*") or [])
            if not lane_notes and not regressed_lane_reqs:
                continue
            focus_lines = [f"- {item}" for item in lane_notes[:8]]
            focus_lines.extend(
                f"- [REGRESSED {r['id']}] {r['description']}" for r in regressed_lane_reqs[:4]
            )
            focus_block = "Critic / regression targets for this wave:\n" + "\n".join(focus_lines)
        elif wave > 1 and lane_reqs:
            focus_block = "Active public requirements for this wave:\n" + "\n".join(
                f"- [{str(r.get('status', 'pending')).upper()} {r['id']}] {r['description']}" for r in lane_reqs[:6]
            )
        else:
            focus_block = f"Wave 1 primary objective: {lane.responsibility}"

        owned_str = ", ".join(lane.owned_paths)
        stage_line = f"{stage_note}\n" if stage_note else ""
        skill_packet = _compile_style_skill_packet(paprika_root, style_skills, lane_id=lane.lane_id)
        req_handoff = _format_requirements_handoff(requirements, scratchpad_text, lane_id=lane.lane_id)
        task_prompt = (
            f"You are Paprika Swarm worker `{lane.lane_id}` ({lane.title}) on Wave {wave}.\n"
            f"WRITE ON TURN 1 (< 20s) — BRIEF.md, LOOK.md, CHARACTERS.md, DESIGN.md, assets.json, and live `src/state.js` are ALREADY PRE-COMPILED below! "
            f"Honor every `CHARACTERS.md` `Source:` line (load assets from `assets.json` via `ctx.loadGLB` / `ctx.resolveAsset` instead of building raw placeholder primitives) and every `LOOK.md` `## Checks` rule! "
            f"Do NOT waste turns calling Read on those files (and NEVER read fx.d.ts or geo.js — they are hook-blocked).\n"
            f"{stage_line}"
            f"EXPORT & IMPORT CONTRACT (EXACT — follow literally):\n"
            f"- Export default object: `export default {{ id: '{lane.lane_id}', init(ctx) {{ ... }}, step(ctx, dt) {{ ... }}, onInput(ctx, input) {{ ... }}, observe(ctx) {{ return {{}}; }} }};`\n"
            f"- Relative paths from `src/modules/{lane.lane_id}.js`: use NAMED or namespace imports from `'../state.js'` (e.g. `import {{ PALETTE, LAYER_Y, SCENE_BOM, PINOUT, claimSlot }} from '../state.js'` or `import * as StateMod from '../state.js'`) and fx helpers from `'../../fx.js'` (TWO levels up!).\n"
            f"OWNERSHIP RULE: Edit ONLY your owned files ({owned_str}) so parallel teammates never collide. "
            f"Do NOT modify index.html, src/main.js, src/registry.js, src/state.js, or other lanes' files under src/modules/.\n"
            f"BUILT-IN PAPRIKA3D CRAFT HELPERS (import from `../../fx.js` and `ctx`):\n"
            f"- `import {{ tex, post, foliage, crown, water, sfx, burst, trail, shake, uv }} from '../../fx.js'` (do NOT call `stage()` — `src/main.js` owns the renderer/scene):\n"
            f"  * Textures (CRITICAL: whenever using a colored `map: tex.noise/tex.wood/tex.bricks`, ALWAYS set material `color: 0xffffff` so Three.js NEVER multiplies and darkens the texture into muddy/bloody red! Keep floor `roughness >= 0.8` to avoid glare): `tex.noise({{ colors: ['#d8ccb4', '#bfa98a'], scale: 10, octaves: 4, seed: 1 }})`, `tex.wood({{ color: '#8b5e3c', rings: 10 }})`, `tex.bricks({{ brick: '#c86d51', mortar: '#d9ccb8' }})`, `tex.glow('#000000', {{ opacity: 0.45 }})`.\n"
            f"  * Nature: `foliage({{ kind: 'leaves'|'needles'|'grass', points: crown(120, {{ at: [x,y,z], radius: [1.4,0.9,1.4], shape: 'round'|'cone' }}), color: '#2d6a4f', tip: '#74c69d' }})` (returns InstancedMesh Object3D).\n"
            f"  * Lighting & Post (only `lighting-look` / `camera-feel`): configure `ctx.scene` lights/background/fog directly, and register `post(...)` OR `EffectComposer` + `RenderPass` + `ShaderPass` + `OutputPass` from `three/addons/postprocessing/OutputPass.js` via `ctx.setRenderPass(() => composer.render())` (pure-arithmetic Bayer4, NEVER dynamic GLSL `m[idx]`). For tilt-shift diorama shaders: keep the central band `vUv.y` in `[0.30, 0.70]` **100% RAZOR SHARP** (`blur = 0.0` on court, net, and BOTH players!) and apply gentle bokeh (`maxBlur <= 0.0045`) ONLY at far top `< 0.25` and near bottom `> 0.78`! For 3rd-person chase-cam games, `src/main.js` AUTOMATICALLY runs Bayer 4x4 camera occlusion dither on all `worldIndex.occluders`!\n"
            f"  * Audio & VFX: `sfx.play({{ frequency: 420, release: 0.08, noise: 0.2, volume: 0.5 }})`, `burst({{ preset }})` (Points Object3D), `trail(obj, opts)`, `shake(obj, opts)`.\n"
            f"- Host Shared-Memory Bus (`ctx`): **`ctx.loadGLB('<stem>')`** loads pre-downloaded `.glb` assets from `assets.json` with `GLTFLoader` + `MeshoptDecoder` already wired (returns a Promise<gltf> with zero 404s; if importing manually, the exact path is `three/addons/libs/meshopt_decoder.module.js`, NEVER `MeshoptDecoder.js`); `ctx.resolveAsset('<stem>')` returns the resolved path; `ctx.world.groundAt(x, z, y)` & `ctx.world.resolveMove(pos, 0.4, 1.4)` give live `Box3` platform & wall collisions; `ctx.applyDitherOcclusion(mat)` injects a WebGL2-safe 4x4 Bayer dither shader (`u.value = 0.28` when occluded); `ctx.setRenderPass((ctx, dt) => ...)` registers WebGL post-processing cleanly.\n"
            f"- BOOT STATE CONTRACT: NEVER overwrite `state.phase` away from `'playing'` at boot (keep `state.phase = 'playing'` while active; store serve/rally/cutscene sub-states in `state.subphase` or `state.meta.matchPhase`)!\n"
            f"- VISUAL CRAFT & ARCADE FEEL BAR: Build chunky, expressive, high-chroma characters (`>= 1.6` units tall, distinct contrast against matte ground so `player` fills `>= 2%` of the frame; for stylized/Wii-Sports Mii characters, place eyes/eyebrows/cheeks clearly OUTSIDE the front surface of the head sphere so they are never buried, use floating detached hands + readable held racket/tool). In `player-controls`, deliver crisp `<= 4`-frame arcade input response (set target velocity immediately on held keys; ease only visual tilt/squash-stretch) and NEVER call `scene.add()` on hand-held props already parented to a character limb! In `hud-menus`, keep HUD genre-authentic (NO RPG HP bars or minimaps unless BRIEF.md asks for them; never clip/truncate controls text).\n"
            f"Check `SCENE_BOM` in `src/state.js`: build EVERY asset assigned to `{lane.lane_id}` (using `claimSlot` if provided) and NEVER build assets owned by another lane.\n"
            f"Do NOT create full-screen CSS `backdrop-filter` or `radial-gradient` overlay divs over the WebGL canvas; tag any `CanvasTexture` with `SRGBColorSpace`.\n"
            f"{'Keep your module focused (~200-320 lines) and use THREE.InstancedMesh or shared geometries for repeated props so draw calls stay low and you finish fast.' + chr(10) if lane.lane_id in _HEAVY_GEOMETRY_LANES else ''}"
            f"Do NOT trigger toast popups or arrival notifications at frame 0 before any player input.\n"
            f"Give every Three.js mesh/group a descriptive `.name` (if you replace fallback `ground` or `player`, remove the fallback mesh cleanly).\n"
            f"Keep all placed geometry inside `WORLD_BOUNDS`, keep `SIGHTLINE_CORRIDOR` around `playerStart` clear of buildings/trees, tag collidable platforms/walls `userData.solid = true` (hollow arches `userData.nonSolid = true`), and strictly use `LAYER_Y` offsets (>= 0.03 apart) to avoid z-fighting.\n"
            f"Use `Math.random()` only (never Date.now/performance.now for gameplay) and keep frame 1 instant with no blocking modals.\n"
            f"{focus_block}\n"
            f"{req_handoff}"
            f"{skill_packet}"
            f"{shared_packet}"
            f"Verify JS syntax with `node --check {lane.owned_paths[0]}` before committing.\n"
            f"Stage ONLY your owned files and commit cleanly using:\n"
            f"`git add {' '.join(lane.owned_paths)} && git -c user.name='Paprika-{lane.lane_id}' -c user.email='{lane.lane_id}@paprika.local' commit -m 'feat({lane.lane_id}): wave {wave} implementation'`"
        )
        lane_timeout = heavy_timeout_s if lane.lane_id in _HEAVY_GEOMETRY_LANES else light_timeout_s
        tasks.append(
            WorkerTask(
                agent_id=f"w{wave}-{lane.lane_id}",
                command=cmd,
                task=task_prompt,
                branch=f"swarm/w{wave}-{lane.lane_id}",
                paths=lane.owned_paths,
                timeout_s=lane_timeout,
            )
        )
    return tasks


def select_micro_surgeon_lanes(
    critique: Mapping[str, Any] | None,
    active_lanes: Sequence[str],
    *,
    max_lanes: int = 3,
    requirements: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """Select at most `max_lanes` (default 3) highest-impact disjoint lanes from critique and public requirements."""
    c = critique or {}
    lane_tasks = c.get("lane_tasks") if isinstance(c.get("lane_tasks"), Mapping) else {}
    glitches_text = " ".join(str(g) for g in (c.get("glitches") or ())).lower()
    active_set = set(active_lanes)
    reqs_by_lane = _requirements_by_lane(requirements, active_lanes)
    if not lane_tasks and not reqs_by_lane:
        return []

    scored: list[tuple[int, int, str]] = []
    for idx, lid in enumerate(_WAVE2_PRIORITY_ORDER):
        if lid not in active_set:
            continue
        items = lane_tasks.get(lid) or []
        lane_reqs = reqs_by_lane.get(lid) or []
        if not items and not lane_reqs:
            continue
        # Score by regressed requirements (+60) > explicit critic fixes (+35) > unverified pending requirements (+10)
        weight = len(items) * 35
        for req in lane_reqs:
            weight += 60 if req.get("status") == "regressed" else 10
        if lid == "lighting-look" and any(k in glitches_text for k in ("camera", "z-fight", "contrast", "invisible", "overlay", "dark", "shadow")):
            weight += 50
        elif lid == "world-terrain" and any(k in glitches_text for k in ("occlud", "behind", "track", "off-screen", "ground", "bridge", "tunnel")):
            weight += 40
        elif lid == "player-controls" and any(k in glitches_text for k in ("player", "throttle", "control", "sluggish", "invisible", "cube")):
            weight += 40
        elif lid == "hud-menus" and any(k in glitches_text for k in ("toast", "hud", "overlap", "-0")):
            weight += 20
        scored.append((-weight, idx, lid))

    # Include any extra 9..16 active lanes that have critic tasks or open requirements
    for lid in active_lanes:
        if lid in _WAVE2_PRIORITY_ORDER:
            continue
        items = lane_tasks.get(lid) or []
        lane_reqs = reqs_by_lane.get(lid) or []
        if items or lane_reqs:
            weight = len(items) * 35 + sum(60 if r.get("status") == "regressed" else 10 for r in lane_reqs)
            scored.append((-weight, 99, lid))

    scored.sort()
    return [lid for _, _, lid in scored[: max(1, int(max_lanes))]]


def _format_decision_guard_block(critique: Mapping[str, Any] | None, *, lane_id: str | None = None) -> str:
    """Format passing (`LOCKED INVARIANTS`) and failing (`MUST FIX`) `gemini-decision-1` checks for Wave 2+ workers."""
    if not critique:
        return ""
    dg = critique.get("decision_grade")
    if not isinstance(dg, Mapping):
        return ""
    checklist = dg.get("checklist")
    if not isinstance(checklist, Mapping) or not checklist:
        return ""
    passed: list[str] = []
    failed: list[str] = []
    for name, item in checklist.items():
        if name == "improved_over_prev" or not isinstance(item, Mapping):
            continue
        item_lane = str(item.get("lane") or "")
        prob = item.get("prob")
        prob_str = f" ({float(prob):.2f})" if isinstance(prob, (int, float)) else ""
        if item.get("passed"):
            passed.append(f"`{name}`{prob_str}")
        else:
            if lane_id is None or item_lane == lane_id or not item_lane:
                tag = f" [{item_lane}]" if item_lane and lane_id is None else ""
                failed.append(f"`{name}`{tag}{prob_str}")
    lines: list[str] = []
    if passed:
        lines.append(f"LOCKED PASSING INVARIANTS (DO NOT BREAK THESE!): {', '.join(passed[:10])}")
    if failed:
        lines.append(f"FAILING CHECKS TO TURN GREEN THIS WAVE: {', '.join(failed[:8])}")
    if not lines:
        return ""
    return "\n".join(lines) + "\n\n"


def build_wave2_micro_tasks(
    repo_root: Path | str,
    *,
    wave: int = 2,
    selected_lanes: Sequence[str],
    critique: Mapping[str, Any] | None,
    requirements: Sequence[Mapping[str, Any]] | None = None,
    scratchpad_text: str = "",
    claude_model: str | None = None,
    max_turns: int = 10,
    command_override: str | None = None,
    heavy_timeout_s: float = 900.0,
    light_timeout_s: float = 420.0,
    source_ref: str | None = None,
    use_paprika_mcp: bool = False,
) -> list[WorkerTask]:
    """Dedicated fast surgical-edit prompts for Wave 2+ micro-surgeons (push-compiled numbered target + `--effort medium`)."""
    lane_by_id = {l.lane_id: l for l in PAPRIKA_LANES}
    c = critique or {}
    lane_tasks = c.get("lane_tasks") if isinstance(c.get("lane_tasks"), Mapping) else {}
    top_glitches = "\n".join(f"- {g}" for g in (c.get("glitches") or ())[:6])
    reqs_by_lane = _requirements_by_lane(requirements, selected_lanes)
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=min(max_turns, 10),
        effort="medium",
        strict_mcp=True,
        mcp_config=".mcp.json" if use_paprika_mcp else None,
        setting_sources="project,local",
        no_session_persistence=True,
    )

    tasks: list[WorkerTask] = []
    for lid in selected_lanes:
        lane = lane_by_id.get(lid)
        if lane is None:
            continue
        lane_notes = list(lane_tasks.get(lid) or lane_tasks.get("*") or [])
        lane_reqs = reqs_by_lane.get(lid) or []
        req_bullets = [
            f"[{str(r.get('status', 'pending')).upper()} {r['id']}] {r['description']}"
            for r in lane_reqs[:5]
        ]
        combined_notes = [*req_bullets, *lane_notes[:5]]
        bullet_block = "\n".join(f"- {item}" for item in combined_notes[:6]) or "- Fix the top visual/gameplay blocker in your owned file."
        owned_str = ", ".join(lane.owned_paths)
        primary_file = lane.owned_paths[0]
        lane_packet = _compile_live_context_packet(
            repo_root,
            [("src/state.js", 3600), (primary_file, 9000)],
            ref=source_ref,
            numbered=True,
        )
        guard_block = _format_decision_guard_block(c, lane_id=lid)
        req_handoff = _format_requirements_handoff(requirements, scratchpad_text, lane_id=lid)
        prompt = (
            f"You are Paprika Swarm Wave-{wave} **Surgical Micro-Surgeon** for lane `{lid}`.\n"
            f"Prior Critic score: {c.get('score')}/10.\n"
            f"{guard_block}{req_handoff}"
            f"SPEED & SURGICAL PATCH RULES (finish in <= 5 tool calls, < 90s):\n"
            f"1. `src/state.js` and `{primary_file}` are ALREADY PRE-COMPILED WITH LINE NUMBERS below — emit targeted `Edit` patches immediately without extra Reads (if you ever re-read, Read ONLY `src/state.js` and `{primary_file}`)!\n"
            f"2. Use targeted `Edit` patches on `{primary_file}` — NEVER rewrite the entire file from scratch, and NEVER break any LOCKED PASSING INVARIANT above (never set hero glow/aura `visible = false` or remove `ctx.applyDitherOcclusion` from world meshes)!\n"
            f"3. OWNERSHIP RULE: Edit ONLY `{owned_str}`.\n"
            f"4. Remember `src/main.js` ALREADY runs `state.cameraRig` follow and `ctx.setRenderPass(fn)`! "
            f"If you are `lighting-look`, tune `state.cameraRig` and register a WebGL post-pass via `ctx.setRenderPass` (using `../../fx.js` `post(...)` or `EffectComposer` + `OutputPass`, never full-screen CSS backdrop-filter divs).\n"
            f"Top global blockers from Chrome inspection:\n{top_glitches}\n"
            f"Your exact surgical fixes for `{primary_file}`:\n{bullet_block}\n"
            f"{lane_packet}"
            f"Run `node --check {primary_file}` and commit IMMEDIATELY:\n"
            f"`git add {' '.join(lane.owned_paths)} && git -c user.name='Paprika-{lid}' -c user.email='{lid}@paprika.local' commit -m 'fix({lid}): wave {wave} surgical polish'`"
        )
        lane_timeout = heavy_timeout_s if lid in _HEAVY_GEOMETRY_LANES else light_timeout_s
        tasks.append(
            WorkerTask(
                agent_id=f"w{wave}-{lid}",
                command=cmd,
                task=prompt,
                branch=f"swarm/w{wave}-{lid}",
                paths=lane.owned_paths,
                timeout_s=lane_timeout,
            )
        )
    return tasks


def parse_critic_output(raw_text: str, active_lanes: Sequence[str]) -> dict[str, Any]:
    """Parse structured JSON critique (or fallback bullet list) into `{score, summary, lane_tasks}`."""
    text = (raw_text or "").strip()
    # Unwrap claude --output-format json wrapper if present
    try:
        outer = json.loads(text)
        if isinstance(outer, dict) and isinstance(outer.get("result"), str):
            text = outer["result"].strip()
    except Exception:
        pass

    def _opt_float(val: Any) -> float | None:
        try:
            return float(val) if val is not None else None
        except (TypeError, ValueError):
            return None

    # Strip markdown ```json ... ``` fences and scan with raw_decode so trailing text or extra braces never break parsing
    cleaned = re.sub(r"```(?:json)?\s*", "", text).replace("```", "").strip()
    decoder = json.JSONDecoder()
    objs: list[dict[str, Any]] = []
    for src in (cleaned, text):
        pos = 0
        while pos < len(src):
            idx = src.find("{", pos)
            if idx < 0:
                break
            try:
                val, end_idx = decoder.raw_decode(src, idx)
                if isinstance(val, dict) and ("score" in val or "lane_tasks" in val or "glitches" in val):
                    objs.append(val)
                    break
                pos = max(idx + 1, end_idx)
            except Exception:
                pos = idx + 1
        if objs:
            break
    if objs:
        obj = objs[0]
        score = float(obj.get("score") or 0.0)
        raw_lt = obj.get("lane_tasks") if isinstance(obj.get("lane_tasks"), dict) else {}
        lane_tasks: dict[str, list[str]] = {}
        for k, v in raw_lt.items():
            if isinstance(v, list):
                lane_tasks[str(k)] = [str(x) for x in v if str(x).strip()]
            elif isinstance(v, str) and v.strip():
                lane_tasks[str(k)] = [v.strip()]
        return {
            "score": score,
            "controls_feel_score": _opt_float(obj.get("controls_feel_score")),
            "visual_score": _opt_float(obj.get("visual_score")),
            "summary": str(obj.get("summary") or ""),
            "glitches": [str(g) for g in (obj.get("glitches") or [])],
            "lane_tasks": lane_tasks,
        }

    # Regex fallback for slightly malformed or truncated JSON from critic (never lose score / glitches / lane_tasks!)
    score_m = re.search(r'"score"\s*:\s*([0-9]+(?:\.[0-9]+)?)', cleaned)
    if score_m:
        rec_score = float(score_m.group(1))
        ctrl_m = re.search(r'"controls_feel_score"\s*:\s*([0-9]+(?:\.[0-9]+)?)', cleaned)
        vis_m = re.search(r'"visual_score"\s*:\s*([0-9]+(?:\.[0-9]+)?)', cleaned)
        sum_m = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)"', cleaned)
        rec_summary = sum_m.group(1).replace('\\"', '"') if sum_m else cleaned[:300]
        rec_glitches: list[str] = []
        gl_m = re.search(r'"glitches"\s*:\s*\[(.*?)(?:\]|$)', cleaned, re.DOTALL)
        if gl_m:
            rec_glitches = [m.group(1).replace('\\"', '"') for m in re.finditer(r'"((?:[^"\\]|\\.)+)"', gl_m.group(1))][:10]
        rec_lt: dict[str, list[str]] = {}
        for lid in active_lanes:
            lm = re.search(rf'"{re.escape(lid)}"\s*:\s*\[(.*?)(?:\]|$)', cleaned, re.DOTALL)
            if lm:
                items = [m.group(1).replace('\\"', '"') for m in re.finditer(r'"((?:[^"\\]|\\.)+)"', lm.group(1))]
                if items:
                    rec_lt[lid] = items[:6]
        if not rec_lt and rec_glitches:
            fallback_lane = "lighting-look" if "lighting-look" in active_lanes else (active_lanes[0] if active_lanes else "*")
            rec_lt[fallback_lane] = rec_glitches[:5]
        return {
            "score": rec_score,
            "controls_feel_score": float(ctrl_m.group(1)) if ctrl_m else None,
            "visual_score": float(vis_m.group(1)) if vis_m else None,
            "summary": rec_summary,
            "glitches": rec_glitches,
            "lane_tasks": rec_lt,
        }

    # Fallback: broadcast top bullet lines to lighting-look & player-controls/hud-menus
    bullets = [ln.lstrip("-*0123456789. ").strip() for ln in text.splitlines() if ln.strip().startswith(("-", "*", "1.", "2.", "3."))]
    fallback_lane = "lighting-look" if "lighting-look" in active_lanes else (active_lanes[0] if active_lanes else "*")
    return {
        "score": 0.0,
        "controls_feel_score": None,
        "visual_score": None,
        "summary": text[:300],
        "glitches": bullets[:8],
        "lane_tasks": {fallback_lane: bullets[:5]} if bullets else {},
    }


def _latest_look_screenshot(worktree: Path) -> Path | None:
    """Return the newest non-ID, non-zoom `look-*.png` screenshot under `worktree/paprika3d/runs/`."""
    runs_dir = worktree / "paprika3d" / "runs"
    if not runs_dir.is_dir():
        return None
    candidates: list[Path] = []
    for p in runs_dir.rglob("look-*.png"):
        if p.is_file() and not p.name.endswith("-ids.png") and not p.name.endswith("-zoom.png"):
            candidates.append(p)
    if not candidates:
        return None
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name))
    return candidates[-1]


def run_visual_critic(
    repo_root: Path | str,
    *,
    integration_worktree: Path | str,
    wave: int = 1,
    active_lanes: Sequence[str] = (),
    claude_model: str | None = None,
    max_turns: int = 20,
    quick: bool = False,
    previous_review: Mapping[str, Any] | None = None,
    review_builders: int = 1,
    review_base: str = "",
    review_usd: float = 0.0,
    agent_limit_usd: float = 0.0,
    critic_fn: Callable[[Path, str], tuple[int, str]] | None = None,
    critic_command_override: str | None = None,
    paprika_root: Path | str | None = None,
    timeout_s: float = 600.0,
    feel_evidence: Mapping[str, Any] | None = None,
    contact_sheet_path: Path | str | None = None,
    prev_screenshot: Path | None = None,
    person_block: str = "",
    harness: str = "claude",
    enable_decision_critic: bool | None = None,
    decision_transport: Callable[[str, dict[str, str], bytes, float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one serialized read-only Visual & Gameplay-Feel Coach pass on green `swarm/integration`."""
    root = Path(repo_root).resolve()
    wt = Path(integration_worktree).resolve()
    lanes = list(active_lanes) or [l.lane_id for l in PAPRIKA_LANES[:DEFAULT_PAPRIKA_WORKERS]]

    evidence_block = ""
    if feel_evidence or contact_sheet_path:
        lines = ["\nPre-captured Motion & Feel Evidence (raw facts):"]
        if contact_sheet_path:
            lines.append(f"- 4x4 labeled key-overlay contact sheet: {contact_sheet_path}")
        if feel_evidence:
            lines.append(f"- Raw feel telemetry: {json.dumps(dict(feel_evidence), sort_keys=True)[:900]}")
        evidence_block = "\n".join(lines) + "\n"

    critic_rubric = ""
    if paprika_root:
        critic_md = Path(paprika_root).resolve() / "skills" / "paprika-make" / "critic.md"
        if critic_md.is_file():
            critic_rubric = "\nSTANDARD PAPRIKA-MAKE CRITIC RUBRIC (`skills/paprika-make/critic.md`):\n" + critic_md.read_text(encoding="utf-8", errors="replace").strip()[:2200] + "\n"
    if not critic_rubric:
        critic_rubric = (
            "\nSTANDARD PAPRIKA-MAKE CRITIC RUBRIC:\n"
            "1. Flag any object on screen built from plain boxes/spheres/cylinders that CHARACTERS.md / sourcing.json does NOT list as searched or procedural by choice, naming an `asset_search` query to try.\n"
            "2. Check glitches worst-first: z-fighting, missing shadows, clipping, wrong orientation, cut-off edges, unreadable text.\n"
            "3. Check every `LOOK.md` `## Checks` bullet and compare against any `refs/sheets/*.png` look board.\n"
        )

    boards = [str(p.relative_to(wt)) for p in sorted((wt / "refs" / "sheets").glob("*.png"))] if (wt / "refs" / "sheets").is_dir() else []
    boards_line = (
        f"Reference look boards present in worktree: {', '.join(boards)} — call `reference` with `compare: true` against `{boards[0]}` to check visual alignment!\n"
        if boards
        else ""
    )
    sheet_packet = _compile_live_context_packet(
        wt,
        [
            ("BRIEF.md", 2000),
            ("LOOK.md", 1400),
            ("CHARACTERS.md", 1200),
            ("DESIGN.md", 1200),
            ("paprika3d/sourcing.json", 600),
        ],
    )
    critic_prompt = review.full_prompt(
        wt, wave, lanes, boards_line + evidence_block + person_block + sheet_packet, previous_review,
    ) if not quick else (
        f"You are the read-only Visual & Gameplay-Feel Coach for Wave {wave} of a Paprika Swarm three.js game.\n"
        f"Stay fast and focused (<= 11 tool calls, < 110s): `BRIEF.md`, `LOOK.md`, `CHARACTERS.md`, `DESIGN.md`, and `sourcing.json` are pre-compiled below. "
        f"Call paprika3d `open`, **`observe`**, `look` (plus `look` with `zoom` on hero/faces or `sheet` over a gameplay beat if needed), **`feel`** on at least one primary gameplay action from `DESIGN.md` (swing/serve/jump-combo), 1–2 `interact` passes, and `perf` "
        f"(with cwd={wt} and url='index.html'). Do NOT modify any code files and do NOT read module source files (`_scene.meshRoster` already maps every mesh to its owning lane!).\n"
        f"{boards_line}"
        f"CRITICAL: Read `observe()._scene` directly for `hasCustomRenderPass`, `lightCount`, `playerScreenPct`, `playerEdgeClipped`, `coplanarPairs`, `ditherOccludedCount`, and `errorCount` — NEVER guess `hasCustomRenderPass=false` without checking `observe()`! Visually verify the actual `look` screenshot pixels for style fidelity.\n"
        f"{evidence_block}"
        f"{critic_rubric}"
        f"{person_block}"
        f"{sheet_packet}"
        f"Quick check only. Give feedback without scoring the game. "
        f"List visual and gameplay-feel glitches worst-first, and assign concrete next-wave fix items mapped ONLY to these lane IDs: {', '.join(lanes)}.\n"
        f"Respond ONLY with valid JSON of shape:\n"
        f'{{"summary": "one sentence", '
        f'"glitches": ["..."], "lane_tasks": {{"lighting-look": ["..."], "player-controls": ["..."]}}}}'
    )

    if critic_fn is not None:
        rc, raw_out = critic_fn(wt, critic_prompt)
    else:
        cmd = critic_command_override or build_claude_worker_command(
            model=claude_model,
            max_turns=max_turns,
            effort="medium",
            strict_mcp=True,
            mcp_config=".mcp.json",
            setting_sources="project,local",
            no_session_persistence=True,
        )
        policy = SandboxPolicy()
        allowlist = (*policy.env_allowlist, *PAPRIKA_ADAPTER_ENV) if critic_command_override is not None else (
            "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "SWARM_TASK",
        )
        env = filter_sandbox_env(None, replace(policy, env_allowlist=allowlist),
                                 agent_id=f"critic-{wave}" if critic_command_override is not None else "",
                                 extra_env={"SWARM_TASK": critic_prompt})
        if not quick and critic_command_override and "--adapter-exec" in critic_command_override:
            env["PAPRIKA_REVIEW_DEADLINE_MS"] = str(int((time.time() + timeout_s) * 1000))
            env["PAPRIKA_REVIEW_BUILDERS"] = str(review_builders)
            env["PAPRIKA_REVIEW_BASE"] = review_base
            env["PAPRIKA_REVIEW_USD"] = str(review_usd)
            env["PAPRIKA_REVIEW_AGENT_USD"] = str(agent_limit_usd or 0)
        rc, raw_out = 1, ""
        for _attempt in (1, 2):
            if _CANCEL_EVENT.is_set():
                rc, raw_out = 143, '{"score": 0.0, "summary": "Visual critic cancelled", "glitches": ["critic_cancelled"], "lane_tasks": {}}'
                break
            claude_source_dir = os.environ.get("CLAUDE_CONFIG_DIR")
            with maybe_isolated_claude_config_dir(
                harness, prefix=f"paprika-critic-w{wave}-", source_dir=claude_source_dir, env=env,
            ) as claude_cfg_dir:
                attempt_env = dict(env)
                if claude_cfg_dir is not None:
                    attempt_env["CLAUDE_CONFIG_DIR"] = str(claude_cfg_dir)
                elif str(harness or "claude").strip().lower() == "claude" and claude_source_dir:
                    attempt_env["CLAUDE_CONFIG_DIR"] = str(claude_source_dir)
                elif str(harness or "claude").strip().lower() != "claude":
                    attempt_env.pop("CLAUDE_CONFIG_DIR", None)
                rc, stdout_txt, stderr_txt, timed_out = _run_managed_subprocess(
                    cmd, cwd=wt, env=attempt_env, timeout_s=timeout_s, label=f"critic-{wave}",
                )
            if timed_out:
                raw_out = stdout_txt or f'{{"score": 0.0, "summary": "Visual critic timed out after {int(timeout_s)}s", "glitches": ["critic_timeout"], "lane_tasks": {{}}}}'
                break
            raw_out = stdout_txt or stderr_txt or ""
            if rc == 0 or _attempt == 2 or critic_command_override is not None or _CANCEL_EVENT.is_set():
                break
            if "still loading your organization's settings" in raw_out or parse_claude_json_usage(raw_out) is None:
                _CANCEL_EVENT.wait(5.0)
                continue
            break

    graded = not quick and review.valid_score(raw_out, rc)
    try:
        parsed = parse_critic_output(raw_out, lanes)
    except (ValueError, TypeError):
        parsed = parse_critic_output("", lanes)
    usage = parse_claude_json_usage(raw_out)
    head_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    latest_shot = _latest_look_screenshot(wt)

    # Auto-opt-in `gemini-decision-1` multimodal checklist grader when GEMINI_API_KEY is available (graceful fallback on error/absence)
    use_decision = enable_decision_critic
    if use_decision is None:
        disabled = os.environ.get("PAPRIKA_DISABLE_DECISION_CRITIC", "").strip().lower() in ("1", "true", "yes")
        enabled = os.environ.get("PAPRIKA_ENABLE_DECISION_CRITIC", "").strip().lower() in ("1", "true", "yes")
        use_decision = (not disabled) and (
            decision_transport is not None
            or (enabled and bool(resolve_gemini_api_key()))
            or (critic_fn is None and critic_command_override is None and bool(resolve_gemini_api_key()))
        )

    use_decision = use_decision and graded
    opus_score = float(parsed.get("score") or 0.0) if graded else None
    decision_grade: dict[str, Any] | None = None
    decision_error: str | None = None
    if use_decision and latest_shot is not None:
        try:
            brief_txt = (wt / "BRIEF.md").read_text(encoding="utf-8", errors="replace") if (wt / "BRIEF.md").is_file() else ""
            look_txt = (wt / "LOOK.md").read_text(encoding="utf-8", errors="replace") if (wt / "LOOK.md").is_file() else ""
            chars_txt = (wt / "CHARACTERS.md").read_text(encoding="utf-8", errors="replace") if (wt / "CHARACTERS.md").is_file() else ""
            look_board = wt / "refs" / "sheets" / "LOOK.png"
            telemetry_lines = []
            if parsed.get("summary"):
                telemetry_lines.append(f"Visual/Runtime Critic Summary: {parsed['summary']}")
            for g in (parsed.get("glitches") or ())[:8]:
                telemetry_lines.append(f"- {g}")
            decision_grade = grade_screenshots_with_decision_model(
                screenshots=[latest_shot],
                brief_md=brief_txt,
                look_md=look_txt,
                characters_md=chars_txt,
                telemetry_text="\n".join(telemetry_lines),
                look_board=look_board if look_board.is_file() else None,
                prev_screenshot=prev_screenshot,
                transport=decision_transport,
            )
            dec_score = float(decision_grade.get("calibrated_score") or 0.0)
            if rc == 0 or usage is not None:
                parsed["score"] = round(0.5 * opus_score + 0.5 * dec_score, 2)
            else:
                parsed["score"] = dec_score
            lane_tasks = dict(parsed.get("lane_tasks") or {})
            for lane_id, items in (decision_grade.get("lane_failures") or {}).items():
                if lane_id not in lanes:
                    continue
                existing = list(lane_tasks.get(lane_id) or ())
                for item in items[:3]:
                    if item not in existing and len(existing) < 8:
                        existing.append(item)
                if existing:
                    lane_tasks[lane_id] = existing
            parsed["lane_tasks"] = lane_tasks
        except Exception as exc:
            decision_error = str(exc)[:300]

    out_dir = root / "paprika-swarm"
    out_dir.mkdir(parents=True, exist_ok=True)
    critique_record = {
        "wave": wave,
        "head_sha": head_sha,
        "returncode": rc,
        "usage": {"cost_usd": usage[0], "turns": usage[1]} if usage else None,
        "opus_score": opus_score,
        "screenshot_path": str(latest_shot) if latest_shot is not None else None,
        "decision_grade": decision_grade,
        **({"decision_error": decision_error} if decision_error else {}),
        **parsed,
    }
    critique_record["review_kind"] = "full" if graded else "quick" if quick else "incomplete"
    if not graded:
        critique_record["score"] = None
        critique_record["last_full_review"] = review.evidence(previous_review)
    critique_path = out_dir / f"wave-{wave}-critique.json"
    critique_path.write_text(json.dumps(critique_record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / f"wave-{wave}-critique-raw.txt").write_text(raw_out or "", encoding="utf-8")
    critique_record["critique_path"] = str(critique_path)
    return critique_record


def _merge_stage_summaries(stage_summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate multiple sequential Wave-1 stages (1A Spine -> 1B Parallel Builders -> 1C QA) into one wave summary."""
    all_workers: list[dict[str, Any]] = []
    for s in stage_summaries:
        all_workers.extend(s.get("worker_results") or ())
    last = stage_summaries[-1]
    net_worker_s = round(sum(float(r.get("wall_s") or 0.0) for r in all_workers), 3)
    return {
        "wall_s": round(sum(float(s.get("wall_s") or 0.0) for s in stage_summaries), 3),
        "net_worker_s": net_worker_s,
        "workers_total": sum(int(s.get("workers_total") or 0) for s in stage_summaries),
        "workers_ok": sum(int(s.get("workers_ok") or 0) for s in stage_summaries),
        "workers_failed": sum(int(s.get("workers_failed") or 0) for s in stage_summaries),
        "workers_paused": sum(int(s.get("workers_paused") or 0) for s in stage_summaries),
        "final_drain_count": sum(int(s.get("final_drain_count") or 0) for s in stage_summaries),
        "watch_cycles": sum(int(s.get("watch_cycles") or 0) for s in stage_summaries),
        "train_status": last.get("train_status") or {},
        "guardrails": last.get("guardrails") or {},
        "trace_path": last.get("trace_path") or "",
        "worker_results": all_workers,
        "stages": [
            {
                "workers_total": s.get("workers_total"),
                "workers_ok": s.get("workers_ok"),
                "wall_s": s.get("wall_s"),
                "merged": (s.get("train_status") or {}).get("merged"),
            }
            for s in stage_summaries
        ],
    }


def _is_transient_worker_limit(message: str) -> bool:
    message = message.lower()
    if re.search(r"(?:daily|weekly|monthly) limit|(?:credit|usage|spend|budget) limit|insufficient.quota", message):
        return False
    return bool(re.search(r"\b429\b|too many requests|rate.limit|overloaded_error", message))


def _retryable_worker_limit(result: Mapping[str, Any]) -> bool:
    if result.get("status") != "failed" or result.get("timed_out"):
        return False
    if "rate_limited" in result:
        return bool(result["rate_limited"])
    return _is_transient_worker_limit(f"{result.get('stdout_tail', '')} {result.get('stderr_tail', '')}")


_ACTIVE_SUBPROCS_LOCK = threading.Lock()
_ACTIVE_SUBPROCS: dict[int, tuple[subprocess.Popen[Any], str]] = {}
_CANCEL_EVENT = threading.Event()


def reset_cancellation() -> None:
    """Clear process-wide swarm cancellation state before a fresh run."""
    _CANCEL_EVENT.clear()


def is_cancelled() -> bool:
    return _CANCEL_EVENT.is_set()


def register_active_process(proc: subprocess.Popen[Any], label: str = "") -> None:
    with _ACTIVE_SUBPROCS_LOCK:
        _ACTIVE_SUBPROCS[proc.pid] = (proc, label)


def unregister_active_process(proc: subprocess.Popen[Any]) -> None:
    with _ACTIVE_SUBPROCS_LOCK:
        _ACTIVE_SUBPROCS.pop(proc.pid, None)


def _signal_process_group(proc: subprocess.Popen[Any], sig: int) -> bool:
    if proc.poll() is not None:
        return False
    try:
        os.killpg(proc.pid, sig)
        return True
    except OSError:
        try:
            proc.send_signal(sig)
            return True
        except OSError:
            return False


def terminate_active_processes(grace_s: float = 2.0, *, label: str | None = None, set_cancel: bool = True) -> int:
    """Signal every tracked worker/critic/gate process group (SIGTERM -> grace -> SIGKILL)."""
    if set_cancel:
        _CANCEL_EVENT.set()
    with _ACTIVE_SUBPROCS_LOCK:
        targets = [
            proc
            for proc, proc_label in _ACTIVE_SUBPROCS.values()
            if label is None or proc_label == label
        ]
    signaled: list[subprocess.Popen[Any]] = []
    for proc in targets:
        if _signal_process_group(proc, signal.SIGTERM):
            signaled.append(proc)
    if not signaled:
        return 0
    deadline = time.monotonic() + max(0.0, float(grace_s))
    for proc in signaled:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            pass
    for proc in signaled:
        if proc.poll() is None:
            _signal_process_group(proc, signal.SIGKILL)
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
    return len(signaled)


def compute_rate_limit_backoff_s(retry_idx: int, *, base_s: float = 0.5, max_s: float = 15.0) -> float:
    """Bounded equal-jitter exponential backoff for transient HTTP 429 retries."""
    cap = min(float(max_s), float(base_s) * (2 ** min(max(0, int(retry_idx)), 5)))
    return cap * (0.5 + 0.5 * random.random())


def _run_managed_subprocess(
    cmd: str | Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 300.0,
    label: str = "managed",
    cancel_event: threading.Event | None = None,
) -> tuple[int, str, str, bool]:
    """Run a subprocess in its own process group, tracked for cancellation and timeout reaping."""
    cancel = cancel_event or _CANCEL_EVENT
    if cancel.is_set():
        return 143, "", "Cancelled before launch", False
    proc = subprocess.Popen(
        cmd,
        shell=isinstance(cmd, str),
        cwd=str(cwd),
        env=dict(env) if env is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    register_active_process(proc, label=label)
    out_chunks: list[str] = []
    err_chunks: list[str] = []

    def _pump(stream: Any, sink: list[str]) -> None:
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                sink.append(chunk)
        except Exception:
            pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    start_ts = time.monotonic()
    timed_out = False
    cancelled = False
    try:
        while proc.poll() is None:
            if cancel.is_set():
                cancelled = True
                break
            if timeout_s > 0 and (time.monotonic() - start_ts) >= timeout_s:
                timed_out = True
                break
            cancel.wait(0.1)
        if cancelled or timed_out:
            LocalWorktreeSandbox._kill_process_tree(proc)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
    finally:
        unregister_active_process(proc)

    stdout_txt = "".join(out_chunks)
    stderr_txt = "".join(err_chunks)
    if cancelled:
        return 143, stdout_txt, stderr_txt, False
    if timed_out:
        return 124, stdout_txt, stderr_txt, True
    return int(proc.returncode or 0), stdout_txt, stderr_txt, False


def _exec_managed_local(
    backend: LocalWorktreeSandbox,
    handle: SandboxHandle,
    command: str,
    *,
    timeout: float = 120.0,
    idle_timeout: float | None = None,
    extra_env: Mapping[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    harness: str = "claude",
) -> ExecResult:
    """Run LocalWorktreeSandbox command while tracking its process group for SIGTERM/cancel reaping."""
    cancel = cancel_event or _CANCEL_EVENT
    if cancel.is_set():
        return ExecResult(returncode=130, stdout="", stderr="Worker cancelled before launch", timed_out=False)
    wt = Path(handle.workdir)
    if not wt.is_dir():
        return ExecResult(returncode=1, stdout="", stderr=f"Sandbox workdir missing: {wt}")
    env = filter_sandbox_env(os.environ, backend.policy, agent_id=handle.agent_id, extra_env=extra_env)
    eff_idle = float(backend.policy.idle_timeout_s) if idle_timeout is None else float(idle_timeout)
    db_path = env.get("SWARM_COORDINATOR_DB", "")

    claude_source_dir = (extra_env or {}).get("CLAUDE_CONFIG_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
    with maybe_isolated_claude_config_dir(
        harness,
        prefix=f"paprika-claude-{handle.agent_id}-",
        source_dir=claude_source_dir,
        env=env,
    ) as claude_cfg_dir:
        worker_env = dict(env)
        if claude_cfg_dir is not None:
            worker_env["CLAUDE_CONFIG_DIR"] = str(claude_cfg_dir)
        elif str(harness or "claude").strip().lower() == "claude" and claude_source_dir:
            worker_env["CLAUDE_CONFIG_DIR"] = str(claude_source_dir)
        elif str(harness or "claude").strip().lower() != "claude":
            worker_env.pop("CLAUDE_CONFIG_DIR", None)
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=str(wt),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=worker_env,
            start_new_session=True,
        )
        register_active_process(proc, label=handle.agent_id)
        out_chunks: list[str] = []
        err_chunks: list[str] = []
        now0 = time.monotonic()
        last_activity = [now0]
        act_lock = threading.Lock()

        def _pump(stream: Any, sink: list[str]) -> None:
            if stream is None:
                return
            try:
                while True:
                    chunk = stream.read(4096)
                    if not chunk:
                        break
                    sink.append(chunk)
                    with act_lock:
                        last_activity[0] = time.monotonic()
            except Exception:
                pass

        t_out = threading.Thread(target=_pump, args=(proc.stdout, out_chunks), daemon=True)
        t_err = threading.Thread(target=_pump, args=(proc.stderr, err_chunks), daemon=True)
        t_out.start()
        t_err.start()

        last_fs_mtime = backend._latest_activity_mtime(wt, db_path)
        poll_s = min(0.5, max(0.05, (eff_idle / 6.0) if eff_idle > 0 else 0.25))
        timed_out_reason: str | None = None
        cancelled = False
        try:
            while True:
                if proc.poll() is not None:
                    break
                if cancel.is_set():
                    cancelled = True
                    break
                now = time.monotonic()
                cur_fs_mtime = backend._latest_activity_mtime(wt, db_path)
                if cur_fs_mtime > last_fs_mtime:
                    last_fs_mtime = cur_fs_mtime
                    with act_lock:
                        last_activity[0] = now
                with act_lock:
                    idle_s = now - last_activity[0]
                if timeout > 0 and (now - now0) >= timeout:
                    timed_out_reason = f"Command timed out after {timeout}s (hard wall cap)"
                    break
                if eff_idle > 0 and idle_s >= eff_idle:
                    timed_out_reason = f"Command timed out after {eff_idle:.1f}s of inactivity (idle deadman)"
                    break
                cancel.wait(poll_s)

            if cancelled or timed_out_reason is not None:
                LocalWorktreeSandbox._kill_process_tree(proc)
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
        finally:
            unregister_active_process(proc)

    stdout_text = "".join(out_chunks)
    stderr_text = "".join(err_chunks)
    if cancelled:
        return ExecResult(
            returncode=143,
            stdout=stdout_text,
            stderr=f"{stderr_text}\nWorker cancelled by signal".strip() if stderr_text else "Worker cancelled by signal",
            timed_out=False,
        )
    if timed_out_reason is not None:
        return ExecResult(
            returncode=124,
            stdout=stdout_text,
            stderr=f"{stderr_text}\n{timed_out_reason}".strip() if stderr_text else timed_out_reason,
            timed_out=True,
        )
    return ExecResult(returncode=int(proc.returncode or 0), stdout=stdout_text, stderr=stderr_text)


class _PaprikaRateLimitBackend:
    def __init__(self, backend: SandboxBackend, *, cancel_event: threading.Event | None = None, harness: str = "claude") -> None:
        self.backend = backend
        self.cancel_event = cancel_event or _CANCEL_EVENT
        self.harness = harness
        self.limited: dict[str, tuple[int, str]] = {}
        self.on_dispatch = None
        self.dispatch_lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.backend, name)

    def destroy(self, handle: SandboxHandle) -> dict[str, Any]:
        terminate_active_processes(grace_s=1.0, label=handle.agent_id, set_cancel=False)
        return self.backend.destroy(handle)

    def exec(
        self, handle: SandboxHandle, command: str, *, timeout: float = 120.0,
        extra_env: Mapping[str, str] | None = None,
    ) -> ExecResult:
        if self.cancel_event.is_set():
            return ExecResult(returncode=143, stdout="", stderr="Worker cancelled before launch", timed_out=False)
        with self.dispatch_lock:
            if self.on_dispatch and (extra_env or {}).get("SWARM_TASK"):
                self.on_dispatch(handle.agent_id)
        base_head = _git(Path(handle.workdir), "rev-parse", "HEAD").stdout.strip() if self.backend_name == "local" else ""
        if isinstance(self.backend, LocalWorktreeSandbox):
            result = _exec_managed_local(
                self.backend, handle, command, timeout=timeout, extra_env=extra_env,
                cancel_event=self.cancel_event, harness=self.harness,
            )
        else:
            result = self.backend.exec(handle, command, timeout=timeout, extra_env=extra_env)
        output = f"{result.stdout} {result.stderr}"
        if (result.returncode != 0 and not result.timed_out and not self.cancel_event.is_set()
                and "still loading your organization's settings" not in output
                and _is_transient_worker_limit(output)):
            self.limited[handle.agent_id] = (result.returncode, base_head)
            # Bypass the generic runner's test-failure event, not its spend accounting or salvage.
            # If there is no new commit, the train skips the already-integrated checkpoint.
            return replace(result, returncode=0)
        return result

    def restore_outcomes(self, summary: dict[str, Any]) -> dict[str, Any]:
        if not self.limited:
            return summary
        guardrails = summary["guardrails"]
        workers = summary["worker_results"]
        for worker in workers:
            agent = worker["agent_id"]
            if agent not in self.limited:
                continue
            worker["returncode"], base_head = self.limited[agent]
            enqueued = worker.get("enqueued") or {}
            committed = enqueued.get("commit_sha") != base_head and (
                enqueued.get("queued") or enqueued.get("status") in ("queued", "merged")
            )
            if not committed:
                paused = guardrails.get("swarm_paused") or guardrails.get("agents", {}).get(agent, {}).get("paused")
                worker["status"] = "paused" if paused else "failed"
                worker["rate_limited"] = True
        return {
            **summary,
            **{f"workers_{state}": sum(w["status"] == state for w in workers) for state in ("ok", "failed", "paused")},
        }


def _combine_worker_attempts(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    if len(attempts) == 1:
        return attempts[0]
    results = {r["agent_id"]: r for attempt in attempts for r in attempt["worker_results"]}
    workers = list(results.values())
    return {
        **attempts[-1], "worker_results": workers,
        "workers_total": len(workers),
        **{f"workers_{state}": sum(r["status"] == state for r in workers) for state in ("ok", "failed", "paused")},
        "wall_s": sum(item["wall_s"] for item in attempts),
        "final_drain_count": sum(item["final_drain_count"] for item in attempts),
    }


def _diff_brief_lines(prev_text: str, now_text: str) -> str:
    """Line diff between two `BRIEF.md` snapshots (mirrors `paprika3d/src/loop.ts:diffLines`)."""
    left = [ln.rstrip() for ln in (prev_text or "").splitlines() if ln.strip()]
    right = [ln.rstrip() for ln in (now_text or "").splitlines() if ln.strip()]
    added: list[str] = []
    for ln in right:
        if ln in left:
            left.remove(ln)
        else:
            added.append(ln)
    return "\n".join([*(f"+ {ln}" for ln in added), *(f"- {ln}" for ln in left)])


def _latest_of_progress(progress_text: str) -> str:
    """Slice `paprika-swarm/PROGRESS.md` to the last Wave, last Critic, and any subsequent request-changed note."""
    sections = re.split(r"(?m)^(?=## Wave \d|### Critic \d|## The request changed)", progress_text or "")
    last_wave = max((i for i, s in enumerate(sections) if s.startswith("## Wave ")), default=-1)
    last_critic = max((i for i, s in enumerate(sections) if s.startswith("### Critic ")), default=-1)
    last_change = max((i for i, s in enumerate(sections) if s.startswith("## The request changed")), default=-1)
    keep = sorted({i for i in (last_wave, last_critic, last_change if last_change > last_critic else -1) if i >= 0})
    parts = [
        "Latest wave handoff cut from paprika-swarm/PROGRESS.md (do not repeat dead-ends; close the top remaining glitches one at a time).",
        *(sections[i].strip() for i in keep),
    ]
    return "\n\n".join(parts) + "\n"


def _append_swarm_progress(
    repo_root: Path,
    wave: int,
    *,
    strategy: str,
    merged: int,
    wall_s: float,
    critique: Mapping[str, Any] | None = None,
    brief_diff: str = "",
) -> tuple[Path, Path]:
    """Append a structured wave/critic record to `paprika-swarm/PROGRESS.md` and rewrite `LATEST.md`."""
    out_dir = repo_root / "paprika-swarm"
    out_dir.mkdir(parents=True, exist_ok=True)
    progress_path = out_dir / "PROGRESS.md"
    latest_path = out_dir / "LATEST.md"
    if not progress_path.is_file():
        progress_path.write_text(
            "# Paprika Swarm Progress\n\n"
            "Each wave appends `## Wave n` and `### Critic n` here. `LATEST.md` holds the latest handoff.\n",
            encoding="utf-8",
        )
    cur = progress_path.read_text(encoding="utf-8", errors="replace").rstrip()
    blocks: list[str] = [cur]
    if brief_diff.strip():
        blocks.append(
            f"## The request changed\n\n`BRIEF.md` changed before Wave {wave}; pivot next fixes to match:\n```diff\n{brief_diff.strip()}\n```"
        )
    blocks.append(
        f"## Wave {wave}\n\n- Strategy: `{strategy}`\n- Wall time: `{wall_s:.1f}s`\n- Merged commits (cumulative): `{merged}`"
    )
    if critique:
        dg = critique.get("decision_grade") or {}
        dec_line = (
            f" | `gemini-decision-1`: `{dg.get('calibrated_score')}` (`{dg.get('passed_count')}/{dg.get('total_checks')}` checks, primary lane: `{dg.get('primary_failing_lane')}`)"
            if dg
            else ""
        )
        glitches = [str(g) for g in (critique.get("glitches") or ())][:6]
        glitch_lines = "\n".join(f"  - {g}" for g in glitches) if glitches else "  - (none)"
        rollback_line = (
            f"- **ROB ROLLBACK:** Wave {wave} regressed and was reverted to `{str(critique.get('rob_rollback_to'))[:8]}` — do NOT repeat Wave {wave}'s approach.\n"
            if critique.get("rob_rollback_to")
            else ""
        )
        grade = (f"- Score: **`{critique['score']}/10`** (judge: `{critique.get('opus_score')}`{dec_line})"
                 if critique.get("score") is not None else f"- {critique.get('review_kind')} review, unscored")
        blocks.append(
            f"### Critic {wave}\n\n"
            f"{grade}\n"
            f"{rollback_line}"
            f"- Summary: {critique.get('summary') or '(none)'}\n"
            f"- Top glitches:\n{glitch_lines}"
        )
    full_text = "\n\n".join(blocks) + "\n"
    progress_path.write_text(full_text, encoding="utf-8")
    latest_path.write_text(_latest_of_progress(full_text), encoding="utf-8")
    return progress_path, latest_path


def _write_swarm_report_md(repo_root: Path, result: Mapping[str, Any]) -> Path:
    """Write a durable human-readable `paprika-swarm/REPORT.md` summarizing the run."""
    out_dir = repo_root / "paprika-swarm"
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "REPORT.md"
    lines = [
        "# Paprika Swarm Report",
        "",
        f"- **Best score:** `{result.get('best_score')}`",
        f"- **Best commit:** `{result.get('best_sha') or '(none)'}` (`git checkout paprika-swarm/best`)",
        f"- **Waves completed:** `{result.get('waves_completed')}`",
        f"- **Stop reason:** `{result.get('stop_reason') or 'completed_waves'}`",
        "",
        "| Wave | Strategy | Score | Judge | Decision-1 | Checks | Merges | Wall (s) |",
        "|---:|---|---:|---:|---:|---|---:|---:|",
    ]
    for w in result.get("waves") or ():
        c = w.get("critique") or {}
        dg = c.get("decision_grade") or {}
        sw = w.get("swarm") or {}
        chk = f"{dg.get('passed_count')}/{dg.get('total_checks')}" if dg else "-"
        lines.append(
            f"| {w.get('wave')} | `{w.get('strategy') or '-'}` | {c.get('score') or c.get('review_kind', '-')} | "
            f"{c.get('opus_score') or '-'} | {dg.get('calibrated_score', '-')} | "
            f"{chk} | {(sw.get('train_status') or {}).get('merged', '-')} | {sw.get('wall_s', '-')} |"
        )
    lines.extend(["", "## Work submitted", "", f"Pending requests: {result.get('pending_requests', 0)}"])
    if result.get("starting_check"):
        start = result["starting_check"]
        lines.append(f"Starting check on {start['sha'][:12]}: {start['status']} in {start['seconds']}s")
    if result.get("starting_blocker"):
        lines.append(result["starting_blocker"])
    for wave in result["waves"]:
        for row in wave["contributions"]:
            detail = f" (paused for {row['pause']})" if row["pause"] else ""
            saved = f" at {row['commit']}" if row["commit"] else ""
            lines.append(f"- {row['agent']}: {row['queue']}{saved}{detail}")
    metrics = result.get("metrics") or {}
    if metrics:
        lines.extend([
            "",
            "## Efficiency & Recovery",
            "",
            f"- **Verified promotions:** {metrics.get('verified_promotions', 0)}",
            f"- **Total worker hours:** {metrics.get('total_worker_hours', 0.0)} ({metrics.get('total_worker_seconds', 0.0)}s)",
            f"- **Verified improvements / worker-hour:** {metrics.get('improvements_per_worker_hour', 0.0)}",
            f"- **Net score gain / worker-hour:** {metrics.get('net_score_gain_per_worker_hour', 0.0)}",
            f"- **Preserved failed attempts:** {metrics.get('preserved_failed_attempts', 0)}",
            f"- **Recovery actions:** {metrics.get('recovery_actions', 0)}",
        ])
    lines.append("")
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def _sync_live_brief_edit(repo_root: Path, branch: str, prev_brief: str, wave_idx: int) -> tuple[str, str]:
    """Detect live user edits to `BRIEF.md` on disk, commit them onto `branch`, and return `(now_brief, diff)`."""
    brief_file = repo_root / "BRIEF.md"
    if not brief_file.is_file():
        return prev_brief, ""
    now_brief = brief_file.read_text(encoding="utf-8", errors="replace")
    diff = _diff_brief_lines(prev_brief, now_brief)
    if not diff:
        return now_brief, ""
    if _git(repo_root, "rev-parse", "--verify", branch).returncode == 0:
        existing_wt = _find_branch_worktree(repo_root, branch)
        temp_wt: Path | None = None
        wt = existing_wt
        if wt is None:
            temp_wt = repo_root / ".git" / "swarm-coordinator" / f"brief-sync-{int(time.time() * 1000)}"
            temp_wt.parent.mkdir(parents=True, exist_ok=True)
            if _git(repo_root, "worktree", "add", str(temp_wt), branch).returncode == 0:
                wt = temp_wt
        if wt is not None:
            try:
                (wt / "BRIEF.md").write_text(now_brief, encoding="utf-8")
                _git(wt, "add", "--", "BRIEF.md")
                _git(
                    wt,
                    "-c", "user.name=Paprika Swarm",
                    "-c", "user.email=paprika-swarm@local",
                    "commit", "-m", f"chore(brief): apply live user BRIEF.md edits before wave {wave_idx}",
                )
            finally:
                if temp_wt is not None:
                    _git(repo_root, "worktree", "remove", "--force", str(temp_wt))
    return now_brief, diff


SCRATCHPAD_MAX_CHARS = 3000
_VALID_REQ_STATUSES = frozenset({"pending", "passing", "regressed", "retired"})
_LANE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("lighting-look", ("light", "shader", "post", "camera", "fog", "sky", "palette", "look", "color", "shadow", "dither", "bokeh", "contrast", "bloom", "visual", "framing")),
    ("world-terrain", ("terrain", "ground", "court", "arena", "map", "platform", "track", "building", "tree", "bonsai", "wall", "grid", "board", "path", "landmark", "slot", "tile")),
    ("player-controls", ("control", "move", "movement", "input", "wasd", "arrow", "jump", "swing", "serve", "aim", "select", "swap", "place", "player", "keyboard")),
    ("entities-ai", ("enemy", "ai", "opponent", "npc", "creep", "mob", "boss", "spawn", "tower", "turret", "projectile", "agent", "collectible", "character")),
    ("gameplay-loop", ("score", "combo", "match", "economy", "gold", "coin", "resource", "win", "lose", "health", "hp", "wave", "progression", "loop", "timer", "upgrade", "rule", "contract")),
    ("hud-menus", ("hud", "ui", "menu", "text", "label", "counter", "panel", "bar", "banner", "button", "indicator", "overlay", "toast")),
    ("audio-juice", ("audio", "sound", "sfx", "particle", "burst", "trail", "shake", "juice", "feedback", "flash", "vfx")),
    ("tests-perf", ("perf", "fps", "keypoint", "test", "smoke")),
)


def _infer_requirement_lane(text: str, active_lanes: Sequence[str], *, fallback_idx: int = 0) -> str:
    lanes = list(active_lanes) or [l.lane_id for l in PAPRIKA_LANES[:DEFAULT_PAPRIKA_WORKERS]]
    low = (text or "").lower()
    for lane_id, words in _LANE_KEYWORDS:
        if lane_id in lanes and any(w in low for w in words):
            return lane_id
    preferred = [l for l in ("gameplay-loop", "player-controls", "world-terrain", "lighting-look", "entities-ai", "hud-menus") if l in lanes]
    pool = preferred or lanes
    return pool[fallback_idx % len(pool)]


def seed_public_requirements(repo_root: Path | str, active_lanes: Sequence[str]) -> list[dict[str, Any]]:
    """Seed public-only `requirements.json` strictly from `BRIEF.md` and optional repo `public-contract.json`."""
    root = Path(repo_root).resolve()
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_descs: set[str] = set()

    brief = root / "BRIEF.md"
    if brief.is_file():
        lines = brief.read_text(encoding="utf-8", errors="replace").splitlines()
        in_must_have = False
        must_bullets: list[str] = []
        all_bullets: list[str] = []
        for raw in lines:
            s = raw.strip()
            if s.startswith("#"):
                hdr = s.lstrip("#").strip().lower()
                in_must_have = any(k in hdr for k in ("must have", "requirement", "core feature", "feature"))
                continue
            if re.match(r"^[-*]\s+\S", s) or re.match(r"^\d+\.\s+\S", s):
                body = re.sub(r"^(?:[-*]|\d+\.)\s+", "", s).strip()
                if len(body) < 4 or body.lower().startswith(("look.md", "design.md", "characters.md", "refs/")):
                    continue
                all_bullets.append(body)
                if in_must_have:
                    must_bullets.append(body)
        chosen = must_bullets or all_bullets
        for idx, desc in enumerate(chosen[:16], start=1):
            norm = desc.lower()
            if norm in seen_descs:
                continue
            seen_descs.add(norm)
            req_id = f"REQ-{idx}"
            seen_ids.add(req_id)
            items.append({
                "id": req_id,
                "description": desc[:220],
                "owner_lane": _infer_requirement_lane(desc, active_lanes, fallback_idx=idx - 1),
                "status": "pending",
                "last_verified_wave": None,
                "source": "brief",
            })

    # Optional public contract ONLY — NEVER read hidden-contract.json or private --external-contract files!
    pub_contract = root / "public-contract.json"
    if pub_contract.is_file():
        try:
            raw_pub = json.loads(pub_contract.read_text(encoding="utf-8"))
        except Exception:
            raw_pub = None
        entries: list[Any] = []
        if isinstance(raw_pub, dict):
            for key in ("requirements", "public_requirements", "checks", "assertions"):
                if isinstance(raw_pub.get(key), list):
                    entries.extend(raw_pub[key])
        elif isinstance(raw_pub, list):
            entries.extend(raw_pub)
        for idx, entry in enumerate(entries[:20], start=1):
            if isinstance(entry, Mapping):
                req_id = str(entry.get("id") or f"PUB-{idx}").strip()
                desc = str(entry.get("description") or entry.get("title") or entry.get("name") or req_id).strip()
                lane = str(entry.get("owner_lane") or "").strip()
            elif isinstance(entry, str) and entry.strip():
                req_id = f"PUB-{idx}"
                desc = entry.strip()
                lane = ""
            else:
                continue
            if not req_id or req_id in seen_ids:
                continue
            seen_ids.add(req_id)
            items.append({
                "id": req_id,
                "description": desc[:220],
                "owner_lane": lane if lane in active_lanes else _infer_requirement_lane(f"{req_id} {desc}", active_lanes, fallback_idx=len(items)),
                "status": "pending",
                "last_verified_wave": None,
                "source": "public_contract",
            })
    return items


def load_requirements_ledger(path: Path | str | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    p = Path(path)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = raw.get("items") if isinstance(raw, dict) and isinstance(raw.get("items"), list) else raw
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping) or not row.get("id"):
            continue
        status = str(row.get("status") or "pending").strip().lower()
        if status not in _VALID_REQ_STATUSES:
            status = "pending"
        entry_out: dict[str, Any] = {
            "id": str(row["id"]).strip(),
            "description": str(row.get("description") or row["id"]).strip()[:220],
            "owner_lane": str(row.get("owner_lane") or "gameplay-loop").strip(),
            "status": status,
            "last_verified_wave": int(row["last_verified_wave"]) if isinstance(row.get("last_verified_wave"), int) else None,
        }
        if isinstance(row.get("source"), str) and row["source"].strip():
            entry_out["source"] = row["source"].strip()
        out.append(entry_out)
    return out


def save_requirements_ledger(path: Path | str | None, requirements: Sequence[Mapping[str, Any]]) -> None:
    if path is None:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(list(requirements), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(p)


def update_requirements_ledger(
    requirements: Sequence[Mapping[str, Any]],
    *,
    wave: int,
    active_lanes: Sequence[str],
    gate_result: Mapping[str, Any] | None = None,
    critique: Mapping[str, Any] | None = None,
    rolled_back: bool = False,
) -> list[dict[str, Any]]:
    """Update public requirement statuses strictly from sanitized gate/critic outputs."""
    items = [dict(r) for r in requirements]
    by_id: dict[str, dict[str, Any]] = {str(r["id"]): r for r in items if r.get("id")}
    candidate_rejected = bool(rolled_back) or (
        isinstance(gate_result, Mapping) and gate_result.get("promoted") is False
    )

    def _norm_status(raw_status: str, prev_status: str | None) -> str:
        s = (raw_status or "").strip().lower()
        if s in ("passing", "pass", "passed", "ok", "green"):
            return "passing"
        if s in ("regressed", "regression"):
            return "regressed"
        if s in ("retired", "dropped", "removed"):
            return "retired"
        if s in ("fail", "failed", "failing", "red"):
            return "regressed" if prev_status == "passing" else "pending"
        return "pending"

    if isinstance(gate_result, Mapping):
        pub_reqs = gate_result.get("public_requirements")
        if isinstance(pub_reqs, Mapping) and pub_reqs:
            gate_ids = {str(k).strip() for k in pub_reqs if str(k).strip()}
            # When an external gate approves with authoritative requirement IDs, retire unmatched
            # BRIEF.md bullets (explicitly tagged source="brief") so informational text does not
            # block gate convergence — never retire public-contract/gate items or on rejection.
            if not candidate_rejected:
                for item in items:
                    rid = str(item.get("id") or "")
                    if item.get("source") == "brief" and rid not in gate_ids and item.get("status") != "retired":
                        item["status"] = "retired"
                        item["last_verified_wave"] = int(wave)
            for req_id, raw_st in pub_reqs.items():
                rid = str(req_id).strip()
                if not rid:
                    continue
                if rid in by_id:
                    prev = str(by_id[rid].get("status") or "pending")
                    nxt = _norm_status(str(raw_st), prev)
                    if candidate_rejected and nxt in ("passing", "retired"):
                        # Never promote/retire requirements from a rejected/rolled-back candidate.
                        nxt = prev
                    by_id[rid]["status"] = nxt
                    by_id[rid]["last_verified_wave"] = int(wave)
                else:
                    nxt = _norm_status(str(raw_st), None)
                    if candidate_rejected and nxt in ("passing", "retired"):
                        nxt = "pending"
                    entry = {
                        "id": rid,
                        "description": f"Public gate requirement {rid}",
                        "owner_lane": _infer_requirement_lane(rid, active_lanes, fallback_idx=len(items)),
                        "status": nxt,
                        "last_verified_wave": int(wave),
                        "source": "gate",
                    }
                    items.append(entry)
                    by_id[rid] = entry

        for rid in (gate_result.get("regressed_requirements") or ()):
            key = str(rid).strip()
            if key in by_id:
                by_id[key]["status"] = "regressed"
                by_id[key]["last_verified_wave"] = int(wave)

        tags = [str(t).strip() for t in (gate_result.get("failure_tags") or ()) if str(t).strip()]
        active_gate_ids: set[str] = set()
        for tag in tags:
            if tag in ("requirement_regression",):
                continue
            slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", tag).strip("-").upper()[:40]
            if not slug:
                continue
            gid = f"GATE-{slug}"
            active_gate_ids.add(gid)
            if gid in by_id:
                prev = str(by_id[gid].get("status") or "pending")
                by_id[gid]["status"] = "regressed" if prev == "passing" else "pending"
                by_id[gid]["last_verified_wave"] = int(wave)
            else:
                entry = {
                    "id": gid,
                    "description": f"Resolve public gate tag `{tag}`",
                    "owner_lane": _infer_requirement_lane(tag, active_lanes, fallback_idx=len(items)),
                    "status": "pending",
                    "last_verified_wave": int(wave),
                }
                items.append(entry)
                by_id[gid] = entry

        if not candidate_rejected:
            for item in items:
                iid = str(item["id"])
                if iid.startswith("GATE-") and iid not in active_gate_ids and item.get("status") in ("pending", "regressed"):
                    item["status"] = "passing"
                    item["last_verified_wave"] = int(wave)

    if isinstance(critique, Mapping) and not candidate_rejected:
        dg = critique.get("decision_grade")
        checklist = dg.get("checklist") if isinstance(dg, Mapping) else None
        if isinstance(checklist, Mapping):
            for name, chk in checklist.items():
                if name == "improved_over_prev" or not isinstance(chk, Mapping):
                    continue
                cid = f"VIS-{re.sub(r'[^a-zA-Z0-9_-]+', '-', str(name)).strip('-').upper()[:36]}"
                passed = bool(chk.get("passed"))
                chk_lane = str(chk.get("lane") or "").strip()
                owner = chk_lane if chk_lane in active_lanes else _infer_requirement_lane(str(name), active_lanes, fallback_idx=len(items))
                if cid in by_id:
                    prev = str(by_id[cid].get("status") or "pending")
                    by_id[cid]["status"] = "passing" if passed else ("regressed" if prev == "passing" else "pending")
                    by_id[cid]["last_verified_wave"] = int(wave)
                else:
                    entry = {
                        "id": cid,
                        "description": f"Visual check `{name}`",
                        "owner_lane": owner,
                        "status": "passing" if passed else "pending",
                        "last_verified_wave": int(wave),
                    }
                    items.append(entry)
                    by_id[cid] = entry

    return items


def _outstanding_requirements(requirements: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if not requirements:
        return []
    regressed = [dict(r) for r in requirements if r.get("status") == "regressed"]
    pending = [dict(r) for r in requirements if r.get("status") == "pending"]
    return [*regressed, *pending]


def _requirements_by_lane(
    requirements: Sequence[Mapping[str, Any]] | None,
    active_lanes: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    active_set = set(active_lanes)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for req in _outstanding_requirements(requirements):
        lane = str(req.get("owner_lane") or "")
        if active_set and lane not in active_set:
            lane = _infer_requirement_lane(f"{req.get('id', '')} {req.get('description', '')}", active_lanes)
        if lane:
            grouped.setdefault(lane, []).append(req)
    return grouped


def _requirements_summary(requirements: Sequence[Mapping[str, Any]] | None) -> dict[str, int]:
    reqs = list(requirements or ())
    return {
        "total": len(reqs),
        "passing": sum(1 for r in reqs if r.get("status") == "passing"),
        "pending": sum(1 for r in reqs if r.get("status") == "pending"),
        "regressed": sum(1 for r in reqs if r.get("status") == "regressed"),
        "retired": sum(1 for r in reqs if r.get("status") == "retired"),
    }


def render_scratchpad(
    *,
    wave: int,
    best_sha: str,
    requirements: Sequence[Mapping[str, Any]],
    dead_ends: Sequence[str],
    critique: Mapping[str, Any] | None = None,
    gate_result: Mapping[str, Any] | None = None,
    max_chars: int = SCRATCHPAD_MAX_CHARS,
) -> str:
    """Render a bounded (`<= 3,000` chars) rewritten cross-wave handoff."""
    passing = [r for r in requirements if r.get("status") == "passing"]
    open_reqs = _outstanding_requirements(requirements)
    lines: list[str] = [
        f"# Paprika Swarm Scratchpad (Wave {wave})",
        f"- Best verified commit: `{best_sha or '(none yet)'}`",
    ]
    if isinstance(gate_result, Mapping):
        tags = ", ".join(str(t) for t in (gate_result.get("failure_tags") or ())[:6]) or "none"
        lines.append(f"- Last gate: promoted=`{bool(gate_result.get('promoted'))}` failure_tags=`{tags}`")
    elif isinstance(critique, Mapping) and critique.get("score") is not None:
        lines.append(f"- Last critic score: `{critique.get('score')}/10` — {str(critique.get('summary') or '')[:140]}")

    lines.append("")
    lines.append("## Locked Passing Requirements (DO NOT REGRESS)")
    if passing:
        for r in passing[:12]:
            lines.append(f"- `{r['id']}` [{r.get('owner_lane', '?')}]: {str(r.get('description') or '')[:110]}")
    else:
        lines.append("- (none verified passing yet)")

    lines.append("")
    lines.append("## Active Failing / Pending Requirements")
    if open_reqs:
        for r in open_reqs[:12]:
            st = str(r.get("status") or "pending").upper()
            lines.append(f"- [{st}] `{r['id']}` [{r.get('owner_lane', '?')}]: {str(r.get('description') or '')[:120]}")
    else:
        lines.append("- (all tracked public requirements passing)")

    lines.append("")
    lines.append("## Dead Ends (Rolled-Back Waves — DO NOT REPEAT)")
    if dead_ends:
        for note in list(dead_ends)[-6:]:
            lines.append(f"- {str(note)[:180]}")
    else:
        lines.append("- (none)")

    text = "\n".join(lines).strip() + "\n"
    if len(text) > max_chars:
        text = text[: max_chars - 24].rstrip() + "\n... [truncated]\n"
    return text


def write_scratchpad(path: Path | str | None, text: str) -> None:
    if path is None:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text[:SCRATCHPAD_MAX_CHARS], encoding="utf-8")
    tmp.replace(p)


def _format_requirements_handoff(
    requirements: Sequence[Mapping[str, Any]] | None,
    scratchpad_text: str = "",
    *,
    lane_id: str | None = None,
) -> str:
    """Format public requirement slice and rewritten `SCRATCHPAD.md` for fresh-context wave handoff."""
    parts: list[str] = []
    if requirements:
        passing = [r for r in requirements if r.get("status") == "passing"]
        open_reqs = _outstanding_requirements(requirements)
        if lane_id is not None:
            lane_open = [r for r in open_reqs if r.get("owner_lane") == lane_id]
        else:
            lane_open = open_reqs
        if passing:
            parts.append(
                "LOCKED PASSING PUBLIC REQUIREMENTS (DO NOT REGRESS): "
                + ", ".join(f"`{r['id']}`" for r in passing[:10])
            )
        if lane_open:
            parts.append(
                "ASSIGNED PUBLIC REQUIREMENTS TO SATISFY THIS WAVE:\n"
                + "\n".join(
                    f"- [{str(r.get('status', 'pending')).upper()}] `{r['id']}`: {r.get('description', '')}"
                    for r in lane_open[:6]
                )
            )
    if scratchpad_text.strip():
        parts.append(
            "FRESH-CONTEXT CROSS-WAVE HANDOFF (`SCRATCHPAD.md`):\n"
            + scratchpad_text.strip()[:SCRATCHPAD_MAX_CHARS]
        )
    if not parts:
        return ""
    return "\n\n".join(parts) + "\n\n"


def _choose_wave_strategy(
    wave_idx: int,
    *,
    wave2_mode: str,
    last_critique: Mapping[str, Any] | None,
    brief_changed: bool,
    n_workers: int,
    staged_wave1: bool,
    loop_mode: bool,
    requirements: Sequence[Mapping[str, Any]] | None = None,
    active_lanes: Sequence[str] = (),
) -> str:
    """Adaptively choose between parallel fan-out (`split`/`micro`/`parallel`) and sighted one-at-a-time Chrome polish (`surgeon`)."""
    if wave_idx == 1:
        return "staged_wave1" if (staged_wave1 and n_workers >= 4) else "parallel"
    if n_workers == 1:
        return "solo"
    if not loop_mode and wave_idx == 2:
        return wave2_mode
    if requirements is not None:
        eff_lanes = list(active_lanes) or [l.lane_id for l in PAPRIKA_LANES[:n_workers]]
        open_by_lane = _requirements_by_lane(requirements, eff_lanes)
        if wave_idx >= 3 or (loop_mode and wave_idx >= 2):
            if brief_changed:
                return "split"
            if len(open_by_lane) >= 2:
                return "micro" if wave2_mode in ("micro", "parallel") else "split"
            if len(open_by_lane) == 1:
                return "surgeon"
    c = last_critique or {}
    score = float(c.get("score") or 0.0)
    lane_tasks = c.get("lane_tasks") if isinstance(c.get("lane_tasks"), Mapping) else {}
    implicated_count = sum(1 for v in lane_tasks.values() if v)
    if brief_changed:
        return "split"
    if wave_idx == 2 and score < 7.8 and implicated_count >= 2:
        return "split"
    if score < 7.2 and implicated_count >= 3:
        return "split"
    return "surgeon"


def build_visual_surgeon_task(
    repo_root: Path | str,
    *,
    wave: int = 2,
    critique: Mapping[str, Any] | None = None,
    requirements: Sequence[Mapping[str, Any]] | None = None,
    scratchpad_text: str = "",
    workers: int = DEFAULT_PAPRIKA_WORKERS,
    claude_model: str | None = None,
    max_turns: int = 18,
    paprika_bin: str = "npx -y paprika3d",
    command_override: str | None = None,
    source_ref: str | None = None,
    paprika_root: Path | str | None = None,
    style_skills: Sequence[str] = (),
    loop_polish: bool = False,
    timeout_s: float = 480.0,
) -> WorkerTask:
    """Chrome-sighted Visual Surgeon for Wave 2+: push-compiled implicated modules + `--effort medium` + `before`/`compare` verification."""
    n_workers = validate_worker_count(workers)
    cmd = command_override or build_claude_worker_command(
        model=claude_model,
        max_turns=max_turns,
        effort="medium",
        strict_mcp=True,
        mcp_config=".mcp.json",
        setting_sources="project,local",
        no_session_persistence=True,
    )
    all_mod_paths = tuple(l.owned_paths[0] for l in PAPRIKA_LANES[:n_workers])
    owned = ("src/state.js", *all_mod_paths, "game-tests.json")

    c = critique or {}
    prev_score = c.get("score")
    summary = str(c.get("summary") or "")
    glitches = [str(g) for g in (c.get("glitches") or ())][:10]
    lane_tasks = c.get("lane_tasks") if isinstance(c.get("lane_tasks"), Mapping) else {}
    top_notes: list[str] = []
    for lane_id, items in lane_tasks.items():
        if isinstance(items, list):
            for it in items[:2]:
                top_notes.append(f"[{lane_id}] {it}")

    # Push-compile state.js + assets.json + LOOK.md + top 4 implicated modules (line-numbered) so surgeon skips 15+ Read calls!
    implicated_lanes = select_micro_surgeon_lanes(
        c, [l.lane_id for l in PAPRIKA_LANES[:n_workers]], max_lanes=4, requirements=requirements,
    )
    if not implicated_lanes:
        implicated_lanes = ["lighting-look", "world-terrain", "player-controls", "entities-ai"]
    packet_files: list[tuple[str, int]] = [
        ("LOOK.md", 1200),
        ("CHARACTERS.md", 1200),
        ("DESIGN.md", 1000),
        ("assets.json", 600),
        ("src/state.js", 3600),
    ]
    for lid in implicated_lanes:
        packet_files.append((f"src/modules/{lid}.js", 5200))
    surgeon_packet = _compile_live_context_packet(repo_root, packet_files, ref=source_ref, numbered=True)
    skill_packet = _compile_style_skill_packet(paprika_root, style_skills, lane_id="surgeon")
    latest_md = Path(repo_root).resolve() / "paprika-swarm" / "LATEST.md"
    latest_block = (
        f"\nPRIOR LOOP HANDOFF (`paprika-swarm/LATEST.md` — do not repeat already-done fixes or known dead ends):\n"
        f"{latest_md.read_text(encoding='utf-8', errors='replace').strip()[:2000]}\n\n"
        if latest_md.is_file()
        else ""
    )
    polish_discipline = (
        "SIGHTED ONE-GLITCH-AT-A-TIME POLISH LOOP (`paprika-make` / `paprika-loop` discipline):\n"
        "Pick the TOP 3 highest-impact glitches from the list above (or from a live `BRIEF.md` change) and close them ONE AT A TIME: "
        "inspect with `look` (`zoom` on character/detail) or `feel` -> make ONE targeted `Edit` -> re-run `look`/`interact`/`feel` to verify the fix actually landed -> then move to the next glitch!\n\n"
        if loop_polish
        else ""
    )

    glitch_block = "\n".join(f"- {g}" for g in glitches) if glitches else "- Improve visual polish, hero visibility, and feel."
    notes_block = "\n".join(f"- {n}" for n in top_notes[:10]) if top_notes else ""
    guard_block = _format_decision_guard_block(c)
    req_handoff = _format_requirements_handoff(requirements, scratchpad_text, lane_id=None)

    prompt = (
        f"You are the Chrome-sighted **Visual Director & Surgeon** (`w{wave}-surgeon`) for Wave {wave} of a Paprika Swarm 3D game.\n"
        f"Prior waves already built the full modular game across `src/state.js` and `src/modules/*.js` (prior Critic score: {prev_score}/10).\n"
        f"Prior Critic summary: {summary}\n\n"
        f"{guard_block}{req_handoff}{latest_block}{polish_discipline}"
        f"CRITICAL GLITCHES TO FIX (WORST-FIRST — close the top 2–3 cleanly without regressing any LOCKED PASSING INVARIANT!):\n{glitch_block}\n\n"
        + (f"SPECIFIC LANE FIXES:\n{notes_block}\n\n" if notes_block else "")
        + "DO-NO-HARM REGRESSION GUARD (MANDATORY):\n"
        "- NEVER edit `src/main.js` — keep all edits strictly inside `src/state.js`, `src/modules/*.js`, and `game-tests.json` (wire occluders via `ctx.applyDitherOcclusion(mat)` and `ctx.shared.occluders` / `ctx.worldIndex.occluders`, and post-passes via `ctx.setRenderPass`).\n"
        "- NEVER break a passing system to fix another: never set hero glow/aura `visible = false`, never strip `applyDitherOcclusion` from foreground arches/posts/banners, and never trade off framing vs. dither. Before committing, confirm in `observe()._scene` and `look` (`compare: 'before'`) that EVERY locked invariant still holds!\n\n"
        + "WORKFLOW (DECISIVE, FAST & SIGHTED — <= 18 tool calls total, target < 160s):\n"
        "1. First call `paprika3d` MCP `open` (cwd='.', url='index.html'), `observe`, and `look` with `{ save: 'before' }` to SEE the live frame and inspect `_scene` (`playerScreenPct`, `playerEdgeClipped`, `playerOccluded`, `coplanarPairs`, `hasCustomRenderPass`, `offscreenMeshes`).\n"
        "2. `src/state.js` and the top 4 implicated modules are ALREADY PRE-COMPILED WITH LINE NUMBERS below! Make DECISIVE multi-file `Edit` fixes across framing, lighting/post-pass, prop placement, character silhouette, and gameplay responsiveness — do NOT stop after a timid 5-line tweak when score < 7.0! (NEVER read `fx.d.ts`, `geo.js`, or `navmesh.js` — they are hook-blocked.)\n"
        "   - Use `../../fx.js` helpers (`tex.noise`, `tex.wood`, `foliage`, `crown`, `post`, `sfx`, `burst`) for lush textures — ALWAYS set material `color: 0xffffff` when using a colored `map: tex.noise/tex.bricks/tex.wood` so Three.js never darkens it; use **`ctx.loadGLB('<stem>')`** (with `GLTFLoader` + `MeshoptDecoder` already wired, NEVER `MeshoptDecoder.js`) for GLBs; keep `state.phase === 'playing'` at boot (use `state.subphase` for serve/rally sub-states); keep tilt-shift focus band `vUv.y 0.30..0.70` RAZOR SHARP (`maxBlur <= 0.0045` only at far top/near bottom); and use `ctx.setRenderPass((ctx, dt) => ...)` for WebGL post-passes.\n"
        "3. HARD VISUAL TARGETS BEFORE COMMITTING:\n"
        "   - Hero/subject (`player`) AND key cast/landmarks (opponent, BOTH baselines/tray rims, bonsai trees, lantern, bench, umpire chair, or platform tiers) MUST be clearly visible and UNCLIPPED at Frame 0 (`_scene.playerOccluded === false`, `_scene.playerEdgeClipped === false`, `_scene.playerScreenPct >= 1.8`, crisp contrast against ground).\n"
        "   - ZERO z-fighting (`_scene.coplanarPairs.length === 0` and zero `Surfaces:` warnings in `look`).\n"
        "   - Signature visual effect from BRIEF.md (crisp tilt-shift pixel diorama bokeh+dither+Sobel ink, OR Bayer 4x4 screen-door camera occlusion dither) MUST be active (`hasCustomRenderPass === true`) and unmistakably visible in `look`!\n"
        "   - ZERO blocking 'PRESS SPACE TO SERVE' / modal banners, clean crisp HUD, responsive WASD/Arrow/action controls verified by `interact`, and `errorCount === 0`.\n"
        "4. Re-run `paprika3d` `look` with `{ compare: 'before' }` (plus `look` with `zoom` when fixing character faces/rackets, and `reference` with `compare: true` if `refs/sheets/LOOK.png` exists) + `feel` on the primary gameplay action + 1 `interact` pass to CONFIRM visually and kinesthetically that your fixes lifted the frame into a >= 7.5/10 showcase!\n"
        f"{skill_packet}"
        f"{surgeon_packet}"
        f"5. Run `{paprika_bin} check --cwd . --url index.html --ci --json` to confirm 100% of keypoints pass with `errorCount == 0`.\n"
        f"6. Stage and commit cleanly using:\n"
        f"`git add src/ game-tests.json && git -c user.name='Paprika-surgeon' -c user.email='surgeon@paprika.local' commit -m 'fix(surgeon): wave {wave} visual and gameplay polish'`"
    )
    return WorkerTask(
        agent_id=f"w{wave}-surgeon",
        command=cmd,
        task=prompt,
        branch=f"swarm/w{wave}-surgeon",
        paths=owned,
        timeout_s=timeout_s,
    )


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SUPPORTED_BOARD_BACKENDS = frozenset({"", "deterministic-sqlite", "decision-http", "remote-http", "shadow-neural"})


def _validate_decision_backend_config(
    *,
    board_backend: str | None = None,
    decision_url: str | None = None,
) -> tuple[str, str | None]:
    backend = (board_backend if board_backend is not None else os.environ.get("SWARM_BOARD_BACKEND", "")).strip()
    if backend not in _SUPPORTED_BOARD_BACKENDS:
        raise ValueError(f"Unsupported SWARM_BOARD_BACKEND {backend!r}")
    url = (decision_url if decision_url is not None else os.environ.get("SWARM_DECISION_URL", "")).strip() or None
    if backend in ("decision-http", "remote-http"):
        if not url:
            raise ValueError(f"SWARM_BOARD_BACKEND={backend!r} requires a loopback SWARM_DECISION_URL")
        parsed = urlsplit(url)
        if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("SWARM_DECISION_URL must be a loopback http:// endpoint")
    eff_backend = backend or ("decision-http" if url else "deterministic-sqlite")
    if eff_backend not in ("decision-http", "remote-http"):
        url = None
    return eff_backend, url


def _fetch_decision_telemetry(decision_url: str | None, admin_token: str | None) -> dict[str, Any] | None:
    """Query the loopback Decision server's admin-only /telemetry endpoint without touching sealed hooks.py."""
    if not decision_url or not admin_token:
        return None
    parsed = urlsplit(decision_url)
    if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
        return None
    origin = f"{parsed.scheme}://{parsed.netloc}"
    req = Request(f"{origin}/telemetry", headers={"Authorization": f"Bearer {admin_token}"})
    try:
        with urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _summarize_decision_telemetry(
    snapshot: Mapping[str, Any] | None,
    prev_snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(snapshot, Mapping):
        return None
    boards = snapshot.get("boards")
    if not isinstance(boards, Mapping):
        return None
    prev_boards = prev_snapshot.get("boards") if isinstance(prev_snapshot, Mapping) and isinstance(prev_snapshot.get("boards"), Mapping) else {}
    totals = {"hook_calls": 0, "fired": 0, "blocked": 0, "abstained": 0, "notif_tokens_est": 0}
    scorer_batches = 0
    scorer_input_tokens = 0
    scorer_cost_usd = 0.0
    p95_values: list[float] = []
    def _delta_int(cur_map: Mapping[str, Any], prev_map: Mapping[str, Any], key: str) -> int:
        val = cur_map.get(key)
        if not isinstance(val, (int, float)):
            return 0
        prev_val = prev_map.get(key)
        prev_num = int(prev_val) if isinstance(prev_val, (int, float)) else 0
        return max(0, int(val) - prev_num)

    shared_scorer_counted = False
    for name, bdata in boards.items():
        if not isinstance(bdata, Mapping):
            continue
        prev_b = prev_boards.get(name) if isinstance(prev_boards.get(name), Mapping) else {}
        explicit_hook_keys = ("decision_calls", "compile_context_calls", "briefing_calls")
        if any(k in bdata and isinstance(bdata[k], (int, float)) for k in explicit_hook_keys):
            for k in explicit_hook_keys:
                totals["hook_calls"] += _delta_int(bdata, prev_b, k)
        else:
            for k in ("queries", "hook_calls"):
                if k in bdata and isinstance(bdata[k], (int, float)):
                    totals["hook_calls"] += _delta_int(bdata, prev_b, k)
                    break
        for k in ("decision_fired", "fired", "alerts_fired"):
            if k in bdata and isinstance(bdata[k], (int, float)):
                totals["fired"] += _delta_int(bdata, prev_b, k)
                break
        cats = bdata.get("alert_categories") if isinstance(bdata.get("alert_categories"), Mapping) else {}
        prev_cats = prev_b.get("alert_categories") if isinstance(prev_b.get("alert_categories"), Mapping) else {}
        if any(k in cats for k in ("BLOCK_EDIT", "BLOCK")):
            totals["blocked"] += _delta_int(cats, prev_cats, "BLOCK_EDIT") + _delta_int(cats, prev_cats, "BLOCK")
        else:
            for k in ("decision_blocked", "blocked", "blocks"):
                if k in bdata and isinstance(bdata[k], (int, float)):
                    totals["blocked"] += _delta_int(bdata, prev_b, k)
                    break
        for k in ("decision_abstained", "abstained"):
            if k in bdata and isinstance(bdata[k], (int, float)):
                totals["abstained"] += _delta_int(bdata, prev_b, k)
                break
        for k in ("delivered_notification_tokens_est", "notif_tokens_est", "notification_tokens"):
            if k in bdata and isinstance(bdata[k], (int, float)):
                totals["notif_tokens_est"] += _delta_int(bdata, prev_b, k)
                break
        scorer = (
            bdata.get("scorer_stats")
            if isinstance(bdata.get("scorer_stats"), Mapping)
            else (bdata.get("scorer") if isinstance(bdata.get("scorer"), Mapping) else {})
        )
        prev_scorer = (
            prev_b.get("scorer_stats")
            if isinstance(prev_b.get("scorer_stats"), Mapping)
            else (prev_b.get("scorer") if isinstance(prev_b.get("scorer"), Mapping) else {})
        )
        if scorer:
            is_shared = scorer.get("scope") == "scorer_instance"
            if is_shared and shared_scorer_counted:
                continue
            if is_shared:
                shared_scorer_counted = True
            scorer_batches += max(0, int(scorer.get("successful_batches") or 0) - int(prev_scorer.get("successful_batches") or 0))
            scorer_input_tokens += max(0, int(scorer.get("input_tokens") or 0) - int(prev_scorer.get("input_tokens") or 0))
            scorer_cost_usd += max(0.0, float(scorer.get("cost_usd_at_paid_tier") or 0.0) - float(prev_scorer.get("cost_usd_at_paid_tier") or 0.0))
            if isinstance(scorer.get("api_latency_ms_p95"), (int, float)):
                p95_values.append(float(scorer["api_latency_ms_p95"]))
    return {
        **totals,
        "scorer_batches": scorer_batches,
        "scorer_input_tokens": scorer_input_tokens,
        "scorer_cost_usd": round(scorer_cost_usd, 6),
        "scorer_p95_ms": max(p95_values) if p95_values else None,
    }


def _extract_last_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    dec = json.JSONDecoder()
    last_obj: dict[str, Any] | None = None
    pos = 0
    n = len(raw)
    while pos < n:
        idx = raw.find("{", pos)
        if idx < 0:
            break
        try:
            obj, end = dec.raw_decode(raw, idx)
            if isinstance(obj, dict):
                last_obj = obj
            pos = end
        except Exception:
            pos = idx + 1
    return last_obj


def _run_external_gate(
    gate_command: str,
    *,
    integration_worktree: Path,
    head_sha: str,
    wave: int,
    passed_requirements: Sequence[str] = (),
    timeout_s: float = 300.0,
) -> dict[str, Any]:
    """Run an external deterministic wave gate against the integration worktree; fail closed on any error."""
    env = dict(os.environ)
    env.pop("SWARM_DECISION_ADMIN_TOKEN", None)
    env["SWARM_GATE_PROJECT_DIR"] = str(integration_worktree)
    env["SWARM_GATE_WORKTREE"] = str(integration_worktree)
    env["SWARM_GATE_HEAD_SHA"] = str(head_sha)
    env["SWARM_GATE_WAVE"] = str(wave)
    env["SWARM_GATE_PASSED_REQUIREMENTS"] = json.dumps(list(passed_requirements))
    rc, stdout_txt, stderr_txt, timed_out = _run_managed_subprocess(
        gate_command, cwd=integration_worktree, env=env, timeout_s=timeout_s, label=f"gate-{wave}",
    )
    parsed = _extract_last_json_object(stdout_txt)
    if timed_out:
        return {
            "promoted": False,
            "playable": False,
            "accepted": False,
            "returncode": 124,
            "reason": f"External gate timed out after {int(timeout_s)}s",
            "failure_tags": ["gate_timeout"],
            "summary": f"External gate timed out after {int(timeout_s)}s",
            "public_requirements": {},
        }
    if parsed is None:
        return {
            "promoted": False,
            "playable": False,
            "accepted": False,
            "returncode": rc,
            "reason": f"External gate produced no valid JSON report (exit {rc})",
            "failure_tags": ["gate_invalid_output"],
            "summary": (stderr_txt or stdout_txt).strip()[:300] or f"gate exit {rc}",
            "public_requirements": {},
        }

    raw_tags = parsed.get("failure_tags") if "failure_tags" in parsed else parsed.get("failureTags")
    failure_tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
    playable = bool(parsed.get("playable", parsed.get("canPromoteLastPlayable", rc == 0)))
    accepted = bool(parsed.get("accepted", parsed.get("canPromoteBestAccepted", parsed.get("promoted", False))))
    if "promoted" in parsed:
        promoted = bool(parsed["promoted"]) and rc == 0
    elif "canPromoteBestAccepted" in parsed:
        promoted = bool(parsed["canPromoteBestAccepted"]) and rc == 0
    else:
        promoted = accepted and rc == 0

    pub_reqs: dict[str, str] = {}
    raw_reqs = parsed.get("public_requirements")
    if isinstance(raw_reqs, Mapping):
        for k, v in raw_reqs.items():
            if isinstance(v, bool):
                pub_reqs[str(k)] = "passing" if v else "regressed"
            elif isinstance(v, str):
                pub_reqs[str(k)] = v
            elif isinstance(v, Mapping) and "status" in v:
                pub_reqs[str(k)] = str(v["status"])
    elif isinstance(raw_reqs, list):
        for item in raw_reqs:
            if isinstance(item, Mapping) and item.get("id"):
                st = item.get("status")
                if isinstance(st, bool):
                    pub_reqs[str(item["id"])] = "passing" if st else "regressed"
                elif st is not None:
                    pub_reqs[str(item["id"])] = str(st)

    regressed = [
        req_id for req_id in passed_requirements
        if req_id in pub_reqs and pub_reqs[req_id] not in ("passing", "retired")
    ]
    reason = str(parsed.get("reason") or "")
    if regressed:
        promoted = False
        accepted = False
        if "requirement_regression" not in failure_tags:
            failure_tags.append("requirement_regression")
        reg_msg = f"Regressed previously passing requirements: {', '.join(regressed)}"
        reason = f"{reason}; {reg_msg}" if reason else reg_msg

    summary = str(parsed.get("summary") or reason or ("gate passed" if promoted else f"gate rejected (exit {rc})"))
    return {
        "promoted": promoted,
        "playable": playable,
        "accepted": accepted,
        "returncode": rc,
        "reason": reason,
        "failure_tags": failure_tags,
        "summary": summary,
        "public_requirements": pub_reqs,
        "regressed_requirements": regressed,
    }


def _compute_board_db_bytes(db_path: Path | str | None) -> int:
    if db_path is None:
        return 0
    p = Path(db_path)
    total = 0
    for suffix in ("", "-wal", "-shm"):
        cand = Path(f"{p}{suffix}")
        if cand.is_file():
            try:
                total += cand.stat().st_size
            except OSError:
                pass
    return total


def _run_paprika_swarm_impl(
    repo_root: Path | str,
    *,
    workers: int = DEFAULT_PAPRIKA_WORKERS,
    waves: int = 2,
    start_wave: int = 1,
    backend: SandboxBackend | None = None,
    base_ref: str = "HEAD",
    integration_branch: str = "swarm/integration",
    db_path: Path | str | None = None,
    trace_path: Path | str | None = None,
    paprika_bin: str = "npx -y paprika3d",
    test_cmd: str | None = None,
    run_tests: bool = True,
    claude_model: str | None = None,
    max_turns: int = 20,
    resolver_fn: ResolverCallback | None = None,
    critic_fn: Callable[[Path, str], tuple[int, str]] | None = None,
    critic_command_override: str | None = None,
    skip_critic: bool = False,
    promote_fn: Callable[[Path, str, int], dict[str, Any]] | None = None,
    gate_command: str | None = None,
    critic_promotes_best: bool = False,
    worker_command_override: str | None = None,
    max_429_retries: int = 0,
    min_workers: int = 1,
    wave_checkpoint_dir: Path | None = None,
    control_dir: Path | None = None,
    existing_project: bool = False,
    check_contract: Path | None = None,
    stock_check: bool = False,
    review_agent_usd: float | None = None,
    harness: str = "claude",
    run_id: str | None = None,
    plateau_recovery: bool = False,
    blind_ab: bool = False,
    repeat_finding_threshold: int = 2,
    failed_fix_threshold: int = 2,
    reassess_threshold: int = 3,
    max_reassessments: int = 1,
    resumed_critique: Mapping[str, Any] | None = None,
    resumed_legacy_best: Mapping[str, Any] | None = None,
    resumed_merged: int = 0,
    resumed_state: Mapping[str, Any] | None = None,
    spend_log_path: Path | None = None,
    requirements_path: Path | None = None,
    scratchpad_path: Path | None = None,
    staged_wave1: bool = True,
    sighted_control_core: bool | None = None,
    builder_paprika_mcp: bool = False,
    wave2_mode: str = "micro",
    max_wave2_lanes: int = 3,
    max_agent_usd: float = 3.0,
    max_swarm_usd: float = 25.0,
    max_consecutive_failures: int = 3,
    watch_interval_s: float = 1.0,
    worker_timeout_s: float = 480.0,
    heavy_worker_timeout_s: float = 600.0,
    idle_timeout_s: float = 150.0,
    run_preproduction: bool = False,
    paprika_root: Path | str | None = None,
    style_skills: Sequence[str] = (),
    minutes: float | None = None,
    max_waves: int | None = None,
    target_score: float | None = None,
    plateau_waves: int = 2,
    min_wave_minutes: float = 3.5,
    cleanup: bool = True,
    extra_env: Mapping[str, str] | None = None,
    decision_admin_token: str | None = None,
    parallel_task_builder: Callable[[int], list[WorkerTask]] | None = None,
    structural_recheck: bool = False,
    structural_repair_gate: bool = False,
    structural_repair_task_builder: Callable[[int, list[dict[str, Any]]], list[WorkerTask]] | None = None,
) -> dict[str, Any]:
    """Run multi-wave Paprika Swarm: optional Stage 0 `paprika-make` pre-prod + Wave 1 parallel build + adaptive `paprika-loop` polish."""
    n_workers = validate_worker_count(workers)
    n_waves = max(1, int(waves))
    loop_mode = (minutes is not None and float(minutes) > 0) or (max_waves is not None and int(max_waves) > n_waves)
    eff_max_waves = int(max_waves) if max_waves is not None else (max(n_waves, 10) if loop_mode else n_waves)
    eff_max_waves = max(1, eff_max_waves)
    if not 1 <= start_wave <= eff_max_waves:
        raise ValueError("start_wave must be within the requested wave range")
    if not 1 <= min_workers <= MAX_PAPRIKA_WORKERS or max_429_retries < 0:
        raise ValueError("min_workers must be a valid worker count and max_429_retries must be non-negative")
    run_started_ts = time.monotonic()
    deadline_ts = (run_started_ts + float(minutes) * 60.0) if (minutes is not None and float(minutes) > 0) else None
    eff_plateau = max(1, int(plateau_waves))
    root = Path(repo_root).resolve()
    if wave_checkpoint_dir is not None and (db_path is None or integration_branch != "swarm/integration"):
        raise ValueError("Wave checkpoint export requires a board path and the swarm/integration branch")
    _ensure_paprika_helpers(root, paprika_root)
    use_control_core = False if sighted_control_core is None else bool(sighted_control_core)
    paprika_mcp_cmd = (*shlex.split(paprika_bin), "serve")
    shared_nm = root / "node_modules" if (root / "node_modules").is_dir() else None
    eff_resolver = resolver_fn if resolver_fn is not None else (build_ddmin_js_resolver() if run_tests else None)
    eff_style_skills = tuple(str(s).strip() for s in style_skills if str(s).strip())

    from swarm_coordinator.wave2_hook import decision_sandbox_env_allowlist

    worker_env = decision_sandbox_env_allowlist()
    if worker_command_override is not None:
        worker_env = (*worker_env, *PAPRIKA_ADAPTER_ENV)

    eff_backend: SandboxBackend = backend or LocalWorktreeSandbox(
        root,
        policy=SandboxPolicy(
            env_allowlist=worker_env,
            max_sandboxes=max(n_workers, DEFAULT_PAPRIKA_WORKERS),
            idle_timeout_s=int(max(10, idle_timeout_s)),
            max_agent_usd=max_agent_usd,
            max_swarm_usd=max_swarm_usd,
            max_turns_per_agent=max(max_turns, 45) if n_workers == 1 else max(max_turns, 24),
            max_consecutive_failures=max_consecutive_failures,
        ),
    )
    if backend is not None and os.environ.get("SWARM_DECISION_HOOK_TOKEN"):
        policy = getattr(eff_backend, "policy", None)
        if isinstance(policy, SandboxPolicy) and "SWARM_DECISION_HOOK_TOKEN" not in policy.env_allowlist:
            eff_backend.policy = replace(policy, env_allowlist=decision_sandbox_env_allowlist(policy.env_allowlist))
    control = RunControl(control_dir)
    control.restore((resumed_state or {}).get("receipts"))
    control.set_limits(minutes=minutes, maxWaves=eff_max_waves, targetScore=target_score, maxUsd=max_swarm_usd)

    def _apply_new_limits() -> None:
        nonlocal eff_max_waves, deadline_ts, target_score, max_swarm_usd
        changed = control.new_limits()
        if not changed:
            return
        if "minutes" in changed:
            deadline_ts = run_started_ts + float(changed["minutes"]) * 60.0
        eff_max_waves = int(changed.get("maxWaves", eff_max_waves))
        target_score = changed.get("targetScore", target_score)
        if "maxUsd" in changed:
            max_swarm_usd = float(changed["maxUsd"])
            eff_backend.policy = replace(eff_backend.policy, max_swarm_usd=max_swarm_usd)
            if db_path is not None and Path(db_path).is_file():
                # The board pauses every worker at the cap, and stays paused until told otherwise.
                board = DeterministicBoard(db_path=Path(db_path))
                try:
                    if board.get_guardrail_status()["swarm_paused"] and _current_total_spend_usd() < max_swarm_usd:
                        board.resume_agent("*")
                finally:
                    board.close()
        control.set_limits(**{**control.limits, **changed})

    def _person_is_waiting() -> bool:
        if control.directory is None:
            return False
        brief = root / "BRIEF.md"
        edited = brief.is_file() and _diff_brief_lines(last_brief_text, brief.read_text(encoding="utf-8", errors="replace"))
        return bool(edited or control.unread())

    eff_test_cmd = test_cmd if test_cmd is not None else build_paprika_test_cmd(paprika_bin=paprika_bin)
    active_lane_ids = (
        [l.lane_id for l in PAPRIKA_LANES[:DEFAULT_PAPRIKA_WORKERS]]
        if n_workers == 1
        else [l.lane_id for l in PAPRIKA_LANES[:n_workers]]
    )

    eff_spend_log = Path(spend_log_path) if spend_log_path is not None else None
    cumulative_critic_usd = float(resumed_state.get("critic_spend_usd") or 0.0) if isinstance(resumed_state, Mapping) else 0.0
    prev_board_worker_usd = (
        float(resumed_state.get("worker_spend_usd") or 0.0)
        if (isinstance(resumed_state, Mapping) and resumed_merged > 0)
        else 0.0
    )
    tracked_worker_usd = 0.0
    tracked_critic_usd = 0.0
    if eff_spend_log is not None:
        _prior_spend = sum_spend_events(eff_spend_log)
        tracked_worker_usd = float(_prior_spend["worker_usd"])
        tracked_critic_usd = float(_prior_spend["critic_usd"])
        cumulative_critic_usd = max(cumulative_critic_usd, tracked_critic_usd)

    def _current_total_spend_usd() -> float:
        if eff_spend_log is not None:
            return float(sum_spend_events(eff_spend_log)["total_usd"])
        return tracked_worker_usd + tracked_critic_usd

    def _budget_exceeded() -> bool:
        return max_swarm_usd is not None and (float(max_swarm_usd) <= 0.0 or _current_total_spend_usd() >= float(max_swarm_usd))

    def _wall_budget_exceeded(*, wave_start: bool = False) -> bool:
        if deadline_ts is None:
            return False
        rem_s = deadline_ts - time.monotonic()
        if wave_start:
            return rem_s < max(0.5, float(min_wave_minutes)) * 60.0
        return rem_s <= 0.0

    def _next_attempt_seq(wave_num: int, *, kind_filter: str | None = None) -> int:
        if eff_spend_log is None:
            return 0
        existing = [
            int(ev.get("attempt") or 0)
            for ev in read_spend_events(eff_spend_log)
            if int(ev.get("wave") or 0) == wave_num
            and (kind_filter is None or str(ev.get("kind") or "") == kind_filter)
        ]
        return max(existing, default=0)

    def _record_board_spend(stage_result: Mapping[str, Any], *, wave_num: int, attempt_num: int, kind: str, merged_delta: int = 0) -> float:
        nonlocal prev_board_worker_usd, tracked_worker_usd
        cur_board_usd = float((stage_result.get("guardrails") or {}).get("swarm_spent_usd") or 0.0)
        delta_usd = cur_board_usd if cur_board_usd < prev_board_worker_usd else (cur_board_usd - prev_board_worker_usd)
        prev_board_worker_usd = cur_board_usd
        tracked_worker_usd += delta_usd
        if eff_spend_log is not None:
            att_status = "cancelled" if _CANCEL_EVENT.is_set() else ("failed" if stage_result.get("workers_failed") else "ok")
            append_spend_event(
                eff_spend_log,
                wave=wave_num,
                attempt=attempt_num,
                kind=kind,
                cost_usd=delta_usd,
                merged=merged_delta,
                status=att_status,
                note=f"workers_ok={stage_result.get('workers_ok', 0)} workers_failed={stage_result.get('workers_failed', 0)}",
            )
        return delta_usd

    board_backend, decision_url = _validate_decision_backend_config()
    decision_hook_token = os.environ.get("SWARM_DECISION_HOOK_TOKEN")
    eff_decision_admin_token = decision_admin_token
    prev_decision_telemetry = _fetch_decision_telemetry(decision_url, eff_decision_admin_token)

    preprod_summary: dict[str, Any] | None = None
    eff_base_ref = base_ref
    preprod_stop_reason: str | None = None
    if start_wave == 1 and run_preproduction and not _has_paprika_make_sheets(root):
        if _CANCEL_EVENT.is_set():
            preprod_stop_reason = "cancelled"
        elif _budget_exceeded():
            preprod_stop_reason = "usd_budget_reached"
        elif _wall_budget_exceeded(wave_start=False):
            preprod_stop_reason = "wall_budget_reached"
        else:
            preprod_attempt = _next_attempt_seq(0)
            preprod_stages: list[dict[str, Any]] = []
            # Stage 0A: Parallel visual reference gathering (refs.md) + audited asset sourcing (asset_search + model_audit/model_look)
            s0a_refs = build_preprod_refs_task(
                root,
                claude_model=claude_model,
                max_turns=8,
                paprika_root=paprika_root,
                command_override=worker_command_override,
                source_ref=base_ref,
            )
            s0a_assets = build_preprod_assets_task(
                root,
                claude_model=claude_model,
                max_turns=min(max(max_turns, 12), 14),
                paprika_root=paprika_root,
                style_skills=eff_style_skills,
                command_override=worker_command_override,
                source_ref=base_ref,
            )
            s0a_backend = _PaprikaRateLimitBackend(eff_backend)
            s0a = s0a_backend.restore_outcomes(run_swarm(
                root,
                [s0a_refs, s0a_assets],
                backend=s0a_backend,
                base_ref=base_ref,
                integration_branch=integration_branch,
                db_path=db_path,
                trace_path=trace_path,
                run_tests=False,
                watch_interval_s=watch_interval_s,
                worker_timeout_s=max(worker_timeout_s, 300.0),
                install_claude_hooks=True,
                install_paprika_mcp=True,
                paprika_cmd=paprika_mcp_cmd,
                shared_node_modules=shared_nm,
                cleanup=cleanup,
                extra_env=extra_env,
            ))
            preprod_attempt += 1
            _record_board_spend(
                s0a,
                wave_num=0,
                attempt_num=preprod_attempt,
                kind="preprod",
                merged_delta=int((s0a.get("train_status") or {}).get("merged") or 0),
            )
            preprod_stages.append(s0a)
            if _CANCEL_EVENT.is_set():
                preprod_stop_reason = "cancelled"
            elif _budget_exceeded():
                preprod_stop_reason = "usd_budget_reached"
            elif _wall_budget_exceeded(wave_start=False):
                preprod_stop_reason = "wall_budget_reached"
            else:
                s0b_base = integration_branch if _git(root, "rev-parse", "--verify", integration_branch).returncode == 0 else base_ref
                # Stage 0B: Write verified sheets + real visual LOOK.png + sheet({ check: true })
                s0b_sheets = build_preprod_sheets_task(
                    root,
                    claude_model=claude_model,
                    max_turns=16,
                    paprika_root=paprika_root,
                    style_skills=eff_style_skills,
                    command_override=worker_command_override,
                    source_ref=s0b_base,
                )
                s0b_backend = _PaprikaRateLimitBackend(eff_backend)
                s0b = s0b_backend.restore_outcomes(run_swarm(
                    root,
                    [s0b_sheets],
                    backend=s0b_backend,
                    base_ref=s0b_base,
                    integration_branch=integration_branch,
                    db_path=db_path,
                    trace_path=trace_path,
                    run_tests=False,
                    watch_interval_s=watch_interval_s,
                    worker_timeout_s=max(worker_timeout_s, 300.0),
                    install_claude_hooks=True,
                    install_paprika_mcp=True,
                    paprika_cmd=paprika_mcp_cmd,
                    shared_node_modules=shared_nm,
                    cleanup=cleanup,
                    extra_env=extra_env,
                ))
                preprod_attempt += 1
                s0b_merged = max(
                    0,
                    int((s0b.get("train_status") or {}).get("merged") or 0)
                    - int((s0a.get("train_status") or {}).get("merged") or 0),
                )
                _record_board_spend(s0b, wave_num=0, attempt_num=preprod_attempt, kind="preprod", merged_delta=s0b_merged)
                preprod_stages.append(s0b)
                if _CANCEL_EVENT.is_set():
                    preprod_stop_reason = "cancelled"
                elif _budget_exceeded():
                    preprod_stop_reason = "usd_budget_reached"
                elif _wall_budget_exceeded(wave_start=False):
                    preprod_stop_reason = "wall_budget_reached"
            preprod_summary = _merge_stage_summaries(preprod_stages)
            if _git(root, "rev-parse", "--verify", integration_branch).returncode == 0:
                _sync_asset_manifest_on_branch(root, integration_branch)
                eff_base_ref = integration_branch

    wave_reports: list[dict[str, Any]] = []
    last_critique = dict(resumed_critique) if resumed_critique is not None else None
    critique_items = last_critique.get("lane_tasks") if last_critique is not None else None
    last_coach_score: float | None = None
    best_critique: dict[str, Any] | None = None
    prev_critic_shot: Path | None = None
    best_critic_shot: Path | None = None
    prev_decision_score: float | None = None
    best_decision_score: float | None = None
    best_score = -1.0
    best_sha = ""
    promoted_wave: int | None = None
    promotion_history: list[dict[str, Any]] = []
    promotion_mode = (
        "eval_v2"
        if promote_fn is not None
        else (
            "external_gate"
            if gate_command is not None
            else ("legacy_critic" if critic_promotes_best else "coach_only")
        )
    )
    passed_public_requirements: set[str] = set()
    resumed_promotion_mode = (
        str(resumed_state.get("promotion_mode") or "") if isinstance(resumed_state, Mapping) else ""
    )
    adopt_resumed_best = (promotion_mode != "external_gate") or (resumed_promotion_mode == "external_gate")
    if isinstance(resumed_state, Mapping):
        if adopt_resumed_best and resumed_state.get("best_sha"):
            best_sha = str(resumed_state["best_sha"])
            if resumed_state.get("promoted_wave") is not None:
                promoted_wave = int(resumed_state["promoted_wave"])
            _git(root, "tag", "-f", "paprika-swarm/best", best_sha)
        elif promotion_mode == "external_gate" and not adopt_resumed_best:
            _git(root, "tag", "-d", "paprika-swarm/best")
        if isinstance(resumed_state.get("best_critique"), Mapping):
            best_critique = dict(resumed_state["best_critique"])
        if isinstance(resumed_state.get("promotion_history"), list):
            promotion_history = [dict(p) for p in resumed_state["promotion_history"] if isinstance(p, Mapping)]
        if adopt_resumed_best and isinstance(resumed_state.get("passed_public_requirements"), list):
            passed_public_requirements.update(str(r) for r in resumed_state["passed_public_requirements"])
    if promotion_mode == "legacy_critic" and resumed_legacy_best is not None:
        best_score = float(resumed_legacy_best["score"])
        best_sha = str(resumed_legacy_best["sha"])
        promoted_wave = int(resumed_legacy_best["wave"])
        if best_critique is None:
            best_critique = last_critique
        _git(root, "tag", "-f", "paprika-swarm/best", best_sha)
    stale_waves = int(resumed_state.get("stale_waves") or 0) if isinstance(resumed_state, Mapping) else 0
    stop_reason = preprod_stop_reason or "completed_waves"
    last_brief_text = (root / "BRIEF.md").read_text(encoding="utf-8", errors="replace") if (root / "BRIEF.md").is_file() else ""

    eff_run_id = recovery.sanitize_run_id(run_id or (resumed_state.get("run_id") if isinstance(resumed_state, Mapping) else None))
    eff_experiments_path = root / "paprika-swarm" / "EXPERIMENTS.json"
    ledger = recovery.ExperimentLedger.load(eff_experiments_path, eff_run_id)
    applied_dynamic_owner_this_wave = False
    wave_targeted_findings: list[str] = []
    pending_pivot_assignments: list[Any] = []
    fresh_diagnosed_findings: set[str] = set()
    eff_requirements_path = Path(requirements_path) if requirements_path is not None else (root / "paprika-swarm" / "requirements.json")
    eff_scratchpad_path = Path(scratchpad_path) if scratchpad_path is not None else (root / "paprika-swarm" / "SCRATCHPAD.md")
    requirements_ledger = load_requirements_ledger(eff_requirements_path)
    if not requirements_ledger:
        requirements_ledger = seed_public_requirements(root, active_lane_ids)
    for _req in requirements_ledger:
        if promotion_mode == "external_gate" and isinstance(resumed_state, Mapping) and not adopt_resumed_best:
            # Resumed from a non-external-gate checkpoint: require the external gate to verify passing items.
            if _req.get("status") == "passing":
                _req["status"] = "pending"
        elif _req.get("status") == "passing":
            if promotion_mode != "external_gate" or not isinstance(resumed_state, Mapping):
                passed_public_requirements.add(str(_req["id"]))
            elif str(_req["id"]) not in passed_public_requirements:
                _req["status"] = "pending"
        elif str(_req["id"]) in passed_public_requirements and _req.get("status") == "pending":
            _req["status"] = "passing"
    dead_ends: list[str] = []
    if eff_scratchpad_path.is_file():
        _in_dead = False
        for _ln in eff_scratchpad_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if _ln.strip().startswith("## Dead Ends"):
                _in_dead = True
                continue
            if _in_dead and _ln.strip().startswith("## "):
                _in_dead = False
                continue
            if _in_dead and _ln.strip().startswith("- ") and "(none)" not in _ln:
                dead_ends.append(_ln.strip()[2:].strip())
    save_requirements_ledger(eff_requirements_path, requirements_ledger)
    scratchpad_text = render_scratchpad(
        wave=max(0, start_wave - 1),
        best_sha=best_sha,
        requirements=requirements_ledger,
        dead_ends=dead_ends,
        critique=last_critique,
    )
    write_scratchpad(eff_scratchpad_path, scratchpad_text)

    wave_attempt_seq = 0
    track_decision_wave = bool(
        decision_url
        and (
            (promotion_mode == "legacy_critic" and not skip_critic)
            or promotion_mode == "external_gate"
        )
    )

    wave_concurrency = n_workers
    wave_retries = 0
    previous_merged = (
        int(preprod_summary["train_status"].get("merged") or 0)
        if preprod_summary is not None else resumed_merged
    )

    def run_wave(repo, tasks, **kwargs):
        nonlocal wave_concurrency, wave_retries, wave_branch, prev_board_worker_usd, tracked_worker_usd, stop_reason, wave_attempt_seq
        if track_decision_wave and tasks:
            wave_branch = wave_branch or f"paprika-{wave_idx}-{uuid4().hex}"
            record_wave_boundary(repo, db_path, wave_branch, "decision_wave_workers",
                                 agents=[f"critic-{wave_idx}", *(task.agent_id for task in tasks)])
        if decision_url:
            kwargs["decision_url"] = decision_url
            if decision_hook_token:
                extra_env = dict(kwargs.get("extra_env") or {})
                extra_env.setdefault("SWARM_DECISION_HOOK_TOKEN", decision_hook_token)
                kwargs["extra_env"] = extra_env
            if wave_idx > 1:
                from swarm_coordinator.wave2_hook import (
                    compile_worker_context,
                    decision_hook_token as resolve_decision_token,
                )

                context_url = urljoin(decision_url, "/compile-context")
                head = _git(repo, "rev-parse", "--verify", f"{integration_branch}^{{commit}}").stdout.strip()
                token = resolve_decision_token(decision_hook_token)

                def compile_task(task):
                    if not task.task:
                        return task
                    suffix = compile_worker_context(context_url, agent=task.agent_id, task=task.task,
                                                    paths=task.paths, head_sha=head, token=token)
                    return replace(task, task=task.task + suffix)

                with ThreadPoolExecutor(max_workers=8) as executor:
                    tasks = list(executor.map(compile_task, tasks))
        if not tasks:
            return run_swarm(repo, tasks, **kwargs)
        nonlocal applied_dynamic_owner_this_wave, wave_targeted_findings, pending_pivot_assignments
        if (
            plateau_recovery
            and wave_idx > 1
            and not applied_dynamic_owner_this_wave
            and not any("-repair-" in t.agent_id for t in tasks)
        ):
            applied_dynamic_owner_this_wave = True
            _dyn_cmd = worker_command_override or build_claude_worker_command(
                model=claude_model, max_turns=max_turns, effort="medium",
                strict_mcp=True, setting_sources="project,local", no_session_persistence=True,
            )
            ordinary = tasks
            tasks, _targeted = recovery.apply_dynamic_ownership(
                root,
                integration_branch,
                ledger,
                tasks,
                wave_idx=wave_idx,
                repeat_threshold=repeat_finding_threshold,
                worker_cmd=_dyn_cmd,
                timeout_s=worker_timeout_s,
                pivot_assignments=pending_pivot_assignments,
            )
            pending_pivot_assignments = []
            if len(ordinary) == 1 and ordinary[0].agent_id == f"w{wave_idx}-inline":
                tasks = [next((t for t in tasks if tuple(t.paths) == ("index.html",)), ordinary[0])]
                _targeted = [fid for fid in _targeted if tasks[0].agent_id == f"w{wave_idx}-owner-{fid.lower()}"]
            wave_targeted_findings = list(_targeted)
        if wave_idx == first_build and first_build > 1:
            tasks = [replace(t, agent_id=t.agent_id.replace("w1-", f"w{wave_idx}-", 1),
                             branch=t.branch.replace("w1-", f"w{wave_idx}-", 1) if t.branch else None)
                     if t.agent_id.startswith("w1-") else t for t in tasks]
        if control.note():
            # A repair is one small fix. Given the person's request too, it would do that instead.
            tasks = [
                replace(task, task=control.note() + task.task) if task.task and "-repair-" not in task.agent_id else task
                for task in tasks
            ]
        execution_backend = kwargs["backend"]
        attempts = []
        pending = tasks
        local_attempt = 0
        while True:
            if _CANCEL_EVENT.is_set() or _budget_exceeded() or _wall_budget_exceeded(wave_start=False):
                if not _CANCEL_EVENT.is_set():
                    if _budget_exceeded():
                        stop_reason = "usd_budget_reached"
                    elif _wall_budget_exceeded(wave_start=False):
                        stop_reason = "wall_budget_reached"
                return _combine_worker_attempts(attempts) if attempts else {
                    "worker_results": [], "workers_total": 0, "workers_ok": 0, "workers_failed": 0, "workers_paused": 0,
                    "train_status": {"merged": previous_merged, "failed": 0}, "guardrails": {"swarm_spent_usd": prev_board_worker_usd},
                    "wall_s": 0.0, "final_drain_count": 0,
                }
            local_attempt += 1
            wave_attempt_seq += 1
            if max_429_retries:
                kwargs["max_concurrency"] = min(wave_concurrency, len(pending))
            rate_limit_backend = _PaprikaRateLimitBackend(execution_backend, harness=harness)
            if control.note():
                recipients = {t.agent_id for t in pending if t.task.startswith(control.note())
                              and "-repair-" not in t.agent_id and not t.agent_id.endswith("-tests-perf")}
                rate_limit_backend.on_dispatch = lambda aid: control.delivered(wave_idx) if aid in recipients else None
            result = rate_limit_backend.restore_outcomes(run_swarm(repo, pending, **{
                **kwargs, "backend": rate_limit_backend,
                "may_recover": lambda: not (_CANCEL_EVENT.is_set() or _budget_exceeded() or _wall_budget_exceeded()),
            }))
            attempts.append(result)
            for _wr in (result.get("worker_results") or ()):
                _aid = str(_wr.get("agent_id") or "")
                _inv_kind = "event_repair" if "-repair-event" in _aid else ("retry" if local_attempt > 1 else "worker")
                ledger.record_invocation(
                    wave=wave_idx,
                    agent_id=_aid,
                    kind=_inv_kind,
                    wall_s=float(_wr.get("wall_s") or 0.0),
                    cost_usd=_wr.get("reported_cost_usd"),
                    status=str(_wr.get("status") or "ok"),
                )
            for _rep in ((result.get("rejection_repairs") or {}).get("repair_invocations") or ()):
                ledger.record_invocation(
                    wave=wave_idx,
                    agent_id=str(_rep.get("agent_id") or ""),
                    kind="rejection_repair",
                    wall_s=float(_rep.get("wall_s") or 0.0),
                    cost_usd=_rep.get("cost_usd"),
                    status=str(_rep.get("status") or "ok"),
                )
            cur_board_usd = float((result.get("guardrails") or {}).get("swarm_spent_usd") or 0.0)
            if cur_board_usd < prev_board_worker_usd:
                delta_worker_usd = cur_board_usd
            else:
                delta_worker_usd = cur_board_usd - prev_board_worker_usd
            prev_board_worker_usd = cur_board_usd
            tracked_worker_usd += delta_worker_usd
            att_merged = max(0, int((result.get("train_status") or {}).get("merged") or 0) - previous_merged)
            if eff_spend_log is not None:
                att_kind = "retry" if local_attempt > 1 else ("failed_wave" if (att_merged <= 0 or result.get("workers_failed")) else "builder")
                att_status = "cancelled" if _CANCEL_EVENT.is_set() else ("failed" if result.get("workers_failed") else "ok")
                append_spend_event(
                    eff_spend_log,
                    wave=wave_idx,
                    attempt=wave_attempt_seq,
                    kind=att_kind,
                    cost_usd=delta_worker_usd,
                    merged=att_merged,
                    status=att_status,
                    note=f"workers_ok={result.get('workers_ok', 0)} workers_failed={result.get('workers_failed', 0)}",
                )
            if _CANCEL_EVENT.is_set() or _budget_exceeded() or _wall_budget_exceeded(wave_start=False):
                if not _CANCEL_EVENT.is_set():
                    if _budget_exceeded():
                        stop_reason = "usd_budget_reached"
                    elif _wall_budget_exceeded(wave_start=False):
                        stop_reason = "wall_budget_reached"
                return _combine_worker_attempts(attempts)
            limited = {r["agent_id"] for r in result["worker_results"] if _retryable_worker_limit(r)}
            if not limited or wave_retries >= max_429_retries:
                return _combine_worker_attempts(attempts)
            if not kwargs.get("cleanup"):
                for handle in execution_backend.list_active():
                    if handle.agent_id in limited:
                        terminate_active_processes(grace_s=1.0, label=handle.agent_id, set_cancel=False)
                        execution_backend.destroy(handle)
            pending = [task for task in pending if task.agent_id in limited]
            wave_concurrency = min(wave_concurrency, max(min_workers, wave_concurrency // 2))
            delay = compute_rate_limit_backoff_s(wave_retries)
            if _CANCEL_EVENT.wait(delay):
                return _combine_worker_attempts(attempts)
            wave_retries += 1

    from swarm_coordinator import baseline
    starting_check = starting_blocker = None
    pending_build = (resumed_state or {}).get("pending_build") or {}
    first_build = int(pending_build.get("first") or 1)
    pending_brief = str(pending_build.get("brief") or "")
    existing_game = existing_project and n_workers > 1 and not run_preproduction
    for wave_idx in itertools.count(start_wave):
        _apply_new_limits()
        if wave_idx > eff_max_waves:
            break
        if wave_idx > start_wave:
            stop_reason = "completed_waves"  # a limit that stopped the last wave's workers may have been raised since
        applied_dynamic_owner_this_wave = False
        wave_targeted_findings = []
        if preprod_stop_reason is not None:
            stop_reason = preprod_stop_reason
            break
        if _CANCEL_EVENT.is_set():
            stop_reason = "cancelled"
            break
        if _budget_exceeded():
            stop_reason = "usd_budget_reached"
            break
        wave_retries = 0
        wave_attempt_seq = _next_attempt_seq(wave_idx)
        wave_branch = None
        rollback_baseline = best_sha
        if wave_idx > 1 and _wall_budget_exceeded(wave_start=True):
            stop_reason = "wall_budget_reached"
            break
        if _wall_budget_exceeded(wave_start=False):
            stop_reason = "wall_budget_reached"
            break

        brief_diff = ""
        if wave_idx > 1:
            last_brief_text, brief_diff = _sync_live_brief_edit(root, integration_branch, last_brief_text, wave_idx)
        # From here on a message reads like an edit of the brief: same strategy, same patience.
        if existing_game and wave_idx == start_wave and run_tests:
            initial_ref = integration_branch if _git(root, "rev-parse", "--verify", integration_branch).returncode == 0 else eff_base_ref
            incoming = baseline.git(root, "rev-parse", initial_ref + "^{commit}")
            saved = baseline.git(root, "ls-tree", "--name-only", incoming, "--", "game-tests.json", "game-contract.json")
            if saved or check_contract or (test_cmd and not stock_check):
                until = time.monotonic() + 300
                if deadline_ts is not None:
                    until = min(until, deadline_ts - max(30, min_wave_minutes * 60))
                starting_check = baseline.probe(root, incoming, eff_test_cmd, _run_managed_subprocess,
                                                until=until, db_path=db_path, extra_env=extra_env, shared=shared_nm)
                if baseline.git(root, "rev-parse", initial_ref + "^{commit}") != incoming:
                    starting_check["status"] = "changed"
                if starting_check["status"] != "clean":
                    starting_blocker = "Starting check " + starting_check["status"] + " at " + incoming[:12]
                    if starting_check["status"] != "reproduced" or check_contract:
                        stop_reason = "cancelled"
                        break
                    cmd = worker_command_override or build_claude_worker_command(
                        model=claude_model, max_turns=max_turns, effort="medium",
                        strict_mcp=True, setting_sources="project,local", no_session_persistence=True)
                    task = baseline.repair_task(root, starting_check, wave_idx, cmd, worker_timeout_s, parallel_task_builder)
                    if task is None:
                        starting_blocker += " (no unambiguous repair owner)"
                        stop_reason = "cancelled"
                        break
                    starting_check["owner"] = task.agent_id
                    starting_blocker += " (repair did not pass)"
                    summary = run_wave(
                        root, [task], backend=eff_backend, base_ref=incoming, integration_branch=integration_branch,
                        db_path=db_path, trace_path=trace_path, test_cmd=eff_test_cmd, run_tests=True,
                        watch_interval_s=watch_interval_s, worker_timeout_s=worker_timeout_s, install_claude_hooks=True,
                        install_paprika_mcp=True, paprika_cmd=paprika_mcp_cmd, shared_node_modules=shared_nm,
                        cleanup=cleanup, extra_env=extra_env, restricted_paths=task.paths,
                        no_commit_retries=0, max_rejection_repair_rounds=0)
                    repaired = _git(root, "rev-parse", "--verify", integration_branch).stdout.strip()
                    total = int(summary["train_status"].get("merged") or 0)
                    ok = bool(repaired and repaired != incoming and total > previous_merged
                              and baseline.within_scope(root, incoming, repaired, task.paths))
                    if repaired and repaired != incoming and not ok:
                        if not _reset_integration_branch(root, integration_branch, incoming):
                            stop_reason = "rollback_failed"
                        elif db_path:
                            board = DeterministicBoard(db_path=Path(db_path))
                            try:
                                board.set_integration_meta(integration_branch, incoming)
                            finally:
                                board.close()
                    wave_reports.append(dict(wave=wave_idx, strategy="starting_repair", swarm=summary,
                                             critique=None, promotion=None, merged=int(ok), rolled_back=False))
                    control.save_wave(wave_idx, critique=None, merged=int(ok), stale_waves=stale_waves,
                                      promoted_wave=promoted_wave, outcomes=contributions(summary))
                    if not ok:
                        if stop_reason == "completed_waves":
                            stop_reason = "cancelled"
                        break
                    starting_check.update(status="repaired", repaired_sha=repaired)
                    starting_blocker = None
                    previous_merged = total
                    eff_base_ref = integration_branch
                    pending_brief = brief_diff
                    first_build = wave_idx + 1 if wave_idx == 1 else first_build
                    ledger.save()
                    if wave_checkpoint_dir is not None and db_path:
                        export_wave(root, wave_checkpoint_dir, Path(db_path), wave_idx, last_critique,
                                    float(summary["guardrails"].get("swarm_spent_usd") or 0), total,
                                    best_sha=best_sha or None, promoted_wave=promoted_wave,
                                    promotion_mode=promotion_mode, best_critique=best_critique,
                                    legacy_best=dict(score=best_score, sha=best_sha, wave=promoted_wave) if best_sha else None,
                                    stale_waves=stale_waves, promotion_history=promotion_history,
                                    passed_public_requirements=sorted(passed_public_requirements),
                                    critic_spend_usd=cumulative_critic_usd, requirements_path=eff_requirements_path,
                                    scratchpad_path=eff_scratchpad_path, spend_log_path=eff_spend_log,
                                    experiments_path=eff_experiments_path, run_id=eff_run_id,
                                    pending_build=dict(first=first_build, brief=pending_brief), receipts=control.receipts())
                    continue
        brief_diff = control.prepare("\n".join(filter(None, (pending_brief, brief_diff))))
        pending_brief = ""
        basis = review.basis(last_brief_text, control.critic_block(staged=True))
        reset_baseline = promotion_mode == "legacy_critic" and bool(
            brief_diff or (best_sha and ((best_critique or {}).get("basis") != basis
                                        or (best_critique or {}).get("review_kind") == "selective"))
        )
        if reset_baseline:
            last_critique = critique_items = prev_critic_shot = prev_decision_score = None
        if brief_diff or reset_baseline:
            stale_waves = 0

        wave_start_sha = (
            _git(root, "rev-parse", "--verify", f"{integration_branch}^{{commit}}").stdout.strip()
            or _git(root, "rev-parse", "--verify", f"{eff_base_ref}^{{commit}}").stdout.strip()
        )

        has_open_reqs = bool(_outstanding_requirements(requirements_ledger))
        strategy = "parallel" if parallel_task_builder is not None else _choose_wave_strategy(
            1 if wave_idx == first_build else wave_idx,
            wave2_mode=wave2_mode,
            last_critique=last_critique,
            brief_changed=bool(brief_diff),
            n_workers=n_workers,
            staged_wave1=staged_wave1,
            loop_mode=loop_mode,
            requirements=requirements_ledger,
            active_lanes=active_lane_ids,
        )

        if existing_game and parallel_task_builder is None and baseline.inline_game(root, wave_start_sha):
            strategy = "inline"

        if strategy == "staged_wave1":
            # Stage 1A: Sighted CPU Control Core (with local paprika3d MCP + fx.js/geo.js) for live runs,
            # or fast MCP-free contract architect when sighted_control_core=False.
            pre_sha = _git(root, "rev-parse", "--verify", integration_branch).stdout.strip() or _git(root, "rev-parse", eff_base_ref).stdout.strip()
            s1a_stages: list[dict[str, Any]] = []
            for attempt in (1, 2):
                if use_control_core:
                    stage1a_task = build_control_core_task(
                        root,
                        claude_model=claude_model,
                        max_turns=max(max_turns, 18),
                        attempt=attempt,
                        command_override=worker_command_override,
                    )
                    s1a_timeout = max(heavy_worker_timeout_s, 420.0)
                    s1a_mcp = True
                else:
                    stage1a_task = build_contract_task(
                        root,
                        claude_model=claude_model,
                        max_turns=min(max_turns, 8),
                        attempt=attempt,
                        command_override=worker_command_override,
                        source_ref=eff_base_ref if attempt == 1 else integration_branch,
                    )
                    s1a_timeout = min(worker_timeout_s, 180.0)
                    s1a_mcp = False
                s1a = run_wave(
                    root,
                    [stage1a_task],
                    backend=eff_backend,
                    base_ref=eff_base_ref if attempt == 1 else integration_branch,
                    integration_branch=integration_branch,
                    db_path=db_path,
                    trace_path=trace_path,
                    test_cmd=eff_test_cmd,
                    run_tests=run_tests,
                    resolver_fn=eff_resolver,
                    watch_interval_s=watch_interval_s,
                    worker_timeout_s=s1a_timeout,
                    install_claude_hooks=True,
                    install_paprika_mcp=s1a_mcp,
                    paprika_cmd=paprika_mcp_cmd,
                    shared_node_modules=shared_nm,
                    cleanup=cleanup,
                    extra_env=extra_env,
                )
                s1a_stages.append(s1a)
                post_sha = _git(root, "rev-parse", "--verify", integration_branch).stdout.strip()
                if post_sha and post_sha != pre_sha:
                    break

            # Stage 1B: Parallel GPU Specialist Cores run off Stage 1A's coherent foundation.
            # When Sighted Control Core succeeded, fan out on the remaining enrichment lanes (entities-ai,
            # gameplay-loop, hud-menus, audio-juice, etc.) instead of overwriting the visually-verified core.
            # Only exclude core lanes whose actual module file grew beyond stub (>= 35 lines) on integration
            landed_core_lanes: list[str] = []
            if use_control_core and post_sha and post_sha != pre_sha:
                for cl in _CONTROL_CORE_LANES:
                    show_p = _git(root, "show", f"{integration_branch}:src/modules/{cl}.js")
                    if show_p.returncode == 0 and len(show_p.stdout.splitlines()) >= 35:
                        landed_core_lanes.append(cl)
            core_landed = bool(landed_core_lanes)
            stage_b_excluded = (*_POST_MERGE_LANES, *landed_core_lanes) if core_landed else tuple(_POST_MERGE_LANES)
            stage_b_tasks = build_paprika_tasks(
                root,
                workers=n_workers,
                wave=1,
                requirements=requirements_ledger,
                scratchpad_text=scratchpad_text,
                claude_model=claude_model,
                max_turns=max_turns,
                command_override=worker_command_override,
                exclude_lanes=stage_b_excluded,
                heavy_timeout_s=heavy_worker_timeout_s,
                light_timeout_s=worker_timeout_s,
                source_ref=integration_branch,
                builder_paprika_mcp=builder_paprika_mcp,
                paprika_root=paprika_root,
                style_skills=eff_style_skills,
                stage_note=(
                    "Stage 1A (`w1-control-core`) ALREADY built and visually verified `src/state.js`, `src/modules/lighting-look.js`, "
                    "`src/modules/world-terrain.js`, and `src/modules/player-controls.js` in Chrome! "
                    "Read those live files and build rich, cohesive content in YOUR lane that plugs directly into their live `state`, `ctx.shared`, `ctx.world`, `ctx.resolveAsset()`, and `../fx.js` (`sfx`, `burst`, `trail`, `shake`, `tex`)! "
                    "Do NOT boot Chrome yourself (the serialized Merge Train verifies your commit in ~2s)."
                    if core_landed
                    else "Stage 1A (`w1-contract`) ALREADY authored `WORLD_BOUNDS`, `CAMERA_SPEC`, `SIGHTLINE_CORRIDOR`, `LAYER_Y`, `PALETTE`, "
                    "and `CONTRACT` in `src/state.js`. Import/follow those exact `ctx.shared` keys, `emitEvent` tags, "
                    "landmark coordinates, sightline clearance, and `LAYER_Y` heights so all parallel modules plug together seamlessly. "
                    "Do NOT boot Chrome yourself (the serialized Merge Train verifies your commit with headless Chrome)."
                ),
            )
            s1b = run_wave(
                root,
                stage_b_tasks,
                backend=eff_backend,
                base_ref=integration_branch,
                integration_branch=integration_branch,
                db_path=db_path,
                trace_path=trace_path,
                test_cmd=eff_test_cmd,
                run_tests=run_tests,
                resolver_fn=eff_resolver,
                watch_interval_s=watch_interval_s,
                worker_timeout_s=worker_timeout_s,
                install_claude_hooks=True,
                install_paprika_mcp=builder_paprika_mcp,
                paprika_cmd=paprika_mcp_cmd,
                shared_node_modules=shared_nm,
                cleanup=cleanup,
                extra_env=extra_env,
            )
            stages = [*s1a_stages, s1b]
            # Stage 1C: Post-merge tests-perf (if tests-perf is in the active lane slice) — fast CLI-only check (no slow MCP boot)
            if "tests-perf" in active_lane_ids:
                s1c_task = build_tests_perf_task(
                    root,
                    wave=1,
                    claude_model=claude_model,
                    max_turns=min(max_turns, 8),
                    paprika_bin=paprika_bin,
                    command_override=worker_command_override,
                    source_ref=integration_branch,
                )
                s1c = run_wave(
                    root,
                    [s1c_task],
                    backend=eff_backend,
                    base_ref=integration_branch,
                    integration_branch=integration_branch,
                    db_path=db_path,
                    trace_path=trace_path,
                    test_cmd=eff_test_cmd,
                    run_tests=run_tests,
                    resolver_fn=eff_resolver,
                    watch_interval_s=watch_interval_s,
                    worker_timeout_s=worker_timeout_s,
                    install_claude_hooks=True,
                    install_paprika_mcp=False,
                    shared_node_modules=shared_nm,
                    cleanup=cleanup,
                    extra_env=extra_env,
                )
                stages.append(s1c)
            w_summary = _merge_stage_summaries(stages)
        elif wave_idx > 1 and strategy == "micro" and n_workers > 1:
            selected_lanes = select_micro_surgeon_lanes(
                last_critique, active_lane_ids, max_lanes=max_wave2_lanes, requirements=requirements_ledger,
            )
            if not selected_lanes and (has_open_reqs or brief_diff):
                selected_lanes = list(_requirements_by_lane(requirements_ledger, active_lane_ids).keys())[:max_wave2_lanes]
                if not selected_lanes:
                    selected_lanes = list(active_lane_ids[:max_wave2_lanes])
            if not selected_lanes:
                break
            w2_visual_mcp = builder_paprika_mcp or (
                (worker_command_override is None)
                and any(ln in ("lighting-look", "world-terrain", "player-controls") for ln in selected_lanes)
            )
            tasks = build_wave2_micro_tasks(
                root,
                wave=wave_idx,
                selected_lanes=selected_lanes,
                critique=last_critique,
                requirements=requirements_ledger,
                scratchpad_text=scratchpad_text,
                claude_model=claude_model,
                max_turns=min(max_turns, 12),
                command_override=worker_command_override,
                heavy_timeout_s=min(heavy_worker_timeout_s, 360.0),
                light_timeout_s=min(max(worker_timeout_s, 240.0), 300.0),
                source_ref=integration_branch,
                use_paprika_mcp=w2_visual_mcp,
            )
            if not tasks:
                break
            w_summary = run_wave(
                root,
                tasks,
                backend=eff_backend,
                base_ref=integration_branch,
                integration_branch=integration_branch,
                db_path=db_path,
                trace_path=trace_path,
                test_cmd=eff_test_cmd,
                run_tests=run_tests,
                resolver_fn=eff_resolver,
                watch_interval_s=watch_interval_s,
                worker_timeout_s=min(max(worker_timeout_s, 240.0), 360.0),
                install_claude_hooks=True,
                install_paprika_mcp=w2_visual_mcp,
                paprika_cmd=paprika_mcp_cmd,
                shared_node_modules=shared_nm,
                cleanup=cleanup,
                extra_env=extra_env,
            )
            w_summary["net_worker_s"] = round(
                sum(float(r.get("wall_s") or 0.0) for r in (w_summary.get("worker_results") or ())), 3
            )
            w_summary["selected_lanes"] = selected_lanes
        elif wave_idx > 1 and strategy == "split" and n_workers > 1:
            if (
                not has_open_reqs
                and not brief_diff
                and last_critique is not None
                and not last_critique.get("comparison_pending")
                and not (last_critique.get("glitches") or last_critique.get("lane_tasks"))
                and float(last_critique.get("score") or 0.0) >= 7.0
            ):
                break
            w2_stages: list[dict[str, Any]] = []
            # Step 2A: up to 2 parallel zero-MCP gameplay/AI/HUD micro-surgeons (disjoint from visual core lanes)
            gameplay_pool = [
                lid for lid in active_lane_ids if lid in ("player-controls", "entities-ai", "gameplay-loop", "hud-menus", "audio-juice")
            ]
            micro_lanes = select_micro_surgeon_lanes(
                last_critique, gameplay_pool, max_lanes=min(2, max_wave2_lanes), requirements=requirements_ledger,
            )
            if micro_lanes:
                micro_tasks = build_wave2_micro_tasks(
                    root,
                    wave=wave_idx,
                    selected_lanes=micro_lanes,
                    critique=last_critique,
                    requirements=requirements_ledger,
                    scratchpad_text=scratchpad_text,
                    claude_model=claude_model,
                    max_turns=min(max_turns, 10),
                    command_override=worker_command_override,
                    heavy_timeout_s=min(heavy_worker_timeout_s, 240.0),
                    light_timeout_s=min(max(worker_timeout_s, 180.0), 240.0),
                    source_ref=integration_branch,
                    use_paprika_mcp=False,
                )
                if micro_tasks:
                    s2a = run_wave(
                        root,
                        micro_tasks,
                        backend=eff_backend,
                        base_ref=integration_branch,
                        integration_branch=integration_branch,
                        db_path=db_path,
                        trace_path=trace_path,
                        test_cmd=eff_test_cmd,
                        run_tests=run_tests,
                        resolver_fn=eff_resolver,
                        watch_interval_s=watch_interval_s,
                        worker_timeout_s=min(max(worker_timeout_s, 180.0), 240.0),
                        install_claude_hooks=True,
                        install_paprika_mcp=False,
                        paprika_cmd=paprika_mcp_cmd,
                        shared_node_modules=shared_nm,
                        cleanup=cleanup,
                        extra_env=extra_env,
                    )
                    w2_stages.append(s2a)
            # Step 2B: Chrome-sighted Visual Director Surgeon focused 100% on framing, lighting, materials, and shaders
            surgeon_task = build_visual_surgeon_task(
                root,
                wave=wave_idx,
                critique=last_critique,
                requirements=requirements_ledger,
                scratchpad_text=scratchpad_text,
                workers=n_workers,
                claude_model=claude_model,
                max_turns=min(max_turns, 18),
                paprika_bin=paprika_bin,
                command_override=worker_command_override,
                source_ref=integration_branch,
                paprika_root=paprika_root,
                style_skills=eff_style_skills,
                timeout_s=max(heavy_worker_timeout_s, 480.0),
            )
            s2b = run_wave(
                root,
                [surgeon_task],
                backend=eff_backend,
                base_ref=integration_branch,
                integration_branch=integration_branch,
                db_path=db_path,
                trace_path=trace_path,
                test_cmd=eff_test_cmd,
                run_tests=run_tests,
                resolver_fn=eff_resolver,
                watch_interval_s=watch_interval_s,
                worker_timeout_s=max(heavy_worker_timeout_s, 480.0),
                install_claude_hooks=True,
                install_paprika_mcp=True,
                paprika_cmd=paprika_mcp_cmd,
                shared_node_modules=shared_nm,
                cleanup=cleanup,
                extra_env=extra_env,
            )
            w2_stages.append(s2b)
            w_summary = _merge_stage_summaries(w2_stages)
            w_summary["selected_lanes"] = micro_lanes
        elif wave_idx > 1 and strategy == "surgeon" and n_workers > 1:
            if (
                not has_open_reqs
                and last_critique is not None
                and last_critique.get('score') is not None
                and not last_critique.get('comparison_pending')
                and not brief_diff
                and not (last_critique.get("glitches") or last_critique.get("lane_tasks"))
            ):
                stop_reason = "no_remaining_glitches"
                break
            surgeon_task = build_visual_surgeon_task(
                root,
                wave=wave_idx,
                critique=last_critique,
                requirements=requirements_ledger,
                scratchpad_text=scratchpad_text,
                workers=n_workers,
                claude_model=claude_model,
                max_turns=max(min(max_turns, 22), 20),
                paprika_bin=paprika_bin,
                command_override=worker_command_override,
                source_ref=integration_branch,
                paprika_root=paprika_root,
                style_skills=eff_style_skills,
                loop_polish=loop_mode or wave_idx >= 3,
                timeout_s=max(heavy_worker_timeout_s, 480.0),
            )
            w_summary = run_wave(
                root,
                [surgeon_task],
                backend=eff_backend,
                base_ref=integration_branch,
                integration_branch=integration_branch,
                db_path=db_path,
                trace_path=trace_path,
                test_cmd=eff_test_cmd,
                run_tests=run_tests,
                resolver_fn=resolver_fn,
                watch_interval_s=watch_interval_s,
                worker_timeout_s=max(heavy_worker_timeout_s, 480.0),
                install_claude_hooks=True,
                install_paprika_mcp=True,
                paprika_cmd=paprika_mcp_cmd,
                shared_node_modules=shared_nm,
                cleanup=cleanup,
                extra_env=extra_env,
            )
            w_summary["net_worker_s"] = round(
                sum(float(r.get("wall_s") or 0.0) for r in (w_summary.get("worker_results") or ())), 3
            )
        else:
            if strategy == "inline":
                aid = f"w{wave_idx}-inline"
                cmd = worker_command_override or build_claude_worker_command(
                    model=claude_model, max_turns=max_turns, effort="medium",
                    strict_mcp=True, setting_sources="project,local", no_session_persistence=True)
                tasks = [WorkerTask(agent_id=aid, branch="swarm/"+aid, paths=("index.html",), command=cmd,
                                    task="Improve the existing game in index.html only. Read BRIEF.md if present. "
                                         "Keep its inline structure. Play at normal zoom and verify the requested change. "
                                         "Preserve saved checks and previous improvements. Review findings: "
                                         + str(critique_items or [])[:3000])]
            else:
                tasks = parallel_task_builder(wave_idx) if parallel_task_builder is not None else build_paprika_tasks(
                root,
                workers=n_workers,
                wave=wave_idx,
                critique_items=critique_items,
                requirements=requirements_ledger,
                scratchpad_text=scratchpad_text,
                claude_model=claude_model,
                max_turns=max_turns,
                command_override=worker_command_override,
                source_ref=eff_base_ref if wave_idx == 1 else integration_branch,
                paprika_root=paprika_root,
                style_skills=eff_style_skills,
            )
            if not tasks:
                break

            use_mcp = True if (n_workers == 1 or (wave_idx == 1 and not staged_wave1)) else builder_paprika_mcp
            repair_watcher: StructuralRepairWatcher | None = None
            if strategy != "inline" and structural_recheck and db_path is not None:
                repair_watcher = StructuralRepairWatcher(
                    root, db_path, base_sha=wave_start_sha, poll_interval_s=watch_interval_s,
                )
                repair_watcher.start()
            try:
                w_summary = run_wave(
                    root,
                    tasks,
                    backend=eff_backend,
                    base_ref=eff_base_ref if wave_idx == 1 else integration_branch,
                    integration_branch=integration_branch,
                    db_path=db_path,
                    trace_path=trace_path,
                    test_cmd=eff_test_cmd,
                    run_tests=run_tests,
                    resolver_fn=resolver_fn,
                    watch_interval_s=watch_interval_s,
                    worker_timeout_s=worker_timeout_s,
                    install_claude_hooks=True,
                    install_paprika_mcp=use_mcp or strategy == "inline",
                    restricted_paths=("index.html",) if strategy == "inline" else None,
                    cleanup=cleanup,
                    extra_env=extra_env,
                )
            finally:
                if repair_watcher is not None:
                    repair_watcher.stop()
            w_summary["net_worker_s"] = round(
                sum(float(r.get("wall_s") or 0.0) for r in (w_summary.get("worker_results") or ())), 3
            )

        if _CANCEL_EVENT.is_set():
            stop_reason = "cancelled"
            wave_reports.append({
                "wave": wave_idx,
                "strategy": strategy,
                "swarm": w_summary,
                "critique": None,
                "promotion": None,
                "merged": max(0, int((w_summary.get("train_status") or {}).get("merged") or 0) - previous_merged),
                "rate_limit": {"retries": wave_retries, "concurrency": wave_concurrency},
                "cancelled": True,
            })
            break

        unmatched_events: list[dict[str, str]] = []
        if structural_recheck:
            game_head = _git(root, "rev-parse", "--verify", f"{integration_branch}^{{commit}}").stdout.strip()
            unmatched_events = event_contract.new_unmatched_listeners(root, wave_start_sha, game_head)
            if unmatched_events and not _budget_exceeded() and not _wall_budget_exceeded():
                event_summary = run_wave(
                    root,
                    event_contract.build_event_repair_tasks(
                        wave_idx, unmatched_events, event_contract.emitted_events(root, game_head),
                        command=worker_command_override or build_claude_worker_command(
                            model=claude_model, max_turns=max(1, min(max_turns, 8)), effort="low",
                            strict_mcp=True, setting_sources="project,local", no_session_persistence=True,
                        ),
                    ),
                    backend=eff_backend,
                    base_ref=integration_branch,
                    integration_branch=integration_branch,
                    db_path=db_path,
                    trace_path=trace_path,
                    test_cmd=eff_test_cmd,
                    run_tests=run_tests,
                    resolver_fn=resolver_fn,
                    watch_interval_s=watch_interval_s,
                    install_claude_hooks=True,
                    install_paprika_mcp=False,
                    cleanup=cleanup,
                    extra_env=extra_env,
                    no_commit_retries=0,
                )
                if event_summary.get("train_status"):
                    w_summary["train_status"] = event_summary["train_status"]
                game_head = _git(root, "rev-parse", "--verify", f"{integration_branch}^{{commit}}").stdout.strip()
                w_summary["event_repairs"] = {"found": unmatched_events}
                unmatched_events = event_contract.new_unmatched_listeners(root, wave_start_sha, game_head)
                w_summary["event_repairs"]["left"] = unmatched_events

        structural_mismatches: list[dict[str, Any]] = []
        structural_repairs: list[dict[str, Any]] = []
        structural_unresolved: list[dict[str, Any]] = []
        structural_repair_summary: dict[str, Any] | None = None
        structural_gate_blocked = False
        if structural_recheck:
            wave_head = _git(root, "rev-parse", "--verify", f"{integration_branch}^{{commit}}").stdout.strip()
            structural_mismatches = reconcile_landed_contracts(root, wave_start_sha, wave_head)
            recheck_store = StructuralRepairStore(db_path)
            try:
                recheck_state = recheck_store.get_state()
                if recheck_state["base_sha"] != wave_start_sha:
                    recheck_store.set_base(wave_start_sha)
                recheck_store.reconcile_committed_checkpoints(root, base_sha=wave_start_sha)
                recheck_store.sync_tickets(
                    wave_base=wave_start_sha,
                    trigger_seq=0,
                    result_sha=wave_head,
                    epoch=0,
                    mismatches=structural_mismatches,
                    force=True,
                )
                initial_tickets = recheck_store.list_tickets(wave_base=wave_start_sha, status=None)
            finally:
                recheck_store.close()
            if structural_repair_gate and structural_mismatches and (
                structural_repair_task_builder is not None or worker_command_override is None
            ):
                initial_mismatches = list(structural_mismatches)
                repair_tasks: list[WorkerTask] = []
                repair_merged = 0
                all_tickets = initial_tickets
                if not _budget_exceeded():
                    repair_tasks = (
                        structural_repair_task_builder(wave_idx, initial_mismatches)
                        if structural_repair_task_builder is not None
                        else build_structural_repair_tasks(
                            wave_idx,
                            initial_mismatches,
                            model=claude_model,
                            max_turns=min(max_turns, 6),
                        )
                    )
                if repair_tasks:
                    pre_repair_head = wave_head
                    allowed_repair_paths = {p for task in repair_tasks for p in task.paths}
                    before_repair_merged = int((w_summary.get("train_status") or {}).get("merged") or 0)
                    repair_summary = run_wave(
                        root,
                        repair_tasks,
                        backend=eff_backend,
                        base_ref=integration_branch,
                        integration_branch=integration_branch,
                        db_path=db_path,
                        trace_path=trace_path,
                        test_cmd=eff_test_cmd,
                        run_tests=run_tests,
                        resolver_fn=resolver_fn,
                        watch_interval_s=watch_interval_s,
                        worker_timeout_s=min(worker_timeout_s, 180.0),
                        install_claude_hooks=True,
                        install_paprika_mcp=False,
                        cleanup=cleanup,
                        extra_env=extra_env,
                    )
                    after_repair_merged = int(
                        (repair_summary.get("train_status") or {}).get("merged") or before_repair_merged
                    )
                    repair_merged = max(0, after_repair_merged - before_repair_merged)
                    if repair_summary.get("train_status"):
                        w_summary["train_status"] = repair_summary["train_status"]
                    w_summary["repair_worker_results"] = list(repair_summary.get("worker_results") or ())
                    wave_head = _git(root, "rev-parse", "--verify", f"{integration_branch}^{{commit}}").stdout.strip()
                    changed_by_repair = {
                        path
                        for path in _git(
                            root, "diff", "-z", "--name-only", pre_repair_head, wave_head,
                        ).stdout.split("\0")
                        if path
                    }
                    out_of_scope = sorted(changed_by_repair - allowed_repair_paths)
                    if out_of_scope:
                        _reset_integration_branch(root, integration_branch, pre_repair_head)
                        wave_head = pre_repair_head
                        repair_merged = 0
                        structural_mismatches = list(initial_mismatches)
                    else:
                        initial_by_caller: dict[str, list[Mapping[str, Any]]] = {}
                        for mismatch in initial_mismatches:
                            initial_by_caller.setdefault(str(mismatch["caller"]), []).append(mismatch)
                        structural_mismatches = reconcile_landed_contracts(
                            root, wave_start_sha, wave_head, repaired_callers=initial_by_caller,
                        )
                    recheck_store = StructuralRepairStore(db_path)
                    try:
                        recheck_store.reconcile_committed_checkpoints(root, base_sha=wave_start_sha)
                        recheck_store.sync_tickets(
                            wave_base=wave_start_sha,
                            trigger_seq=0,
                            result_sha=wave_head,
                            epoch=0,
                            mismatches=structural_mismatches,
                            force=True,
                        )
                        all_tickets = recheck_store.list_tickets(
                            wave_base=wave_start_sha, status=None
                        )
                    finally:
                        recheck_store.close()
                remaining_keys = {(m["caller"], m["provider"], m["symbol"]) for m in structural_mismatches}
                repaired = [
                    m for m in initial_mismatches
                    if (m["caller"], m["provider"], m["symbol"]) not in remaining_keys
                ]
                structural_gate_blocked = bool(structural_mismatches)
                structural_repair_summary = {
                    "detected": initial_mismatches,
                    "repaired": repaired,
                    "remaining": list(structural_mismatches),
                    "repair_attempted": bool(repair_tasks),
                    "repair_merged": repair_merged,
                    "gate_blocked": structural_gate_blocked,
                    "tickets": all_tickets,
                }

        critique: dict[str, Any] | None = None
        promotion: dict[str, Any] | None = None
        rolled_back = False
        decision_rolled_back = False
        rollback_failed = False
        need_int_wt = (
            bool(structural_mismatches)
            or (not skip_critic)
            or (promote_fn is not None)
            or (gate_command is not None)
            or structural_gate_blocked
        )
        head_sha = _git(root, "rev-parse", "--verify", integration_branch).stdout.strip()
        wave_attempt_tag = selected = _blind_outcome = None
        prev_best_score_for_ledger = -1 if reset_baseline else best_score
        prev_best_sha_for_ledger = best_sha
        wave_strict_improvement = blind_ab_tied = blind_incomplete = blind_ab_rejected = False
        syntax_rejected_errors = []
        if need_int_wt:
            int_wt_path: Path | None = None
            train = CheckpointMergeTrain(root, db_path=db_path, integration_branch=integration_branch, enable_trace=False)
            try:
                int_wt = train.ensure_worktree(base_ref=integration_branch)
                int_wt_path = int_wt
                if structural_mismatches and structural_repair_summary is None:
                    by_caller: dict[str, list[Mapping[str, str]]] = {}
                    for mismatch in structural_mismatches:
                        by_caller.setdefault(mismatch["caller"], []).append(mismatch)
                    repair_command = worker_command_override or build_claude_worker_command(
                        model=claude_model, max_turns=max(1, min(max_turns, 4)), effort="low",
                        strict_mcp=True, setting_sources="project,local", no_session_persistence=True,
                    )
                    for caller, mismatches in by_caller.items():
                        if _CANCEL_EVENT.is_set() or _budget_exceeded() or _wall_budget_exceeded():
                            break
                        timeout = min(60.0, worker_timeout_s)
                        if deadline_ts is not None:
                            timeout = min(timeout, deadline_ts - time.monotonic())
                        if timeout <= 0:
                            break
                        _cr_t0 = time.monotonic()
                        repair = repair_landed_caller(
                            train, int_wt, eff_backend, caller, mismatches,
                            command=repair_command, timeout_s=timeout, test_cmd=eff_test_cmd, run_tests=run_tests,
                            extra_env=extra_env,
                            execute=(lambda *a, **kw: _exec_managed_local(*a, harness=harness, **kw)) if isinstance(eff_backend, LocalWorktreeSandbox) else None,
                            cancelled=_CANCEL_EVENT.is_set,
                        )
                        ledger.record_invocation(
                            wave=wave_idx,
                            agent_id=f"w{wave_idx}-caller-repair-{caller}",
                            kind="caller_repair",
                            wall_s=time.monotonic() - _cr_t0,
                            cost_usd=repair.get("cost_usd"),
                            status=str(repair.get("status") or "ok"),
                        )
                        structural_repairs.append(repair)
                        tracked_worker_usd += repair["cost_usd"]
                        prev_board_worker_usd += repair["cost_usd"]
                        if eff_spend_log is not None:
                            wave_attempt_seq += 1
                            append_spend_event(
                                eff_spend_log, wave=wave_idx, attempt=wave_attempt_seq, kind="caller_repair",
                                cost_usd=repair["cost_usd"], status=repair["status"], note=caller,
                            )
                    repaired_head = _git(int_wt, "rev-parse", "HEAD", check=True).stdout.strip()
                    structural_unresolved = reconcile_landed_contracts(
                        root, wave_start_sha, repaired_head, repaired_callers=by_caller,
                    )
                    for repair in structural_repairs:
                        if repair["status"] == "rollback_failed":
                            structural_unresolved.extend(
                                mismatch for mismatch in by_caller[repair["caller"]]
                                if mismatch not in structural_unresolved
                            )
                    if repaired_head != wave_head:
                        train.board.set_integration_meta(integration_branch, repaired_head)
                    w_summary["guardrails"] = train.board.get_guardrail_status()
                head_sha = _git(int_wt, "rev-parse", "HEAD").stdout.strip()
                wave_attempt_tag = (
                    recovery.tag_attempt(root, eff_run_id, wave_idx, head_sha)
                    if head_sha and head_sha != wave_start_sha
                    else None
                )
                prev_best_score_for_ledger = -1 if reset_baseline else best_score
                prev_best_sha_for_ledger = best_sha
                wave_strict_improvement = False
                selected = None
                blind_ab_tied = False
                blind_incomplete = False
                blind_ab_rejected = False
                _blind_outcome = None
                syntax_rejected_errors: list[str] = []
                if head_sha and head_sha != wave_start_sha:
                    _syn_ok, _syn_errs = recovery.verify_candidate_syntax(
                        int_wt, wave_start_sha, head_sha, paprika_bin=paprika_bin, run_tests=False,
                    )
                    if not _syn_ok:
                        syntax_rejected_errors = list(_syn_errs)
                        _rb_target = wave_start_sha if promotion_mode == "legacy_critic" else best_sha or wave_start_sha
                        if _rb_target:
                            _ok_rb = _reset_integration_branch(root, integration_branch, _rb_target, int_wt=int_wt_path)
                            if _ok_rb:
                                train.board.set_integration_meta(integration_branch, _rb_target)
                                rolled_back = True
                                stale_waves += 1
                            else:
                                rollback_failed = True
                if not syntax_rejected_errors and not structural_unresolved and not skip_critic and not _budget_exceeded():
                    install_paprika_worktree_mcp(
                        int_wt,
                        train.git_common_dir,
                        paprika_cmd=(*shlex.split(paprika_bin), "serve"),
                        shared_node_modules=shared_nm,
                    )
                    remaining = None if deadline_ts is None else deadline_ts - time.monotonic()
                    previous_review = None if brief_diff or reset_baseline else last_critique
                    quick = target_score is None and not (previous_review or {}).get("comparison_pending") and review.quick_check(
                        previous_review, wave_idx, eff_max_waves, remaining, float(w_summary.get("wall_s") or 0),
                    )
                    _crit_t0 = time.monotonic()
                    critique = run_visual_critic(
                        root, quick=quick, previous_review=previous_review,
                        review_builders=wave_concurrency,
                        review_base=review.evidence(previous_review).get("head_sha") or wave_start_sha,
                        review_usd=max(0, max_swarm_usd - _current_total_spend_usd()) if max_swarm_usd else 0,
                        agent_limit_usd=max_agent_usd if review_agent_usd is None else review_agent_usd,
                        timeout_s=review.timeout(critic_command_override, claude_model, quick, remaining),
                        integration_worktree=int_wt,
                        wave=wave_idx,
                        active_lanes=active_lane_ids,
                        claude_model=claude_model,
                        critic_fn=critic_fn,
                        critic_command_override=critic_command_override,
                        paprika_root=paprika_root,
                        prev_screenshot=prev_critic_shot,
                        person_block=control.critic_block() + event_contract.critic_block(unmatched_events),
                        harness=harness,
                    )
                    c_usage = (critique.get("usage") or {}) if isinstance(critique, Mapping) else {}
                    c_dg = (critique.get("decision_grade") or {}) if isinstance(critique, Mapping) else {}
                    c_cost = float(c_usage.get("cost_usd") or 0.0) + float(c_dg.get("est_usd") or 0.0)
                    c_tokens = int(c_usage.get("tokens") or c_usage.get("input_tokens") or 0)
                    ledger.record_invocation(
                        wave=wave_idx,
                        agent_id=f"critic-{wave_idx}",
                        kind="critic",
                        wall_s=time.monotonic() - _crit_t0,
                        cost_usd=c_cost,
                        status="ok" if critique.get("returncode") == 0 else "failed",
                    )
                    tracked_critic_usd += c_cost
                    cumulative_critic_usd += c_cost
                    if eff_spend_log is not None:
                        critic_attempt = _next_attempt_seq(wave_idx, kind_filter="critic") + 1
                        append_spend_event(
                            eff_spend_log,
                            wave=wave_idx,
                            attempt=critic_attempt,
                            kind="critic",
                            cost_usd=c_cost,
                            tokens=c_tokens,
                            status="ok" if critique.get("returncode") == 0 else "failed",
                            note=str(critique.get("summary") or "")[:120],
                        )
                    score = float(critique.get("score") or 0.0)
                    critique["basis"] = basis
                    critic_valid = critique.get("score") is not None
                    if critic_valid:
                        last_coach_score = score
                    c_sha = str(critique.get("head_sha") or head_sha)
                    dg = critique.get("decision_grade") or {}
                    imp = dg.get("improved_over_prev") or {}
                    dec_improved = (
                        bool(dg)
                        and float(imp.get("prob") or 0.0) >= 0.70
                        and prev_decision_score is not None
                        and float(dg.get("calibrated_score") or 0.0) >= prev_decision_score - 0.15
                    )
                    prev_best_before_wave = best_score
                    # M3 rule: `run_visual_critic` is strictly a Wave-2 coach; never promote
                    # `paprika-swarm/best` on its 0-10 scalar unless explicitly opted into legacy mode.
                    if promotion_mode == "legacy_critic" and critic_valid:
                        # A score belongs to one request and rubric, even across incomplete reviews and resume.
                        answers_new = reset_baseline
                        needs_comparison = (
                            not answers_new
                            and bool(best_sha)
                            and bool(c_sha)
                            and c_sha != best_sha
                            and loop_policy.compare(score, best_score, blind_ab)
                        )
                        _blind_outcome = None
                        if (needs_comparison and not _CANCEL_EVENT.is_set() and not _budget_exceeded()
                                and not _person_is_waiting() and (deadline_ts is None or deadline_ts - time.monotonic() >= 30)):
                            _ab_cmd = critic_command_override or build_claude_worker_command(
                                model=claude_model, max_turns=max(12, min(max_turns, 20)), effort="medium",
                                strict_mcp=True, mcp_config=".mcp.json", setting_sources="project,local", no_session_persistence=True,
                            )
                            def _compare(sha, focus, idx=2):
                                nonlocal tracked_critic_usd, cumulative_critic_usd
                                allowance = max(0.0, max_swarm_usd - _current_total_spend_usd()) if max_swarm_usd else None
                                limit = max_agent_usd if review_agent_usd is None else review_agent_usd
                                if allowance is not None and limit:
                                    allowance = min(limit, allowance)
                                outcome, info = recovery._fallback_compare_pair(
                                    root, best_sha, sha, wave=wave_idx, cmp_idx=idx, focus=control.critic_block() + focus,
                                    critic_cmd=_ab_cmd, harness=harness,
                                    timeout_s=review.timeout(critic_command_override, claude_model, False, None if deadline_ts is None else deadline_ts - time.monotonic()),
                                    extra_env=extra_env, cancel_event=_CANCEL_EVENT, shared_node_modules=shared_nm,
                                    review_usd=allowance,
                                )
                                cost = float(info.get("cost_usd") or 0.0)
                                status = "ok" if info.get("returncode") == 0 else "failed"
                                ledger.record_invocation(
                                    wave=wave_idx, agent_id=info["agent_id"], kind="blind_ab",
                                    wall_s=float(info.get("wall_s") or 0.0), cost_usd=cost, status=status,
                                )
                                tracked_critic_usd += cost
                                cumulative_critic_usd += cost
                                if eff_spend_log is not None:
                                    append_spend_event(
                                        eff_spend_log, wave=wave_idx, attempt=_next_attempt_seq(wave_idx, kind_filter="judge")+1,
                                        kind="judge", cost_usd=cost, tokens=int(info.get("tokens") or 0), status=status,
                                        note=f"blind-ab {idx}: {outcome}",
                                    )
                                return outcome, info

                            def _subset_time():
                                _apply_new_limits()
                                if (_CANCEL_EVENT.is_set() or _budget_exceeded() or _person_is_waiting()
                                        or (max_swarm_usd and _current_total_spend_usd() >= 0.92 * max_swarm_usd)):
                                    return 0
                                return float("inf") if deadline_ts is None else deadline_ts - time.monotonic()

                            groups = selective.changes(root, best_sha, head_sha) if run_tests and eff_test_cmd and c_sha == head_sha else {}
                            try:
                                _blind_outcome, _ab_info = _compare(c_sha, selective.prompt(groups), 1)
                            except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
                                _blind_outcome, _ab_info = "tie", {"error": str(exc)[:250]}
                            if _person_is_waiting() or _CANCEL_EVENT.is_set() or _wall_budget_exceeded():
                                _blind_outcome, _ab_info = "tie", {"error": "comparison no longer current"}
                            critique["blind_ab"] = {
                                "outcome": _blind_outcome,
                                "agent_id": _ab_info.get("agent_id"),
                                "summary": _ab_info.get("summary"),
                                "confidence": _ab_info.get("confidence"),
                                "regression": _ab_info.get("regression"),
                                "observations": {k: _ab_info.get(k) for k in ("inputs", "a", "b")},
                            }
                            if _blind_outcome == "candidate" and not (
                                loop_policy.valid_review(_ab_info) and _ab_info.get("confidence") in ("medium", "high")
                                and loop_policy.observed_pair(_ab_info)
                            ):
                                _blind_outcome = "incomplete"
                                critique["blind_ab"]["incomplete"] = True
                            blind_ab_tied = loop_policy.valid_tie(_blind_outcome, _ab_info)
                            if blind_ab_tied:
                                critique["blind_ab"]["selected"] = "candidate"
                            elif _blind_outcome != "candidate":
                                if _blind_outcome == "incomplete" or not loop_policy.valid_review(_ab_info):
                                    blind_incomplete = True
                                    groups = {}
                                    critique["blind_ab"]["incomplete"] = True
                                cut = selective.try_subset(
                                    root, best_sha, c_sha, groups, _ab_info, shared_nm=shared_nm, train=train,
                                    test_cmd=eff_test_cmd, remaining=_subset_time, compare=_compare,
                                )
                                if cut:
                                    critique["selective_rollback"] = cut
                                if cut and cut["status"] == "verified" and _subset_time() > 0:
                                    if _reset_integration_branch(root, integration_branch, cut["sha"], int_wt=int_wt_path):
                                        train.board.set_integration_meta(integration_branch, cut["sha"])
                                        selected = cut
                                        c_sha = cut["sha"]
                                        _blind_outcome = "candidate"
                                        best_critic_shot = prev_critic_shot = None
                                        # Only the rejected build got a numeric score. Keep both verdicts and
                                        # require a full review next wave instead of reusing the discarded grade.
                                        critique = {
                                            "head_sha": c_sha, "wave": wave_idx, "score": None, "review_kind": "selective", "basis": basis,
                                            "summary": f"Removed {cut['removed_worker']} and kept {', '.join(cut['retained'])}. " + cut["summary"],
                                            "selective_rollback": cut, "rejected_build": critique,
                                            "last_full_review": review.evidence(best_critique), "returncode": 0,
                                        }
                                        dg = None
                                    else:
                                        cut["status"] = "install_failed"
                                if selected:
                                    blind_ab_tied = False
                                elif _blind_outcome == "baseline" and loop_policy.confirmed_regression(_ab_info):
                                    blind_ab_rejected = True
                                    ok_reset = _reset_integration_branch(root, integration_branch, best_sha, int_wt=int_wt_path)
                                    if ok_reset:
                                        train.board.set_integration_meta(integration_branch, best_sha)
                                    else:
                                        rollback_failed = True
                                    critique["rob_rollback_to"] = best_sha
                                    critique["rob_rollback_ok"] = ok_reset
                                    rolled_back = ok_reset
                        if needs_comparison and not blind_ab_rejected and not blind_ab_tied and _blind_outcome != "candidate":
                            # Keep integration in place for a fresh review. A preference cannot undo work.
                            critique["comparison_pending"] = True
                            blind_incomplete = True
                        if needs_comparison:
                            recovery._write_json_atomic(root / "paprika-swarm" / f"wave-{wave_idx}-critique.json", critique)
                        if c_sha and not blind_ab_rejected and not critique.get("comparison_pending") and (
                            blind_ab_tied or _blind_outcome == "candidate" or score >= best_score or dec_improved or answers_new
                        ):
                            _changed_from_start = bool(c_sha and c_sha != wave_start_sha)
                            wave_strict_improvement = bool(
                                _changed_from_start and not blind_ab_tied and not (answers_new and best_sha)
                                and (
                                    _blind_outcome == "candidate"
                                    or (prev_best_score_for_ledger < 0)
                                    or (score > prev_best_score_for_ledger)
                                    or (dec_improved and not answers_new)
                                )
                            )
                            if not selected:
                                best_score = score
                            best_sha = c_sha
                            promoted_wave = wave_idx
                            best_critique = critique
                            if critique.get("screenshot_path"):
                                best_critic_shot = Path(critique["screenshot_path"])
                            if dg and dg.get("calibrated_score") is not None:
                                best_decision_score = float(dg["calibrated_score"])
                            _git(root, "tag", "-f", "paprika-swarm/best", c_sha)
                            if dec_improved and score < best_score:
                                critique["decision_protected_from_rollback"] = True

                    if wave_idx > 1 and critic_valid and not blind_incomplete and not reset_baseline:
                        gained = not blind_ab_rejected and not blind_ab_tied and ((prev_best_before_wave < 0) or (score >= prev_best_before_wave + 0.15) or dec_improved or (_blind_outcome == "candidate"))
                        stale_waves = 0 if (gained or brief_diff) else (stale_waves + 1)
                    if rolled_back and best_critique is not None:
                        prev_critic_shot = best_critic_shot
                        prev_decision_score = best_decision_score
                        critique_items = best_critique.get("lane_tasks") or None
                        last_critique = best_critique
                    else:
                        if critique.get("screenshot_path"):
                            prev_critic_shot = Path(critique["screenshot_path"])
                        if dg and dg.get("calibrated_score") is not None:
                            prev_decision_score = float(dg["calibrated_score"])
                        critique_items = critique.get("lane_tasks") or None
                        last_critique = critique

                if structural_gate_blocked and head_sha:
                    rollback_target = wave_start_sha if promotion_mode == "legacy_critic" else best_sha or wave_start_sha
                    ok_reset = False
                    try:
                        promo_raw = dict(promote_fn(int_wt, head_sha, wave_idx) or {}) if promote_fn is not None else {}
                    finally:
                        if rollback_target:
                            ok_reset = _reset_integration_branch(root, integration_branch, rollback_target, int_wt=int_wt_path)
                            if ok_reset:
                                train.board.set_integration_meta(integration_branch, rollback_target)
                    existing_tags = list(promo_raw.get("failure_tags") or ())
                    if "structural_contract_mismatch" not in existing_tags:
                        existing_tags.append("structural_contract_mismatch")
                    promotion = {
                        "wave": wave_idx,
                        "head_sha": head_sha,
                        **promo_raw,
                        "mode": "structural_repair_gate",
                        "promoted": False,
                        "failure_tags": existing_tags,
                        "structural_mismatches": list(structural_mismatches),
                    }
                    if rollback_target:
                        promotion["gate_rollback_to"] = rollback_target
                        promotion["gate_rollback_ok"] = ok_reset
                        rolled_back = ok_reset
                        decision_rolled_back = ok_reset
                        if not ok_reset:
                            rollback_failed = True
                    promo_dir = root / "paprika-swarm"
                    promo_dir.mkdir(parents=True, exist_ok=True)
                    (promo_dir / f"promotion-wave-{wave_idx}.json").write_text(
                        json.dumps(promotion, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    promotion_history.append(promotion)
                elif promote_fn is not None and head_sha and not structural_unresolved:
                    promo_raw = dict(promote_fn(int_wt, head_sha, wave_idx) or {})
                    promoted = bool(promo_raw.get("promoted"))
                    promotion = {
                        "wave": wave_idx,
                        "head_sha": head_sha,
                        **promo_raw,
                        "promoted": promoted,
                    }
                    promo_dir = root / "paprika-swarm"
                    promo_dir.mkdir(parents=True, exist_ok=True)
                    (promo_dir / f"promotion-wave-{wave_idx}.json").write_text(
                        json.dumps(promotion, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    promotion_history.append(promotion)
                    if promoted:
                        best_sha = head_sha
                        promoted_wave = wave_idx
                        _git(root, "tag", "-f", "paprika-swarm/best", head_sha)
                elif structural_unresolved or (gate_command is not None and head_sha):
                    gate_raw = _run_external_gate(
                        gate_command,
                        integration_worktree=int_wt,
                        head_sha=head_sha,
                        wave=wave_idx,
                        passed_requirements=sorted(passed_public_requirements),
                    ) if gate_command is not None and promote_fn is None else {}
                    if structural_unresolved:
                        gate_raw.update(
                            promoted=False, accepted=False,
                            reason="Unresolved landed caller contract mismatches",
                            failure_tags=[*(gate_raw.get("failure_tags") or ()), "structural_mismatch"],
                        )
                    promoted = bool(gate_raw.get("promoted"))
                    promotion = {
                        "wave": wave_idx,
                        "head_sha": head_sha,
                        "mode": promotion_mode,
                        **gate_raw,
                        "promoted": promoted,
                    }
                    if promoted:
                        best_sha = head_sha
                        promoted_wave = wave_idx
                        stale_waves = 0
                        for req_id, req_status in (gate_raw.get("public_requirements") or {}).items():
                            if req_status == "passing":
                                passed_public_requirements.add(str(req_id))
                            elif req_status == "retired":
                                passed_public_requirements.discard(str(req_id))
                        _git(root, "tag", "-f", "paprika-swarm/best", head_sha)
                    else:
                        if wave_idx > 1 and not brief_diff:
                            stale_waves += 1
                        rollback_target = best_sha or wave_start_sha
                        if rollback_target:
                            ok_reset = _reset_integration_branch(root, integration_branch, rollback_target, int_wt=int_wt_path)
                            promotion["gate_rollback_to"] = rollback_target
                            promotion["gate_rollback_ok"] = ok_reset
                            rolled_back = ok_reset
                            decision_rolled_back = ok_reset
                            if ok_reset and structural_mismatches:
                                train.board.set_integration_meta(integration_branch, rollback_target)
                            if not ok_reset:
                                rollback_failed = True
                        else:
                            decision_rolled_back = False
                    promo_dir = root / "paprika-swarm"
                    promo_dir.mkdir(parents=True, exist_ok=True)
                    (promo_dir / f"promotion-wave-{wave_idx}.json").write_text(
                        json.dumps(promotion, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    promotion_history.append(promotion)
            finally:
                train.close()

        if structural_recheck and (rolled_back or decision_rolled_back):
            recheck_store = StructuralRepairStore(db_path)
            try:
                recheck_store.rollback_tickets(wave_start_sha)
            finally:
                recheck_store.close()

        baseline_advanced = best_sha != rollback_baseline
        if track_decision_wave and (wave_branch is not None or rolled_back or decision_rolled_back or baseline_advanced):
            finish_decision_wave(root, db_path, integration_branch, wave_branch,
                                 rolled_back=bool(rolled_back or decision_rolled_back),
                                 baseline_advanced=baseline_advanced)

        cur_decision_telemetry = _fetch_decision_telemetry(decision_url, eff_decision_admin_token)
        wave_decision_telemetry = _summarize_decision_telemetry(cur_decision_telemetry, prev_decision_telemetry)
        if cur_decision_telemetry is not None:
            prev_decision_telemetry = cur_decision_telemetry
        board_db_bytes = _compute_board_db_bytes(db_path)

        merged_total = int(w_summary["train_status"].get("merged") or 0)
        merged_this_wave = max(0, merged_total - previous_merged)
        previous_merged = merged_total

        if rolled_back or decision_rolled_back:
            if promotion is not None and not promotion.get("promoted"):
                tags = ", ".join(str(t) for t in (promotion.get("failure_tags") or ())[:5]) or "gate_rejected"
                dead_ends.append(
                    f"Wave {wave_idx} ({strategy}) rejected by gate (tags={tags}); rolled back to `{best_sha[:8] or 'none'}`"
                )
            elif critique is not None and critique.get("rob_rollback_to"):
                dead_ends.append(
                    f"Wave {wave_idx} ({strategy}) showed a regression in matched play; rolled back to `{best_sha[:8]}`"
                )

        requirements_ledger = update_requirements_ledger(
            requirements_ledger,
            wave=wave_idx,
            active_lanes=active_lane_ids,
            gate_result=promotion if promotion_mode == "external_gate" else None,
            critique=critique,
            rolled_back=bool(rolled_back or decision_rolled_back),
        )
        if promotion_mode != "external_gate":
            for _req in requirements_ledger:
                if _req.get("status") == "passing":
                    passed_public_requirements.add(str(_req["id"]))
                elif _req.get("status") == "retired":
                    passed_public_requirements.discard(str(_req["id"]))
        save_requirements_ledger(eff_requirements_path, requirements_ledger)
        scratchpad_text = render_scratchpad(
            wave=wave_idx,
            best_sha=best_sha,
            requirements=requirements_ledger,
            dead_ends=dead_ends,
            critique=critique,
            gate_result=promotion if promotion_mode == "external_gate" else None,
        )
        write_scratchpad(eff_scratchpad_path, scratchpad_text)

        _append_swarm_progress(
            root,
            wave_idx,
            strategy=strategy,
            merged=merged_this_wave,
            wall_s=float(w_summary.get("wall_s") or 0.0),
            critique=critique,
            brief_diff=brief_diff,
        )
        wave_reports.append({
            "wave": wave_idx,
            "strategy": strategy,
            "swarm": w_summary,
            "critique": critique,
            "promotion": promotion,
            "merged": merged_this_wave,
            "rate_limit": {"retries": wave_retries, "concurrency": wave_concurrency},
            "decision_telemetry": wave_decision_telemetry,
            "board_db_bytes": board_db_bytes,
            "rolled_back": bool(rolled_back),
            "requirements_summary": _requirements_summary(requirements_ledger),
            **({
                "structural_mismatches": structural_mismatches,
                "structural_repairs": structural_repairs,
                "structural_unresolved": structural_unresolved,
            } if structural_recheck else {}),
            **({"structural_repair": structural_repair_summary} if structural_repair_summary is not None else {}),
        })
        original_grade = critique["rejected_build"] if selected else critique
        _wave_files_changed = (
            [ln.strip() for ln in _git(root, "diff", "--name-only", wave_start_sha, head_sha).stdout.splitlines() if ln.strip()]
            if head_sha and wave_start_sha and head_sha != wave_start_sha
            else []
        )
        _attempt_verdict = "unscored" if blind_incomplete else (
            "rejected_syntax"
            if syntax_rejected_errors
            else (
                "kept"
                if blind_ab_tied
                else (
                    "rolled_back"
                    if (rolled_back or decision_rolled_back or selected)
                    else (
                        "promoted"
                        if (best_sha and best_sha == head_sha and (wave_strict_improvement or (promotion_mode == "external_gate" and promotion and promotion.get("promoted"))))
                        else ("unscored" if (critique is None or critique.get("score") is None) else "kept")
                    )
                )
            )
        )
        _attempt_strict = bool(
            not syntax_rejected_errors
            and (
                wave_strict_improvement
                or (promotion_mode == "external_gate" and bool(promotion and promotion.get("promoted")) and best_sha != prev_best_sha_for_ledger)
            )
        )
        _wave_attempt_rec = ledger.record_attempt(
            wave=wave_idx,
            kind="wave",
            strategy=strategy,
            baseline_sha=prev_best_sha_for_ledger or wave_start_sha,
            sha=head_sha,
            tag=wave_attempt_tag,
            verdict=_attempt_verdict,
            baseline_score=prev_best_score_for_ledger if prev_best_score_for_ledger >= 0 else None,
            score=float(original_grade["score"]) if (original_grade or {}).get("score") is not None else None,
            strict_improvement=_attempt_strict and not selected,
            summary=str((original_grade or {}).get("summary") or ""),
            dead_end_reason=(
                selected["regression"] if selected else "; ".join(syntax_rejected_errors)[:400]
                if syntax_rejected_errors
                else (dead_ends[-1] if (rolled_back or decision_rolled_back) and dead_ends else "")
            ),
            files_changed=_wave_files_changed,
            wall_s=float(w_summary.get("wall_s") or 0.0),
            cost_usd=None,
            target_finding_ids=wave_targeted_findings,
        )
        if selected:
            ledger.record_attempt(
                wave=wave_idx, kind="selective_rollback", strategy="blind_ab", baseline_sha=prev_best_sha_for_ledger,
                sha=best_sha, tag=recovery.tag_attempt(root, eff_run_id, wave_idx, best_sha, exp_idx=0), verdict="promoted", strict_improvement=True,
                summary=critique["summary"], files_changed=selected["files"], target_finding_ids=wave_targeted_findings,
            )
        elif critique is not None and not blind_incomplete:
            ledger.record_findings(
                wave_idx,
                list(critique.get("glitches") or ()),
                attempt_id=_wave_attempt_rec["id"],
                rolled_back=bool(rolled_back or decision_rolled_back),
                scored=critique.get("score") is not None,
                targeted_finding_ids=wave_targeted_findings,
            )
        elif syntax_rejected_errors and wave_targeted_findings:
            ledger.record_findings(
                wave_idx,
                [],
                attempt_id=_wave_attempt_rec["id"],
                rolled_back=True,
                scored=False,
                targeted_finding_ids=wave_targeted_findings,
            )

        def _remaining_recovery_usd() -> float | None:
            if not (max_swarm_usd and float(max_swarm_usd) > 0.0):
                return None
            return max(0.0, float(max_swarm_usd) * 0.92 - _current_total_spend_usd())

        def _record_recovery_spend(kind: str, cost: float, tokens: int, status: str, note: str) -> None:
            nonlocal tracked_worker_usd, tracked_critic_usd, cumulative_critic_usd, wave_attempt_seq
            if kind in ("critic", "judge", "gate"):
                tracked_critic_usd += cost
                cumulative_critic_usd += cost
            else:
                tracked_worker_usd += cost
            if eff_spend_log is not None:
                wave_attempt_seq += 1
                append_spend_event(
                    eff_spend_log,
                    wave=wave_idx,
                    attempt=wave_attempt_seq,
                    kind=kind,
                    cost_usd=cost,
                    tokens=tokens,
                    status=status,
                    note=note,
                )

        def _promote_isolated_winner(winner_res: Any, finding_ids: Sequence[str] = ()) -> bool:
            nonlocal best_sha, best_score, best_critique, last_critique, promoted_wave, stale_waves, critique, prev_critic_shot, best_critic_shot
            win_sha = str(winner_res.commit_sha or "")
            if not win_sha:
                return False
            tr = CheckpointMergeTrain(root, db_path=db_path, integration_branch=integration_branch, enable_trace=False)
            try:
                wt_int = tr.ensure_worktree(base_ref=integration_branch)
                ok_reset = _reset_integration_branch(root, integration_branch, win_sha, int_wt=wt_int)
                if not ok_reset:
                    return False
                tr.board.set_integration_meta(integration_branch, win_sha)
                _git(root, "tag", "-f", "paprika-swarm/best", win_sha)
                win_crit: dict[str, Any] | None = None
                if not skip_critic and not _budget_exceeded():
                    install_paprika_worktree_mcp(
                        wt_int, tr.git_common_dir,
                        paprika_cmd=(*shlex.split(paprika_bin), "serve"),
                        shared_node_modules=shared_nm,
                    )
                    _wc_t0 = time.monotonic()
                    win_crit = run_visual_critic(
                        root, quick=False, previous_review=last_critique,
                        review_builders=1, review_base=best_sha or wave_start_sha,
                        review_usd=_remaining_recovery_usd() or 0.0,
                        agent_limit_usd=max_agent_usd if review_agent_usd is None else review_agent_usd,
                        timeout_s=review.timeout(critic_command_override, claude_model, False, None if deadline_ts is None else deadline_ts - time.monotonic()),
                        integration_worktree=wt_int, wave=wave_idx, active_lanes=active_lane_ids,
                        claude_model=claude_model, critic_fn=critic_fn,
                        critic_command_override=critic_command_override, paprika_root=paprika_root,
                        prev_screenshot=prev_critic_shot, person_block=control.critic_block(), harness=harness,
                    )
                    wc_usage = (win_crit.get("usage") or {}) if isinstance(win_crit, Mapping) else {}
                    wc_cost = float(wc_usage.get("cost_usd") or 0.0)
                    wc_tokens = int(wc_usage.get("tokens") or wc_usage.get("input_tokens") or 0)
                    ledger.record_invocation(
                        wave=wave_idx, agent_id=f"critic-recovery-{wave_idx}", kind="critic",
                        wall_s=time.monotonic() - _wc_t0, cost_usd=wc_cost,
                        status="ok" if win_crit.get("returncode") == 0 else "failed",
                    )
                    _record_recovery_spend("critic", wc_cost, wc_tokens, "ok" if win_crit.get("returncode") == 0 else "failed", "recovery winner review")
                prev_b_score = best_score if best_score >= 0 else None
                prev_b_sha = best_sha
                best_sha = win_sha
                promoted_wave = wave_idx
                stale_waves = 0
                win_score: float | None = None
                if isinstance(win_crit, Mapping) and win_crit.get("score") is not None:
                    win_score = float(win_crit["score"])
                    best_score = win_score
                    win_crit["basis"] = basis
                    best_critique = dict(win_crit)
                    last_critique = dict(win_crit)
                    critique = dict(win_crit)
                    if win_crit.get("screenshot_path"):
                        best_critic_shot = Path(win_crit["screenshot_path"])
                        prev_critic_shot = best_critic_shot
                win_tag = recovery.tag_attempt(root, eff_run_id, wave_idx, win_sha, exp_idx=winner_res.exp_idx or 1)
                ledger.record_attempt(
                    wave=wave_idx, exp_idx=winner_res.exp_idx, kind="recovery_promotion",
                    strategy="competing_experiments", baseline_sha=prev_b_sha, sha=win_sha, tag=win_tag,
                    verdict="promoted", baseline_score=prev_b_score, score=win_score, strict_improvement=True,
                    summary=str((win_crit or {}).get("summary") or "Promoted recovery winner"),
                    files_changed=winner_res.files_changed, wall_s=winner_res.wall_s, cost_usd=winner_res.cost_usd,
                    target_finding_ids=finding_ids,
                )
                if isinstance(win_crit, Mapping):
                    ledger.record_findings(
                        wave_idx, list(win_crit.get("glitches") or ()),
                        attempt_id=ledger.attempts[-1]["id"], rolled_back=False,
                        scored=win_crit.get("score") is not None,
                    )
                return True
            finally:
                tr.close()

        def _run_competing_and_promote(hypotheses: Sequence[Mapping[str, Any]], *, finding: Mapping[str, Any] | None) -> bool:
            nonlocal stale_waves
            _rec_worker_cmd = worker_command_override or build_claude_worker_command(
                model=claude_model, max_turns=max_turns, effort="medium",
                strict_mcp=True, setting_sources="project,local", no_session_persistence=True,
            )
            _rec_critic_cmd = critic_command_override or build_claude_worker_command(
                model=claude_model, max_turns=max(12, min(max_turns, 20)), effort="medium",
                strict_mcp=True, mcp_config=".mcp.json", setting_sources="project,local", no_session_persistence=True,
            )
            _win, _cmps = recovery.run_competing_experiments_round(
                root, run_id=eff_run_id, wave_idx=wave_idx, best_sha=best_sha,
                hypotheses=hypotheses, finding=finding, ledger=ledger,
                worker_cmd=_rec_worker_cmd, critic_cmd=_rec_critic_cmd, harness=harness,
                max_workers=n_workers, worker_timeout_s=worker_timeout_s,
                critic_timeout_s=review.timeout(critic_command_override, claude_model, False, None if deadline_ts is None else deadline_ts - time.monotonic()),
                remaining_usd_fn=_remaining_recovery_usd, record_spend_fn=_record_recovery_spend,
                shared_node_modules=shared_nm, extra_env=extra_env, paprika_bin=paprika_bin,
                run_tests=run_tests, cancel_event=_CANCEL_EVENT,
            )
            if _win is not None:
                return _promote_isolated_winner(_win, [str(finding["id"])] if finding and finding.get("id") else ())
            stale_waves += 1
            return False

        if (
            plateau_recovery
            and not blind_incomplete
            and not (critique or {}).get("comparison_pending")
            and not reset_baseline
            and best_sha
            and not rollback_failed
            and not _CANCEL_EVENT.is_set()
            and not _budget_exceeded()
            and not _wall_budget_exceeded()
        ):
            _t2_candidates = [
                f for f in ledger.open_findings()
                if loop_policy.reached(f.get("failed_fix_attempts"), failed_fix_threshold)
                and str(f.get("id") or "") not in fresh_diagnosed_findings
            ]
            _t2_rem = _remaining_recovery_usd()
            if _t2_candidates and (_t2_rem is None or _t2_rem > 0.0):
                _t2_finding = _t2_candidates[0]
                _t2_fid = str(_t2_finding["id"])
                fresh_diagnosed_findings.add(_t2_fid)
                _t2_owners = list(_t2_finding.get("authorized_owner") or ()) or recovery.resolve_finding_owner_files(root, best_sha, _t2_finding)
                _t2_cmd = worker_command_override or build_claude_worker_command(
                    model=claude_model, max_turns=max_turns, effort="medium",
                    strict_mcp=True, setting_sources="project,local", no_session_persistence=True,
                )
                _t2_specs = [
                    recovery.IsolatedExperimentSpec(
                        agent_id=f"w{wave_idx}-fresh-{_t2_fid.lower()}",
                        task=recovery.build_trigger2_fresh_prompt(root, _t2_finding, _t2_owners, ledger.dead_ends_for_finding(_t2_fid)),
                        command=_t2_cmd,
                        timeout_s=worker_timeout_s,
                        read_only=False,
                        exp_idx=1,
                        finding_ids=(_t2_fid,),
                    )
                ]
                _t2_res_list = recovery.run_isolated_experiments(
                    root, best_sha, _t2_specs,
                    run_id=eff_run_id, harness=harness, shared_node_modules=shared_nm,
                    extra_env=extra_env, max_concurrency=1, remaining_usd_budget=_t2_rem,
                    cancel_event=_CANCEL_EVENT, paprika_bin=paprika_bin, run_tests=run_tests, verify_syntax=True,
                )
                if _t2_res_list:
                    _t2_res = _t2_res_list[0]
                    ledger.record_invocation(
                        wave=wave_idx, agent_id=_t2_res.agent_id, kind="recovery",
                        wall_s=_t2_res.wall_s, cost_usd=_t2_res.cost_usd,
                        status="ok" if _t2_res.returncode == 0 else "failed",
                    )
                    _record_recovery_spend(
                        "recovery", float(_t2_res.cost_usd or 0.0), _t2_res.tokens,
                        "ok" if _t2_res.returncode == 0 else "failed", f"fresh-context {_t2_fid}",
                    )
                    _hyps = recovery.extract_competing_hypotheses(_t2_res.stdout)
                    if _hyps:
                        ledger.record_recovery_action(
                            wave=wave_idx, trigger="trigger_2_fresh",
                            summary=f"Fresh-context agent proposed {len(_hyps)} competing hypotheses for {_t2_fid}",
                            finding_ids=[_t2_fid], owner_files=_t2_owners, outcome="competing_hypotheses",
                        )
                        _run_competing_and_promote(_hyps, finding=_t2_finding)
                    elif _t2_res.commit_sha:
                        _t2_tag = recovery.tag_attempt(root, eff_run_id, wave_idx, _t2_res.commit_sha, exp_idx=1)
                        if not _t2_res.syntax_ok:
                            ledger.record_attempt(
                                wave=wave_idx, exp_idx=1, kind="fresh_recovery", strategy="fresh_context",
                                baseline_sha=best_sha, sha=_t2_res.commit_sha, tag=_t2_tag, verdict="rejected_syntax",
                                dead_end_reason="; ".join(_t2_res.syntax_errors)[:400],
                                files_changed=_t2_res.files_changed, wall_s=_t2_res.wall_s, cost_usd=_t2_res.cost_usd,
                                target_finding_ids=[_t2_fid],
                            )
                            ledger.record_recovery_action(
                                wave=wave_idx, trigger="trigger_2_fresh",
                                summary=f"Fresh-context fix for {_t2_fid} failed syntax verification",
                                finding_ids=[_t2_fid], owner_files=_t2_owners, outcome="rejected_syntax",
                            )
                        else:
                            _rec_critic_cmd = critic_command_override or build_claude_worker_command(
                                model=claude_model, max_turns=max(12, min(max_turns, 20)), effort="medium",
                                strict_mcp=True, mcp_config=".mcp.json", setting_sources="project,local", no_session_persistence=True,
                            )
                            _ab_out, _ab_info = recovery._fallback_compare_pair(
                                root, best_sha, _t2_res.commit_sha, wave=wave_idx, cmp_idx=1,
                                critic_cmd=_rec_critic_cmd, harness=harness,
                                timeout_s=review.timeout(critic_command_override, claude_model, False, None if deadline_ts is None else deadline_ts - time.monotonic()),
                                extra_env=extra_env, cancel_event=_CANCEL_EVENT, shared_node_modules=shared_nm,
                            )
                            ledger.record_invocation(
                                wave=wave_idx, agent_id=str(_ab_info.get("agent_id") or f"blind-ab-w{wave_idx}-1"),
                                kind="blind_ab", wall_s=float(_ab_info.get("wall_s") or 0.0),
                                cost_usd=float(_ab_info.get("cost_usd") or 0.0),
                                status="ok" if int(_ab_info.get("returncode") or 0) == 0 else "failed",
                            )
                            _record_recovery_spend("judge", float(_ab_info.get("cost_usd") or 0.0), int(_ab_info.get("tokens") or 0), "ok", f"fresh-ab {_ab_out}")
                            if _ab_out == "candidate" or loop_policy.valid_tie(_ab_out, _ab_info):
                                ledger.record_recovery_action(
                                    wave=wave_idx, trigger="trigger_2_fresh",
                                    summary=f"Selected fresh-context fix for {_t2_fid} after blind A/B ({_ab_out})",
                                    finding_ids=[_t2_fid], owner_files=_t2_owners, outcome="promoted",
                                )
                                _promote_isolated_winner(_t2_res, [_t2_fid])
                            else:
                                ledger.record_attempt(
                                    wave=wave_idx, exp_idx=1, kind="fresh_recovery", strategy="fresh_context",
                                    baseline_sha=best_sha, sha=_t2_res.commit_sha, tag=_t2_tag,
                                    verdict="tied" if _ab_out == "tie" else "rolled_back",
                                    dead_end_reason=f"blind A/B {_ab_out}", files_changed=_t2_res.files_changed,
                                    wall_s=_t2_res.wall_s, cost_usd=_t2_res.cost_usd, target_finding_ids=[_t2_fid],
                                )
                                ledger.record_recovery_action(
                                    wave=wave_idx, trigger="trigger_2_fresh",
                                    summary=f"Fresh-context fix for {_t2_fid} did not beat frozen best ({_ab_out})",
                                    finding_ids=[_t2_fid], owner_files=_t2_owners, outcome=_ab_out,
                                )
                    else:
                        ledger.record_recovery_action(
                            wave=wave_idx, trigger="trigger_2_fresh",
                            summary=f"Fresh-context agent produced no commit or hypotheses for {_t2_fid}",
                            finding_ids=[_t2_fid], owner_files=_t2_owners, outcome="no_change",
                        )

        ledger.save()
        control.save_wave(
            wave_idx, critique=critique, merged=merged_this_wave, stale_waves=stale_waves, promoted_wave=promoted_wave,
            outcomes=contributions(w_summary),
        )
        if rollback_failed:
            stop_reason = "rollback_failed"
            break
        if wave_checkpoint_dir is not None and merged_this_wave > 0:
            legacy_best = (
                {"score": best_score, "sha": best_sha, "wave": promoted_wave}
                if promotion_mode == "legacy_critic" and best_sha else None
            )
            export_wave(
                root,
                wave_checkpoint_dir,
                Path(db_path),
                wave_idx,
                last_critique,
                float(w_summary["guardrails"].get("swarm_spent_usd") or 0.0),
                merged_total,
                legacy_best=legacy_best,
                best_sha=best_sha or None,
                promoted_wave=promoted_wave,
                promotion_mode=promotion_mode,
                best_critique=best_critique,
                stale_waves=stale_waves,
                promotion_history=promotion_history,
                passed_public_requirements=sorted(passed_public_requirements),
                critic_spend_usd=cumulative_critic_usd,
                requirements_path=eff_requirements_path,
                scratchpad_path=eff_scratchpad_path,
                spend_log_path=eff_spend_log,
                experiments_path=eff_experiments_path,
                run_id=eff_run_id,
                board_db_bytes=board_db_bytes,
                receipts=control.receipts(), allow_overwrite=True,
            )

        # Early-stop / autonomous loop exit checks
        non_retired_reqs = [r for r in requirements_ledger if r.get("status") != "retired"]
        all_reqs_green = bool(non_retired_reqs) and all(r.get("status") == "passing" for r in non_retired_reqs)
        _apply_new_limits()
        person_is_waiting = _person_is_waiting() or bool((critique or {}).get("comparison_pending")) or (reset_baseline and (best_critique or {}).get("basis") != basis)
        if not person_is_waiting and all_reqs_green and (critique is None or critique.get("score") is not None or promotion_mode == "external_gate") and (
            (promotion_mode == "external_gate" and promotion is not None and promotion.get("promoted"))
            or (promotion_mode != "external_gate" and (critique is None or not (critique.get("glitches") or critique.get("lane_tasks"))))
        ):
            stop_reason = "all_requirements_passing"
            break
        if not person_is_waiting and critique is not None and critique.get("score") is not None and target_score is not None and best_score >= float(target_score):
            dg_cur = critique.get("decision_grade") or {}
            if dg_cur.get("primary_failing_lane") == "none" or len(critique.get("glitches") or ()) <= 1:
                stop_reason = "target_score_reached"
                break
        spent_usd = max(
            float((w_summary.get("guardrails") or {}).get("swarm_spent_usd") or 0.0),
            _current_total_spend_usd(),
        )
        if max_swarm_usd > 0 and spent_usd >= float(max_swarm_usd) * 0.92 and wave_idx < eff_max_waves:
            stop_reason = "usd_budget_reached"
            break
        if (
            plateau_recovery
            and not blind_incomplete
            and not person_is_waiting
            and loop_policy.reassess(stale_waves, reassess_threshold, ledger.reassessments_used, max_reassessments)
            and wave_idx < eff_max_waves
            and not _CANCEL_EVENT.is_set()
            and not _budget_exceeded()
            and not _wall_budget_exceeded()
        ):
            _reassess_base = best_sha or _git(root, "rev-parse", "--verify", f"{integration_branch}^{{commit}}").stdout.strip()
            _reassess_cmd = critic_command_override or worker_command_override or build_claude_worker_command(
                model=claude_model, max_turns=max(1, min(max_turns, 8)), effort="medium",
                strict_mcp=True, setting_sources="project,local", no_session_persistence=True,
            )
            _reassess_specs = [
                recovery.IsolatedExperimentSpec(
                    agent_id=f"w{wave_idx}-reassess-{ledger.reassessments_used + 1}",
                    task=recovery.build_trigger4_reassess_prompt(root, ledger, ref=_reassess_base or "HEAD"),
                    command=_reassess_cmd,
                    timeout_s=min(worker_timeout_s, 240.0),
                    read_only=True,
                )
            ]
            _r4_rem = _remaining_recovery_usd()
            if _r4_rem is None or _r4_rem > 0.0:
                ledger.reassessments_used += 1
                _r4_res_list = recovery.run_isolated_experiments(
                    root, _reassess_base, _reassess_specs,
                    run_id=eff_run_id, harness=harness, shared_node_modules=shared_nm,
                    extra_env=extra_env, max_concurrency=1, remaining_usd_budget=_r4_rem,
                    cancel_event=_CANCEL_EVENT, paprika_bin=paprika_bin, run_tests=False, verify_syntax=False,
                )
                _r4_res = _r4_res_list[0] if _r4_res_list else None
                _r4_parsed = recovery.parse_reassessment_output(_r4_res.stdout if _r4_res else "")
                if _r4_res is not None:
                    ledger.record_invocation(
                        wave=wave_idx, agent_id=_r4_res.agent_id, kind="recovery",
                        wall_s=_r4_res.wall_s, cost_usd=_r4_res.cost_usd,
                        status="ok" if _r4_res.returncode == 0 else "failed",
                    )
                    _record_recovery_spend(
                        "recovery", float(_r4_res.cost_usd or 0.0), _r4_res.tokens,
                        "ok" if _r4_res.returncode == 0 else "failed",
                        f"reassess action={_r4_parsed['action']}",
                    )
                ledger.record_recovery_action(
                    wave=wave_idx,
                    trigger="trigger_4_reassess",
                    summary=_r4_parsed.get("diagnosis") or f"Reassessment chose {_r4_parsed['action']}",
                    outcome=_r4_parsed["action"],
                    extra={"drop_tracks": _r4_parsed.get("drop_tracks") or []},
                )
                if _r4_parsed["action"] == "competing_experiments" and _r4_parsed.get("experiments") and best_sha:
                    _run_competing_and_promote(_r4_parsed["experiments"], finding=None)
                elif _r4_parsed["action"] == "pivot":
                    stale_waves = 0
                    pending_pivot_assignments = list(_r4_parsed.get("assignments") or []) or [
                        {"owner_files": [], "task": _r4_parsed.get("diagnosis") or "Try a structurally different approach."}
                    ]
                else:
                    ledger.save()
                    stop_reason = "plateau_reassessed_stop"
                    break
                ledger.save()
        if (
            not person_is_waiting
            and (loop_mode or eff_max_waves > 2)
            and stale_waves >= eff_plateau
            and (not plateau_recovery or ledger.reassessments_used >= max(0, int(max_reassessments)))
            and wave_idx < eff_max_waves
        ):
            stop_reason = "plateau_stopped"
            break

    final_result: dict[str, Any] = {
        "repo_root": str(root),
        "workers": n_workers,
        "staged_wave1": bool(staged_wave1 and n_workers >= 4),
        "wave2_mode": wave2_mode,
        "loop_mode": loop_mode,
        "style_skills": list(eff_style_skills),
        "preproduction": preprod_summary,
        "pending_requests": len(control.unread()),
        "starting_check": starting_check,
        "starting_blocker": starting_blocker,
        "waves_completed": len(wave_reports),
        "promotion_mode": promotion_mode,
        "board_backend": board_backend,
        "last_coach_score": last_coach_score,
        "stop_reason": stop_reason,
        "best_score": best_score if best_score >= 0 and (best_critique or {}).get("review_kind") != "selective" else None,
        "best_sha": best_sha,
        "promoted_wave": promoted_wave,
        "promotion_history": promotion_history,
        "board_db_bytes": _compute_board_db_bytes(db_path),
        "run_id": eff_run_id,
        "experiments_path": str(eff_experiments_path),
        "metrics": ledger.metrics(),
        "requirements_path": str(eff_requirements_path),
        "scratchpad_path": str(eff_scratchpad_path),
        "requirements_summary": _requirements_summary(requirements_ledger),
        "test_cmd": eff_test_cmd,
        "waves": wave_reports,
    }
    ledger.save()
    for row in wave_reports:
        row["contributions"] = contributions(row["swarm"])
    report_md = _write_swarm_report_md(root, final_result)
    final_result["report_md_path"] = str(report_md)
    return final_result


def build_structural_repair_tasks(
    wave: int,
    mismatches: Sequence[Mapping[str, Any]],
    *,
    model: str | None = None,
    max_turns: int = 6,
) -> list[WorkerTask]:
    """Build focused caller-repair WorkerTasks for late-landing structural contract mismatches."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for item in mismatches:
        caller = str(item.get("caller") or "").strip()
        if caller:
            grouped.setdefault(caller, []).append(item)
    if not grouped:
        return []
    command = build_claude_worker_command(
        model=model,
        max_turns=max(1, int(max_turns)),
        effort="medium",
        strict_mcp=True,
        setting_sources="project,local",
        no_session_persistence=True,
    )
    tasks: list[WorkerTask] = []
    for idx, caller in enumerate(sorted(grouped), start=1):
        items = grouped[caller]
        bullet_lines = "\n".join(
            f"- Provider `{m['provider']}` symbol `{m['symbol']}`: {m['detail']}"
            for m in items
        )
        check_hint = (
            f"Use `node --check {caller}`"
            if caller.endswith((".js", ".mjs"))
            else f"Use `python3 -m py_compile {caller}`"
            if caller.endswith(".py")
            else "Syntax-check your file"
        )
        providers = ", ".join(sorted({f"`{m['provider']}`" for m in items}))
        tasks.append(
            WorkerTask(
                agent_id=f"w{wave}-repair-{idx}",
                branch=f"swarm/w{wave}-repair-{idx}",
                paths=(caller,),
                command=command,
                task=(
                    f"Structural contract repair for wave {wave}. You own ONLY `{caller}`.\n"
                    f"A peer hub contract landed on integration after `{caller}` and introduced these call-shape mismatches:\n"
                    f"{bullet_lines}\n"
                    f"Read {providers} and `{caller}`, update ONLY `{caller}` so its call(s) match the landed signature "
                    f"(do not edit the provider or add compatibility shims), {check_hint}, and commit only `{caller}` on your branch."
                ),
                timeout_s=180.0,
            )
        )
    return tasks


def run_paprika_swarm(
    repo_root: Path | str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run multi-wave Paprika Swarm while keeping `SWARM_DECISION_ADMIN_TOKEN` out of child environments."""
    popped = os.environ.pop("SWARM_DECISION_ADMIN_TOKEN", None)
    if kwargs.get("decision_admin_token") is None and popped is not None:
        kwargs["decision_admin_token"] = popped
    try:
        return _run_paprika_swarm_impl(repo_root, **kwargs)
    finally:
        if popped is not None:
            os.environ["SWARM_DECISION_ADMIN_TOKEN"] = popped
