# Build and verify a playable

The exporter deliberately emits one self-contained HTML document per target. A ZIP wraps that HTML when the chosen profile calls for it. This is an offline-first subset of the upload formats, not a validator for every format a network accepts.

| Profile | Output | Maximum upload bytes | Bridge |
| --- | --- | ---: | --- |
| `applovin` | HTML | 5,000,000 | MRAID 2.0; injected by host; `mraid.open(url)` |
| `unity` | `index.html` | <5,000,000 | MRAID 3.0; injected by host; `mraid.open(url)` |
| `ironsource` | HTML | 5,000,000 | MRAID 2.0 playable profile; SDK-resolved `mraid.js`; `mraid.open(url)` |
| `google`, `admob` | ZIP with root `index.html` | 5,000,000 | Google Ads App campaigns (including AdMob inventory); `ExitApi.exit()` |
| `meta` | HTML | 5,000,000 | Host `FbPlayableAd.onCTAClick()`; no MRAID required |
| `tiktok` | ZIP with root `index.html` and `config.json` | <5,000,000 | TikTok SDK; `window.openAppStore()`; no MRAID |
| `mintegral` | `Name.zip` containing `Name/Name.html` | 5,000,000 | Host `gameReady()`, `gameEnd()`, `install()` |

Use the [AppLovin preview](https://p.applov.in/playablePreview?create=1), [Unity Ads specs](https://docs.unity.com/en-us/grow/acquire/creatives/playable/specifications), [Google Ads specs](https://support.google.com/google-ads/answer/9981650), [Meta specs](https://www.facebook.com/business/help/412951382532338), [TikTok specs](https://ads.tiktok.com/help/article/playable-ads?lang=en), and [Mindworks tester](https://www.playturbo.com/playable-tool) before upload. The ironSource profile is for self-contained playable uploads, not the [ironSource Exchange MRAID tag placement](https://docs.unity.com/en-us/grow/programmatic/ironsource-exchange/mraid-specifications-guidelines) with different requirements. Confirm the format, size and bridge with the actual campaign portal, especially for mediated or account-specific placements. Google also accepts other configurations and Meta also offers ZIP uploads; this exporter picks one format per profile.

## Build input

Use a UTF-8 HTML document with a head, viewport, and a built script. Keep all input files beneath its directory. The packager inlines classic scripts or a bundled module, stylesheets, CSS `url()`, and common HTML resource attributes. It drops build preload hints. It does not build your JS or find URLs computed at runtime: bundle loaders, textures, audio, fonts and models to data or blob URLs in advance; bundle CSS imports, and replace responsive image sources with a single embedded image. Minify JS/CSS upstream and check the byte size after base64 expansion. Don't put any other SDK references, external tracking, direct store links, custom close buttons or third-party requests in your input.

The injected `window.playableAd` bridge provides:

- `ready(start, onVisibility)`: register once the DOM and essential assets are loaded; the first visible state calls `start` once. Use `onVisibility(visible)` to pause/resume play and mute when hidden. Start gameplay timers and audio only after user interaction. Mintegral signals `gameReady` and waits for host `gameStart`.
- `finish()`: signal a terminal gameplay state. Show the end-card button then; for Unity the store redirect must follow gameplay.
- `install(event)`: pass the real click event from a dedicated CTA button. The bridge does not navigate outside the network host in local preview. The MRAID profiles require `--store-url` (HTTPS): produce separate OS-specific outputs if destinations differ. For other profiles set the destination in the campaign portal.

`--orientation both|portrait|landscape` changes Google and TikTok metadata, not the CSS. Always play-test the advertised orientations, including resize and hide/show. For Unity and AppLovin, make one responsive build for both. Verify SDK callbacks, no requests other than the exact host script (where applicable), fast loading and an explicit store click in the network preview. The checker is static: computed URLs, timing, viewability behavior and device compatibility require browser/SDK testing.

## Tiny example

From this skill directory, run `python3 playable.py pack example/index.html --network applovin --out /path/to/output/playable.html --store-url https://example.com/install` and then `python3 playable.py check /path/to/output/playable.html --network applovin`. Open the packaged HTML, catch three comets and verify the button appears only after the last one. Replace the placeholder URL before using the template in a campaign.

## References and licensing

The workflow takes its shape from [lapukhou/plugin-playable-ads](https://github.com/lapukhou/plugin-playable-ads/blob/HEAD/LICENSE) (MIT); the per-target build/bridge split and pack formats were informed by [smoudjs/playable-sdk](https://github.com/smoudjs/playable-sdk/blob/HEAD/LICENSE) and [smoudjs/playable-scripts](https://github.com/smoudjs/playable-scripts/blob/HEAD/LICENSE) (both MIT). The local play-through is a workflow idea, not code or text from [blyth-ai/playable-kit](https://github.com/blyth-ai/playable-kit/blob/HEAD/LICENSE) (PolyForm Shield 1.0.0). No upstream source, text, assets or dependencies are bundled.
