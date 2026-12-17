---
name: referral-attribution
description: "Capture organic game referrals, UTMs, deep links and Android install referrers; add an early Meta ads conversion pipeline for three.js and React/TypeScript/Capacitor games."
---

# Referral attribution

1. Initialize [player-identity](../player-identity/SKILL.md), then pass it to [game-telemetry](../game-telemetry/SKILL.md). Join attribution on `install_id = playerId`, not the mutable PostHog `distinct_id`. Reuse the existing PostHog and R2 transports.
2. Copy [attribution.ts](templates/attribution.ts). Use one owned HTTPS landing route with campaign slugs (`utm_source`, `utm_medium`, `utm_campaign`, `utm_content`, `utm_term`) and optional opaque `ref`. Capture in three.js bootstrap or via Capacitor cold/warm app links. For Android installs, pass the Play Install Referrer query to the same collector.
3. Follow [integration and verification](references/integration.md). Capture only with consent. Keep raw URLs, click IDs and PII out of analytics and use a separate consent gate for advertising.
4. For web Meta ads, use [the server-only CAPI sender](templates/meta-conversions.server.ts) from verified conversions. Keep the access token in server secrets. Treat iOS SKAdNetwork / AdAttributionKit postbacks as aggregate, never per-player.
