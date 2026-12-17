# React + TypeScript + Vite + Phaser

```sh
npm create vite@latest my-game -- --template react-ts
cd my-game
npm install phaser@3
npm run dev -- --host 127.0.0.1
```

Replace `src/App.tsx` with [App.tsx](../templates/App.tsx) and `src/index.css` with [index.css](../templates/index.css). Keep Vite's generated entry point. The example uses Phaser 3's Canvas renderer; switch to `Phaser.AUTO` if you need WebGL effects and check both GPU and fallback behavior you intend to support. Copy the design, not the demo's placeholder art.

Create the engine once per mount, with a stable parent and a cleanup that destroys the engine. Defer construction with a cancellable timer so React Strict Mode's setup/cleanup probe doesn't start a second engine. Don't defer construction to an animation frame: the harness pauses RAF until it sees the game or a renderer. React owns menus/settings/HUD; publish coarse events to React rather than reconciling all sprites each frame. Keep authoritative state in the scene and present React controls as semantic actions, not a second simulation. For PixiJS, keep its existing mount and ticker, but use the same test bridge and design rules.

Set the viewport meta tag in `index.html` as described in [touch and scaling](mobile.md).

Use Vite imports or stable paths under `public/` for art and audio. Keep source/licence credits. Pack atlases and preload only the first playable level. Do not put secrets in Vite env variables or the app bundle.
