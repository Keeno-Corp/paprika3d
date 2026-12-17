---
name: playable-ads
description: Build an HTML5 playable ad from a brief and assets. Use for mobile interactive ads, offline single-file packaging, MRAID or store CTAs, and AppLovin, Unity Ads, ironSource, Google/AdMob, Meta, TikTok or Mintegral exports.
---

# Playable ads

1. Turn the brief into one short, representative action and a clear win or fail. Confirm target network(s), destination for each platform, and any campaign-specific limits. Use the supplied assets and keep their credits. Choose plain DOM/canvas or keep the project's engine (e.g. Phaser or three.js); use the smallest build that sells the mechanic.
2. Make the first action obvious, support touch and mouse, and fit portrait and landscape. No auto-click, network calls, or sound/timers before interaction. Put a clear install button after gameplay. Read [build and network notes](networks.md) and follow the [example game](example/game.js) for the ready, visibility, finish and click hooks. Bundle JS without imports or split chunks. Embed any assets the game loads from JS at build time.
3. With Python 3.9+, run the shipped packager at its installed path: `python3 <skill-dir>/playable.py pack dist/index.html --network applovin --out playable.html --store-url <https-store-url>`. It embeds HTML/CSS asset references, adds the chosen SDK bridge, and writes HTML or ZIP. Run `python3 <skill-dir>/playable.py check playable.html --network applovin` on the final upload. Repeat for each network.
4. Play the final HTML (extract it first if ZIP) in Chrome at phone sizes in both orientations. In paprika3d use `open`, `interact` and `look` when available. Check the first action, end state, no unexpected requests, no automatic CTA, and correct click in the network's own preview. Report each artifact, its size, and what you verified; static checks alone don't prove acceptance.
