# Game overview in PostHog

Use PostHog's built-in web dashboard rather than hosting a second site. Give viewers dashboard access through the PostHog project. Use a **dedicated production PostHog project per game** and separate test projects: the telemetry envelope does not have a game discriminator, so a second dashboard in the same project would still read the first game's events. This script provisions the overview; PostHog reads fresh data from the existing event pipeline.

From the repository root (or use the equivalent path in the installed skill):

```sh
bun skills/game-telemetry/scripts/posthog-dashboard.ts --game my-game --name "My Game" --dry-run
# After reviewing the printed spec, configure the environment and omit --dry-run:
bun skills/game-telemetry/scripts/posthog-dashboard.ts --game my-game --name "My Game"
```

The preview prints JSON and needs no credentials or network. For a live sync, inject `POSTHOG_PERSONAL_API_KEY` using your secret manager (scopes `dashboard:read`, `dashboard:write`, `insight:read` and `insight:write`, scoped to the target project). Set `POSTHOG_PROJECT_ID` to its numeric ID and `POSTHOG_HOST` to its HTTPS app origin (defaults to `https://us.posthog.com`; EU: `https://eu.posthog.com`). Do not use the ingestion host or the client-side project token. On success the script prints the dashboard URL, never the key.

The sync looks up the dashboard and tiles by their game-specific tags, so the same `--game` updates them without duplicates. Keep the slug fixed if the display name changes, and run only one sync at a time per project. Name, description and query changes on managed items are overwritten; leave the managed tags intact. Other tiles and dashboard memberships are preserved. If a tile is retired, remove it in PostHog after review; the script never deletes. Re-run the sync after adding a surface or experiment; add new tile definitions when introducing a new surface type or metric. Versioned experiments that emit `experiment_exposure` appear automatically without a new tile.

- **CVR, revenue and ARPU:** verified, non-sandbox purchases in the first seven days per install, deduplicated by transaction on that install. Revenue is gross purchase receipts in estimated USD, not a net revenue or accounting figure. Denominators include non-payers.
- **D1/D7/D30:** exact UTC-day returns on fully observed install cohorts. **Onboarding:** install → start → complete, with activation reported separately because it can occur before onboarding completes.
- **Surfaces:** view → attributed verified purchase for paywall and surfaced offer; view → accept for reengagement; confirmed delivery → open for push. These are 48-hour descriptive funnels keyed by install and opportunity. Push without delivery receipts has no impression CVR. Use the [surface loop](../../monetization-surfaces/references/live-feedback.md) for incremental lift versus holdout.
- **Experiments:** recent exposures and mature 48-hour purchase/return outcomes by variant. This is not a flag-status registry or statistical decision; use the [shared evaluator](hillclimbing-loop.md) for experiment-specific goals, quality, sample size and guardrails.

All joins use `properties.install_id`, the stable `playerId` from [player identity](../../player-identity/SKILL.md), not PostHog's `distinct_id` (which can change on sign-in). Missing event data or an empty denominator is not evidence of zero conversion. Start with staging events, inspect a dashboard run and reconcile counts with the raw R2 mirror before treating it as a production readout.
