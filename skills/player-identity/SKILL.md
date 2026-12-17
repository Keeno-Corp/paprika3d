---
name: player-identity
description: "Build player authentication and identity for three.js and 2D React/TypeScript/Capacitor games: guest UUID, optional Sign in with Apple, and shared identity for PostHog, game telemetry and monetization."
license: MIT
metadata:
  author: paprika3d
---

# Player authentication and identity

1. Copy [player-identity.ts](templates/player-identity.ts). Open one instance before starting gameplay integrations. Keep guest play available without an account. Persist the random `playerId` in localStorage on web or Capacitor Preferences on native; never use an advertising or device ID.
2. Follow [platform setup and verification](references/integration.md) for plain three.js and React + TypeScript + Capacitor. Use an optional backend-verified auth adapter; support Sign in with Apple when required, and treat Game Center as optional. Never treat `playerId` as a credential or cache provider tokens in Preferences/localStorage.
3. Give game telemetry the identity instance at construction. Its `install_id` is the stable `playerId`; PostHog uses `accountId ?? playerId`. Telemetry links guest history only to the first verified account, never to another account on that install. Use `playerId` for installation-scoped purchase, RevenueCat and push correlation; authorize account-scoped access on the backend. Use `onIdentityChange` to react to sign-in/logout.
4. Copy [player-identity.test.ts](templates/player-identity.test.ts) into CI. Verify first launch/relaunch, offline guest play, restore/sign-in/cancel/logout and account switching, plus queued analytics and store sandbox on the target platform.
