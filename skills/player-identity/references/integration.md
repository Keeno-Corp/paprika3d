# Integrate and verify player identity

## three.js / web

Initialize outside the render loop and before telemetry starts. The guest path is local and does not need a network or auth provider. Use HTTPS (localhost also works) for Web Crypto. Use one identity instance per running app; Web Locks serializes first boot between same-origin tabs where available. Else, don't concurrently initialize a fresh installation. Storage failure rejects rather than minting IDs that would change each launch: let gameplay continue with telemetry, purchases and push disabled, and offer retry.

```ts
import { openPlayerIdentity } from "./player-identity.ts";
import { createPostHogTransport, TelemetryClient } from "./telemetry.ts";

const identity = await openPlayerIdentity({ storage: localStorage });
const telemetry = new TelemetryClient({
  identity, storage: localStorage, platform: "web", appVersion,
  transport: createPostHogTransport({ apiKey: posthogProjectKey }),
});
await telemetry.init();
telemetry.startAutoFlush();
// Start the game here. Call telemetry.stopAutoFlush() when unmounting the app.
```

If game telemetry has already shipped, pass its **existing storage** to identity and set `legacyInstallIdKey: "<telemetry storagePrefix>:install_id"` (default `paprika_telemetry_v1:install_id`) on upgrade. This adopts the original install UUID and preserves the cohort, experiments and offline queue. Use a different `storageKey` and telemetry prefix for each game hosted on the same origin. If an older game used custom non-UUID IDs, plan a migration before rollout; don't silently regenerate them.

## React + TypeScript + Capacitor

Install the matching major version of `@capacitor/preferences`, run `npx cap sync`, and add the Preferences plugin's required-reason API declaration to the iOS privacy manifest (see [Capacitor Preferences](https://capacitorjs.com/docs/apis/preferences)). In the app entry module, await a single bootstrap before rendering components or configuring analytics/store SDKs:

```tsx
import { Capacitor } from "@capacitor/core";
import { Preferences } from "@capacitor/preferences";
import { useSyncExternalStore } from "react";
import { capacitorIdentityStorage, openPlayerIdentity } from "./player-identity.ts";

const identity = await openPlayerIdentity({
  storage: Capacitor.isNativePlatform() ? capacitorIdentityStorage(Preferences) : localStorage,
  auth: gameAuth, // omit for guest-only games
});

export function usePlayerIdentity() {
  return useSyncExternalStore(identity.onIdentityChange, identity.getSnapshot);
}
```

Pass `identity` when constructing the game telemetry client and initialize it before mounting telemetry consumers. Use the telemetry skill's Capacitor storage and lifecycle adapters for its queue and background flush. On the native path, use the same Preferences group for both adapters, including migration. Neither adapter stores secrets.

## Optional sign-in, restore and deletion

- Implement `PlayerAuth` with your existing managed auth or backend. The provider UI is game-owned. On the server, verify proof with the provider's official SDK or OIDC flow (signature, issuer, audience, expiry and nonce as applicable; validate OAuth state and use PKCE). Resolve the verified provider issuer/subject to an internal opaque account ID (for example `acct_<random>`). Never trust an ID, claim or receipt sent from the client on its own, and never auto-link accounts by email. Linking another provider requires proof of both accounts.
- Return only the backend-confirmed `{ accountId }` from `restore` and `signIn`; return `null` for no valid session on restore, or a cancelled sign-in. Reject for provider/server errors; if restore cannot reach the backend at boot, keep playing as a guest and retry later. Use secure, HttpOnly cookies on web or a provider-supported secure session store on native, not identity storage. Invoke `restoreAccount()` on boot and when auth state is invalidated; validate supported account changes across tabs through your auth provider. Avoid account-only UI while revalidating. Disable competing auth buttons while an operation is pending.
- `signOut()` must invalidate the session and clear credentials through the adapter before the snapshot returns to guest, retaining `playerId`. On failure, report it and don't claim logout succeeded. Clear UI/cache and unbind account-specific push subscriptions on successful logout or account switch. On iOS, check [App Review Guidelines 4.8 and 5.1.1](https://developer.apple.com/app-store/review/guidelines/): when third-party/social login is used for the primary account, offer a qualifying equivalent login, typically Sign in with Apple, unless an exception applies. Game Center is optional for social features, not a substitute for verifying game accounts. If users can create accounts, provide in-app account deletion and revoke credentials as applicable.

## Analytics, purchases and push

Read the initial snapshot, then use `onIdentityChange` (returns an unsubscribe). `playerId` stays installation-scoped, not cross-device or guaranteed after clearing storage or reinstall. On PostHog's batch path, telemetry reads the current account at capture, not upload. Guest events keep the guest UUID; signed-in events use the server account ID, including across devices.

The first verified sign-in or session restore saves an immutable analytics link for this install. On the next track or flush, telemetry queues PostHog's `$identify` with the account as `distinct_id` and the guest UUID as `$anon_distinct_id`. The link uses a stable event UUID for deduplication across retries and restarts. Later sign-ins switch the ID of new authenticated events but never merge the same guest ID into another account. PostHog will still associate guest events sent after logout with the first account because the guest UUID is stable. If shared-device guest activity must stay separate, omit `getLinkedAccountId` from the identity passed to telemetry. The stored link is not a login session. Gate telemetry with the game's privacy policy, and don't run a separate PostHog SDK identity path.

Use `playerId` for installation-scoped RevenueCat App User ID, purchase correlation and push token registration. Treat it as public, pseudonymous data, not entitlement proof. Verify purchases and account ownership server-side; choose an explicit restore/transfer policy before enabling account-scoped entitlements or personalized push on shared devices. Do not persist or emit provider claims, tokens, receipts, email or push tokens in identity/analytics. Collect and retain pseudonymous IDs only under the game's applicable consent, privacy and deletion policy.

## Verify in the game

Run the shipped unit tests with mocked storage and auth. In three.js, test a clean profile, reload, two accounts on one install and one account across two profiles, with separate guest and account rows in the PostHog batch. Test offline queue recovery without relabeling old events. In Capacitor, run a sandbox/TestFlight build on device: cold restart, airplane mode, Apple sheet cancel/retry, session revocation, logout/account switch, purchase restore and push unbind. Check that analytics events, debug views and logs contain no secrets. Test account deletion in the sandbox before review.
