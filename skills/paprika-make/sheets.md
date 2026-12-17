# The sheets: LOOK.md, CHARACTERS.md, DESIGN.md and the picture sheets

The brief phase writes these from the tagged references (`refs/01.jpg`, ... with their role and match-or-inspiration tag), `refs/study/STUDY.md` when the study subagent ran, and the person's answers. They sit at the project root beside `BRIEF.md` (beside `paprika-loop/PROMPT.md` in a loop), which names them in its `## Sheets` section. `LOOK.md` is always written; `CHARACTERS.md` when the request, the answers or the study notes name characters, creatures, vehicles or hero props; `DESIGN.md` for a game. A scene rebuilt 1:1 from pictures skips `LOOK.md`: the pictures are its sheet, and `builder-scene.md` reads them with `reference`.

**A sheet that already exists is the person's.** It is read and added to at its end, never replaced or rewritten. A `DESIGN.md` gets `## Decisions` and `## Decision log` when it has none, and one `## Added by paprika-make` section holding the headings below that it does not cover (a doc with its own "Gameplay" heading gets no "Core loop"); the brief's Must have lines cite the person's own headings. A design doc the person pastes or names elsewhere (an export, a PDF, `docs/gdd.md`) is copied into `DESIGN.md` as given, with the same two sections added, and BRIEF.md names the original path. `LOOK.md` and `CHARACTERS.md` follow the same rule.

## The trace rule

Every line of a sheet ends with its trace in parentheses: the picture, its role, match or inspiration (`refs/01.jpg, style, match`), a study file (`study/02-trailer-f3.jpg`, `study/STUDY.md: trailer 1 audio note`), or `(builder's call)` when no picture is behind it. Palette hexes come from `reference` samples, never from memory: `reference` with `sample` at six to eight points per picture, and one `crop` with `grid` where a picture's layout matters. A study frame may be sampled for an inspiration line, and its trace says `study/`. Without the `reference` tool (the skill alone, no plugin), palette lines are marked `(not sampled)`.

## LOOK.md, the style sheet

One screen, at most about 40 lines:

```markdown
# Look: <title>
Board: refs/sheets/LOOK.png
## Palette
ground #5a4a3a · sky #d9c7a8 · hero #e04a2a · accent #2a9d8f · UI #f2efe6 on #1b1b1b   (refs/01.jpg style match: sampled at (120, 900), (640, 80); refs/03.jpg mood inspiration)
## Lighting
<key direction, colour, time of day, shadows soft or hard, fog or haze>   (refs/02.jpg, mood, inspiration)
## Materials
<roughness and metalness feel, texture scale, wear, flat or PBR>   (refs/01.jpg, style, match)
## Shape language
<proportions, edges, silhouette rule, poly density, what is exaggerated>   (study/02-trailer-f3.jpg)
## Camera
<type, FOV, height, follow, what it never shows>   (refs/04.jpg, layout, match)
## UI and type
<font class, size, HUD placement, colours from the palette, one rule for menus>   (builder's call)
## Sound mood
<instruments, sfx character, silence>   (study/STUDY.md: trailer 1 audio note)
## Assets
style: low-poly · maxTris 5000 · asked · sources: library, web, generate (meshy), code
## Avoid
<what the references rule out>
## Checks
1. Sky sampled at top centre of the opening look within 30/255 of #d9c7a8.
2. The hero is the warmest object on screen (look's Subject line names it).
3. One key light with soft shadows; no `Lighting:` fault line.
4. HUD text in the top left, UI colour, readable at 1280 × 800.
```

**The Checks** are three to five lines, each verifiable with one `look` (`sample` at pixels, its `Subject`, `Lighting:` and `Surfaces:` lines) or one `interact`. They are what the critic and a loop's judge hold the page to, so each names the look and the number that shows it.

**Picking a bundled art style by eye:** Read `${CLAUDE_PLUGIN_ROOT}/skills/threejs-game/media/styles-sheet.jpg` to compare all 14 bundled art styles side by side before writing `LOOK.md` when the request asks for a stylized look.

**A paper look.** When the request or its pictures ask for papercraft, a pop-up book, a paper diorama or cut paper, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/papercraft/SKILL.md` (outside Claude Code, `../papercraft/SKILL.md`): its section 3 spec fills these headings, its laws give the Checks, the build starts from its `popup-3d` template, and the Assets line is `code`, since every piece is a printed card.

**A pixel-art or toon diorama look.** When the request or its pictures ask for pixel art, a 16-bit or retro 3D look, cel-shaded, toon or outlined illustrated 3D, or a miniature, diorama or tiny staged scene with little people, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/pixel-diorama/SKILL.md`: ask its look question (pixel, stroked-toon or pixel-stroke) and sourcing question once, copy the renderer for that look from its `templates/`, and check frozen moments with `look` `sheet` through its `window.__game` bridge (`example/` shows all three looks).

**An ink look.** When the request or its pictures ask for an engineering drawing, ink line work, a hand-drawn or blueprint style, a drafting sheet or a "how it works" cutaway, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/inkworks/SKILL.md` and `${CLAUDE_PLUGIN_ROOT}/skills/inkworks/references/look.md`: light grey toon parts with ink outlines on white grid paper, hidden-line housings and numbered balloon labels.

**A PS1 look.** When the request or its pictures ask for PS1, PSX, PlayStation 1, retro 3D, low-poly horror, vertex wobble, affine textures or dithered low-res 3D, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/psx-lowpoly/SKILL.md`: the PSX pipeline from `${CLAUDE_PLUGIN_ROOT}/skills/psx-lowpoly/templates/psx/` at the period resolution, models within its triangle budgets (`${CLAUDE_PLUGIN_ROOT}/skills/psx-lowpoly/templates/lowpoly.js` builds them in `model_run`).

**A painted look.** When the request or its pictures ask for painterly, painted, watercolour, gouache, oil paint, storybook or picture-book painting, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/painterly/SKILL.md`, and the page starts from `${CLAUDE_PLUGIN_ROOT}/skills/painterly/templates/painterly.js`: the scene is drawn through its pass, with textured surfaces for it to paint and the HUD in HTML.

**A Ghibli or anime look.** When the request or its pictures ask for Ghibli, Miyazaki-like, an anime landscape or countryside, painted skies and clouds, or cel-shaded anime characters in a world, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/ghibli-anime/SKILL.md`: the sky, toon patch, grass, ink and post kit from `${CLAUDE_PLUGIN_ROOT}/skills/ghibli-anime/templates/ghibli/`, ink outlines on characters and buildings (not the land), and `${CLAUDE_PLUGIN_ROOT}/skills/ghibli-anime/media/hill-meadow.jpg` as the bar the first frame is compared against.

**A 2D lit pixel-art look.** When the request or its pictures ask for 2D pixel art, a 16-bit side-scroller, platformer or top-down pixel game, a layered parallax pixel scene, 2D deferred pixel lighting, a pixel animation/loop or a pixel UI screen (as opposed to a rotatable 3D pixel diorama), LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/pixelcore/SKILL.md`: scaffold the project with `${CLAUDE_PLUGIN_ROOT}/skills/pixelcore/scripts/new-project.mjs` onto its zero-dependency WebGL2 engine (`${CLAUDE_PLUGIN_ROOT}/skills/pixelcore/assets/engine/`), inspect its `albedo`, `normal`, `light` and `occluder` views through `window.__game` (`__px`), and compare against `${CLAUDE_PLUGIN_ROOT}/skills/pixelcore/assets/gallery/made-with-engine/clocktower-interior-dusk.png` and `${CLAUDE_PLUGIN_ROOT}/skills/pixelcore/assets/gallery/made-with-engine/glasshouse-afternoon.png`.

**An ASCII art look.** When the request or its pictures ask for ASCII art, living ASCII, directional ASCII shaders, terminal or character-rendered 3D, or animating a still image into a swaying looping ASCII video, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/living-ascii/SKILL.md`: start from `${CLAUDE_PLUGIN_ROOT}/skills/living-ascii/templates/image-loop/` for still-image strand loops or `${CLAUDE_PLUGIN_ROOT}/skills/living-ascii/templates/scene-3d/` and `${CLAUDE_PLUGIN_ROOT}/skills/living-ascii/templates/ascii/ascii-pass.js` for 3D three.js scenes, keep `renderer.setPixelRatio(1)` and HTML HUDs, and inspect rotated 5x7 glyphs with `look` `zoom` and `KeyM` (`ascii`/`flow`).

**A 1-bit dithered look.** When the request or its pictures ask for *Obra Dinn*, 1-bit monochrome, ordered Bayer dithering, Game Boy, Macintosh 1-bit or amber CRT shading, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/dither-1bit/SKILL.md` and the scene runs through `${CLAUDE_PLUGIN_ROOT}/skills/dither-1bit/templates/dither-pass.js` at `renderer.setPixelRatio(1)` with strong rim light and value separation.

**A cross-hatched or engraved look.** When the request or its pictures ask for pen-and-ink cross-hatching, woodcut, copperplate engraving or graphite sketching (as opposed to `inkworks`'s technical CAD drafting), LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/crosshatch-sketch/SKILL.md` and the scene runs through `${CLAUDE_PLUGIN_ROOT}/skills/crosshatch-sketch/templates/crosshatch-pass.js`.

**A comic or halftone look.** When the request or its pictures ask for Spider-Verse, comic book, pop art, manga or Ben-Day halftone dots with bold ink outlines and stepped motion, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/comic-halftone/SKILL.md` and the scene runs through `${CLAUDE_PLUGIN_ROOT}/skills/comic-halftone/templates/comic-pass.js`.

**A voxel look.** When the request or its pictures ask for MagicaVoxel, chunky voxel worlds or voxelized 3D models with baked crease ambient occlusion, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/voxel-art/SKILL.md` using `${CLAUDE_PLUGIN_ROOT}/skills/voxel-art/templates/voxel.js` (`VoxelGrid`, `voxelizeMesh`, `buildVoxelMesh`).

**A Moebius or Sable look.** When the request or its pictures ask for Moebius, *Sable*, *Journey* or European bande dessinee desert cel shading with hand-inked outlines and shadow hatching, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/moebius-sable/SKILL.md` and the scene runs through `${CLAUDE_PLUGIN_ROOT}/skills/moebius-sable/templates/moebius-pass.js`.

**A claymation look.** When the request or its pictures ask for stop-motion claymation, plasticine, Aardman / Wallace & Gromit or handmade miniature clay, LOOK.md is written from `${CLAUDE_PLUGIN_ROOT}/skills/claymation/SKILL.md` using `${CLAUDE_PLUGIN_ROOT}/skills/claymation/templates/clay.js` (`applyClayMaterial`, `steppedTime`, `ClayTiltShiftPass`).

**Procedural 3D asset building.** When `asset_search` lacks a needed tree, building, rock, dungeon/WFC layout, articulated creature or hard-surface prop, pull from the matching generator skill instead of rough primitives: `${CLAUDE_PLUGIN_ROOT}/skills/ez-tree/SKILL.md` for species trees and foliage, `${CLAUDE_PLUGIN_ROOT}/skills/procedural-buildings/SKILL.md` for modular multi-story buildings, `${CLAUDE_PLUGIN_ROOT}/skills/procedural-worlds/SKILL.md` for Delaunay/MST dungeons and Wave Function Collapse tile villages, `${CLAUDE_PLUGIN_ROOT}/skills/procedural-ik/SKILL.md` for zero-rig analytic IK creatures, `${CLAUDE_PLUGIN_ROOT}/skills/procedural-rocks/SKILL.md` for erosion rocks, cliffs and MarchingCubes SDF arches, and `${CLAUDE_PLUGIN_ROOT}/skills/prop-craft/SKILL.md` for parametric hard-surface props with procedural PBR maps.

**A `(builder's call)` line is where a page comes out like every other.** Two agents given one brief draw nearly the same page, and these came back on briefs that did not ask for them: a warm key light under pale blue haze; neon magenta and cyan on near-black for an arcade subject; dark translucent rounded panels, pill buttons and a small caption of the controls along the bottom edge; Trebuchet MS. They are defaults, not bans: a picture, the person's words or the subject can call for any of them. A `(builder's call)` line that lands on one with nothing behind it has not been decided yet.

**The Assets line** is the answer to the asset style question, mapped onto `asset_search`'s filters for every search in the project:

| Answer | `asset_search` filters | Words for web searches and generation prompts |
|---|---|---|
| low-poly | `style: "low-poly"`, `maxTris: 5000` | "low poly" |
| stylized or toon | `style: "stylized"`, then `"toon"` | "stylized", "toon" |
| realistic PBR | `style: "realistic"`, then `"scanned"` | "realistic PBR" |
| voxel or PS1 | `style: "voxel"`, then `"low-poly"` with `maxTris: 2000` | "voxel", "PS1 low poly" |
| a mix | no style filter; the reference crop ranks | the thing's own words |

The library ranks detailed models first (scans, PBR packs, the Hugging Face and Objaverse imports) and blocky ones last: the low-poly game kits (Kenney, KayKit) and anything low-poly, voxel or pixel art. A low-poly or voxel Assets line, or the request's own "low poly", "flat shaded" or "voxel", is what turns that round, through the `style` filter or the words in the query. So a mech, a car, a zombie or a prop gets a detailed model unless the look asks for blocky.

Textures and HDRIs follow the same line. When the answer and the tagged pictures disagree (the person said realistic, the pictures are flat shaded), one line in the reply says so, and the answer stands.

## CHARACTERS.md, the character and key-prop sheets

One section per character, creature, vehicle or hero prop, in the order the game needs them:

```markdown
## Fox courier (player)
Role: the player; reads at a glance against the snow.
Silhouette: long low body, big tail, pointed ears; 1.2 units long, 0.6 tall, head 1/4 of the length.
Colours: body #e04a2a (palette hero), belly and tail tip #f2efe6, paws #1b1b1b.
Materials: matte, flat shading, no texture; the tail catches rim light.
Animation: idle breathes (scale y 2%, 1.5 s); run bobs 0.05 at 6 Hz, tail trails one frame behind; hit flashes white 100 ms.
Source: library 3f9a… · "Low Poly Fox" by Jane Doe · CC BY · picked by person (2026-10-30); searched "low poly fox" with image refs/02.jpg crop [300, 200, 700, 600].
Refs: refs/02.jpg (style, match), study/01-gameplay-f2.jpg (proportions, inspiration).
Turnaround: refs/sheets/fox-courier.png (generated, fal nano-banana edit) · refs/sheets/fox-courier-model.png (model_look, added by the build)
## Picked by the builder
<props the sheets do not name: one line each, its source and why>
```

**The Source line** takes one of these forms:

- `library <id> · <name> by <author> · <licence> · picked by person (<date>)`, the author from the hit's attribution
- `web <file URL> · <name> by <author> · CC BY (verified on <page URL>) · picked by person`

Check the author and source page on a CC BY library hit before picking, when available. A CC BY model's credit names its author: the Source line, and the `CREDITS.md` line the build writes for it (name, author, licence, file and page URL), which a published page carries. A CC0 model's author is named when the page gives one.
- `generated: meshy image-to-3d · from refs/02.jpg crop · about $0.40 · picked by person`
- `code: by design, a crate · picked by builder`
- a fallback, kept on the same line: `generated: tripo failed audit (open mesh) → library <id>`

`picked by builder` marks the builder's own choices. A choice the person changes later in CHARACTERS.md is read by the next session. **The Turnaround line** names a generated picture when the paid picture sheets ran; otherwise the build fills it with a `model_look` picture of the model or the `asset_search` contact sheet of the pick, saved under `refs/sheets/`, which the critic reads against the Silhouette and Colours lines.

## DESIGN.md, the design doc

For a game, and called the design doc everywhere: the file, its headings and its decisions. Its size follows what the person gives:

| The person gives | Design doc size | Extra questions |
|---|---|---|
| One line ("a little 3D game about a lighthouse keeper") | one screen: every section one or two lines, the builder's defaults named | up to 2 |
| A detailed request or full answers | one to three screens, each section filled from the answers | up to 2 |
| Their own design doc (a `DESIGN.md` in the project, a pasted doc, a file they name) | adopted: read, kept as written, Decisions and Decision log added | 0 to 1 |
| "Walk me through the design" or "a full design doc" | every section asked about, one question each, four to a call | up to 8, in two calls |

```markdown
# Design doc: <title>
## Core loop
## Controls
## Progression
## Win and lose
## Levels
## Feel
## Audio
## UI
## Decisions
Surfaced (asked, or to ask):
- Tone: cosy / tense / comic. Asked: cosy.
- Progression: three fixed levels / endless with a score. Asked: three fixed levels.
Left to the builder:
- Camera: follow or fixed isometric (recommended: follow, refs/04.jpg layout).
- Lives or a timer (recommended: a timer, matches the core loop).
## Decision log
2026-10-30 · tone · cosy · over tense, comic · person
2026-10-30 · camera · follow · over fixed isometric · builder, unasked (headless)
```

**A decision is asked** (AskUserQuestion, multiple choice with two to four choices drawn from the references and the study notes, the recommended one first; the two of a one-line or detailed request go in one call) when it changes what the game is and the request leaves it open: tone, the progression shape, the win condition, and for a request that sounds like an existing game, the one thing this game does differently. Everything else (camera, lives or a timer, level count, font) is left to the builder with a recommendation and logged as the builder's. The extra questions come after the usual ones; a request that decides everything, or a person who says to just build it, gets none. With no person present, every surfaced decision is taken as its recommended option and logged `builder, unasked`, and the Decisions section keeps the options not taken so the person can change one by editing DESIGN.md. A logged decision is part of the brief.

BRIEF.md's Must have list stays short and numbered; DESIGN.md is where each item is expanded, and a Must have line is a design doc section's first sentence, so the two never disagree.

## The picture sheets

**The free board.** Once LOOK.md is written, `sheet` with `pictures` (each tagged picture with the crop already read for LOOK.md and a label `refs/01.jpg · style · match`), `palette` (the sampled hexes with their names) and `notes` (one line of the camera and lighting words) composes `refs/sheets/LOOK.png`. No picture is read twice for it. Skip the PNG if the person declined the free board in local-only mode.

**The paid boards, with a key and a yes.** On a yes to the picture-sheet question, `sheet` with `provider`, `kind: "board"`, the same pictures and a prompt in the words of LOOK.md makes `refs/sheets/LOOK-board.png`, the one paid picture the brief waits for (seconds for most providers, at most 90 s). Then `kind: "turnaround"` once per CHARACTERS.md entry (up to four), with its reference crop and a prompt from its Silhouette, Colours and Materials lines ("front, side, back and three-quarter views of <thing> on a plain background, <colours>"): each starts a background job and returns at once, its picture lands in `refs/sheets/<thing>.png` during the build, and `sheet` with `check: true` says when each is done, before the critic starts. Each picture gets a `.json` beside it with the provider, model, prompt, inputs and price. A failure (a 4xx, a timeout, a provider outage) is one line in the reply or in `check`, the free board stands, and a failed turnaround's line is filled by the build as below: the brief never waits on a turnaround. A generated picture is made from the person's tagged `refs/` pictures, never from a study frame.

## Generated reference art, textures and models

- **Check billing first.** For API-backed generation run `sheet { cwd, check: true }`. The person's configured Claude plugin key for the selected provider takes precedence over environment keys. Use `FAL_KEY` (or `FAL_API_KEY`), `SCENARIO_API_KEY` and `SCENARIO_API_SECRET` (optional `SCENARIO_PROJECT_ID`), `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `OPENAI_API_KEY`, `MESHY_API_KEY`, or `TRIPO_API_KEY`. In Claude Code, set the provider and sensitive key via `/plugin configure paprika3d` (Scenario: `API_KEY:API_SECRET`). Never ask for a key in chat or write it to the project. Get approval for paid work and for the pictures sent to that provider; approval for sheets is not approval for more models or textures. With no approved generation path, keep the free board and free sourcing options.
- **Use the subscription when requested.** In signed-in Antigravity, use the native `generate_image` tool for creating or editing, with the image model Antigravity supplies. In signed-in Codex, use `$imagegen` and its native `image_gen` tool when available. Confirm plan or overage use and reference sharing before generating. Save the approved output in the same folders below and record the tool, prompt and references in LOOK.md or a note alongside it. If the native tool cannot return a file, ask the person to export it; do not switch to API billing without permission. `sheet` never uses the agent's plan sign-in.
- **Set the art direction before generating a batch.** In LOOK.md fix the palette, silhouette and proportions, material finish and scale, lighting, level of detail, and what to avoid. Generate one hero concept or board, review it against those rules, and record its path in LOOK.md once selected. Start with one asset and compare it in the actual scene before generating variants.
- **Reuse the anchor.** For original concept/reference art, `sheet { cwd, provider, kind: "concept", name, prompt, pictures }` saves in `refs/generated/`. Scenario, fal, `gemini` (Nano Banana 3) and `openai` (GPT Image 2) accept a text prompt without `pictures`. On follow-ups attach the approved board with `label: "style"` and any approved subject crop with `label: "subject"`. In the prompt state what to keep (e.g. palette, rounded silhouettes, matte clay) and what can vary. Never send `refs/study/` or unapproved web art; describe the resulting direction in your own words instead. Use unique names for iterations; reuse the provider, model and supported fal `seed` where helpful, not in place of the style picture.
- **Turn art into assets.** For `kind: "model"`, use one approved, isolated subject image with its shape clear, against a neutral background. Crop a single view out of a sheet, not the whole board. For `kind: "texture"`, ask for an evenly lit, tileable albedo swatch without baked shadows; test the repeat and material under the game's lighting. These land in `assets/generated/`; in Vite, import as a URL or move the approved runtime files into `public/assets/`. Keep reference art out of the runtime bundle.
- **Check before use.** Concept, texture, turnaround and model jobs run in the background; `check: true` in the same project reports the actual path or failure. Keep the sidecar JSON with its prompt, provider, model, input paths/crops/labels and seed when available. Match the render to the approved look and run `model_audit` and `model_look` for GLBs. If a job times out or fails, keep the stand-in or use the next approved source rather than paying for another job unasked.

## The picking round

After the sheets and before BRIEF.md, for up to four key items (the CHARACTERS.md entries, in order):

1. **Gather.** For each item, one `asset_search` with the Assets line's filters, `image` and `crop` where a tagged picture shows it, and `save: "refs/assets/<thing>.jpg"`. A character or creature that must take a pose the model does not come in (seated, holding something, walking) is searched with `rigged: true`: a hit whose line says neither `rigged` nor `animated` is a static mesh, a T-pose in its thumbnail is no sign of a skeleton, and such a hit is never recommended for that role. The web assets subagent (`assets.md`) has by then replied with its candidates; their thumbnails go on a second sheet, `sheet` with `pictures` and `out: "refs/assets/<thing>-web.jpg"`, labelled with the number, source and licence.
2. **Show.** Open the sheets in the system viewer in one command (`open refs/assets/*.jpg` on macOS, `xdg-open` on Linux, `start` on Windows) and name their paths in the reply.
3. **Ask once.** One AskUserQuestion call, one question per item (up to four items, so one call): *"Fox courier: where from? (recommended: library 3, the closest to refs/02.jpg)"*, the recommended option first, one option per source that has something to offer, two to four in all (code is always there, so a question never has one option): `library: <the hit's line>` (another number from the sheet can be typed), `web: <the candidate's line and licence>`, `generate with <provider> (about $<price>, <minutes> min) from refs/02.jpg's crop` (with a 3D key), `build in code`. The recommendation is the library when a hit is close to the reference crop and fits the style (a blocky kit hit fits a low-poly, flat-shaded or voxel look and no other), the web when the library has nothing close and a verified CC0 or CC BY candidate does, generation when the item is the hero, neither fits and a 3D key is there, and code for a simple shape the design names.
4. **Log.** Each answer becomes the item's Source line in CHARACTERS.md. "None of these", typed, gets one refined search for that item and one more question for it alone.

A request that decides everything, a person who says to just build it, or a one-line request (one sentence) on SKILL.md's quick path gets the sheets with no picking question: step 1 still runs, steps 2 and 3 do not, and each item takes its recommended source, logged `picked by builder`, except that a paid source is never taken unasked: where generation would be recommended, the item takes the next free one (library, web or code) and the reply's line on CHARACTERS.md says generation is there to ask for. Any other request gets steps 2 and 3, also when the library's hits look good enough to the builder: the person picks.

Library picks are downloaded by the build with `pick`; web picks are downloaded, converted when they are FBX or OBJ (`model_run` `load` then `save`), checked with `model_audit` and given the `height` from the sheet; generated models are made during the build, never in the brief (`sheet` `kind: "model"` starts the job and returns at once), then checked with `model_audit` and one `model_look` against the Silhouette line; a humanoid character made with a Meshy key adds `rig: true` (and `height` in metres), so the same job binds a skeleton and lands `<name>-rigged.glb` with walk and run clips (`<name>-walk.glb`, `<name>-run.glb`), each checked with `model_audit` and a clip played on the page with `interact`, and `shrink` just for oversized textures or download size. A model over the style's triangle budget gets `shrink: { triangles: N }` (decimation), or a lower-poly source when that costs the silhouette. A file that fails its check falls back to the next source in the recommendation order, and the Source line says so; code is the last fallback. The rest of the objects are the builder's: searched with the same filters, the picked assets as the style anchor, and logged under `## Picked by the builder`.

**The soft ask during the build.** The first time the build would make a character or key prop in code that the picking round did not cover, one AskUserQuestion call asks about all such things at once, one question per thing, batched with any other pending question: *"Get <thing> from a source instead of building it in code? It usually looks better. (recommended: library, 2 hits close to refs/03.jpg)"*, the options as above, the recommendation first. A call holds four questions, so a fifth thing and the rest go in one more call; a later batch comes when new key things appear, never one call per prop. On the quick path, and with no person present, there is no soft ask: the builder takes the recommended source when one is there, logs `picked by builder`, and goes on.

## What the sheets never do

A study reference shows how a quality is done; the page is never that game. No name, logo, character, level layout, music or sound of an existing game is recreated, and the sheets describe a style in their own words (palette, shape, light, timing), never as "like <game>" in anything the page shows. Study files stay in `refs/study/`, are never published, and are never copied into the page or `assets/`. In-game images come from licensed references, `asset_search` or approved generated runtime textures. Concept art is a reference, not a runtime texture.

## When it applies

Each section below is read when its case comes up, not with the rest of this file.

### After a yes to picture sheets

A yes is remembered for the person across projects: right after it, one `sheet` call with `remember: "yes"`. A later check's reply then says `Remembered:`, the question is dropped and picture sheets are made, logged `yes (remembered)`. A person who later says they don't want them gets `remember: "ask"`, and the next brief asks again.

The provider is asked in the next AskUserQuestion call, with the design decisions, never in the first batch. With one key found, nothing more is asked and that provider is used. With two to four, one option per provider, the recommended one first with its reason (the key check names it).

With no key found, repeat the setup line from `sheet { check: true }` once. Make the free LOOK.png without pausing the brief.

Without a 3D key, the asset style question's description leaves out the generation clause of the sources line, and the reply carries the check's line on connecting one, once.

### With no person, or without a tool

With no person present, the web search is off unless the request or the brief says to search the web, picture sheets are off, the style is taken from the request's words, and each is logged `unasked`; a request that gets no questions takes the same defaults. The reference subagent still runs when the request names no pictures, and every pick is kept unasked.

A client without AskUserQuestion asks the same lines in plain text with the first question and reads the reply; a reply that answers none of them counts as no.

Without the `sheet` tool (the skill alone, so no `asset_search` either), picture sheets are not offered, the sources line names building in code and the web, and the reference pick files themselves are opened in the system viewer in place of `picks.png`.

### The subagents

The study subagent replies with `refs/study/STUDY.md` and a paragraph of findings; nobody confirms its picks, since nothing in `refs/study/` is ever shown in the page or published. The web assets subagent replies with up to four licensed candidates per item for the picking round.

At the first batch CHARACTERS.md is not written yet, so the web assets subagent's items are the ones the request names or plainly needs ("a fox courier" and "parcels"). CHARACTERS.md may add to them later: a second web assets subagent starts for a key item the first did not cover, with that item alone, and replies before the picking round, or that item goes to the library and code.

Without an Agent tool, this session runs `study.md`'s steps itself, capped at 4 searches and 1 video, and `assets.md`'s with its API sources.

### Question edge cases

A question never has one option: one with a single choice gets a second ("Keep" and "Drop", or "Yes" and "No"). The reference picks: up to four are one question; five or six are two questions in the one call, split evenly (three and two, three and three), never one option alone; a single pick is one question, Keep / Drop.
