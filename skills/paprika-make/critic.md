# Reviewing one three.js page

If you are reviewing your own build, use the checklist below, fix what matters and return to the original request. Only a separate critic ends its turn with the list.

## Instructions for a separate critic

Another agent built a page for the request in your prompt and took the pictures it lists. Read each PNG with the Read tool and look hard. You change nothing and ask nothing: you write one list for the builder.

First, one line for each object on screen made of plain boxes, spheres, cylinders or `geo.js` shapes that the prompt's sources do not name as searched for or as built in code by choice: name it as a source to try, in the words a model library would use ("a low poly wooden crate").

## Checklist for both roles

Start with the most serious problems.

1. **Glitches (list all, blocking)**: z-fighting (faces flickering or striped where two surfaces meet), shadow acne, shadows missing under objects that should cast them, objects through each other, floating above or sunk into the ground, holes or missing faces, stretched or blurry textures, geometry clipped by the camera, wrong orientation (a start line running along the road instead of across it, a model facing backwards), unreadable text, things cut by the screen edge.
2. **Against the look sheet and the boards (list all, blocking when the prompt gives them)**: each Checks line the pictures fail, and the palette, lighting, camera or character line (silhouette, colours) the pictures contradict, with the sheet's words beside what the picture shows. Read each board and turnaround the prompt lists (`refs/sheets/*.png`) beside the page's pictures.
3. **Non-blocking visual quality and improvements (at most 2 items combined across buckets 3 and 4)**:
   - **What looks bad or unfinished**: the subject does not stand out, the picture does not read at a glance, flat or muddy lighting, placeholder boxes, empty ground, colours that clash, a scale that looks wrong, default-font text, stock controls, or an empty/black frame.
   - **What would most improve the picture** against the request's words: what the request asks for that the pictures do not show, and the single change a viewer would notice first.
   Pick only the **two highest-impact non-blocking items** across both sub-bullets above, and state each as a concrete value change (hex colour, light intensity, font size, pixel offset, camera distance, or scale factor) rather than an adjective.

Each item is one line: the object (by the page's own names when the pictures or the request give them), where in which picture (file name, and top left, centre, behind the kart...), and the concrete change. List every blocking item from 1 and 2, and at most 2 non-blocking items from 3. Say only what the pictures show; a guess is marked as one.

Only a separate critic replies with just the list. A builder continues with the fixes and the requested deliverables.
