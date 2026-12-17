import { dashboardSpec } from "./dashboard-spec.ts";

interface Resource {
  id: number;
  tags?: string[];
  dashboards?: number[];
}

function onlyTagged(items: Resource[], tag: string): Resource | undefined {
  const matches = items.filter(item => item.tags?.includes(tag));
  if (matches.length > 1) throw new Error(`Multiple resources have the managed tag ${tag}; resolve duplicates before syncing.`);
  return matches[0];
}

function resourceId(item: Resource): number {
  if (!Number.isSafeInteger(item.id) || item.id <= 0) throw new Error("PostHog returned an invalid resource ID.");
  return item.id;
}

export async function syncDashboard(spec: ReturnType<typeof dashboardSpec>, config: {
  host?: string;
  projectId?: string;
  personalApiKey?: string;
}): Promise<string> {
  const { host = "https://us.posthog.com", projectId, personalApiKey } = config;
  if (!projectId || !/^\d+$/.test(projectId) || !personalApiKey) {
    throw new Error("Set POSTHOG_PROJECT_ID (numeric) and POSTHOG_PERSONAL_API_KEY for a live sync.");
  }
  let base: URL;
  try { base = new URL(host); } catch { throw new Error("POSTHOG_HOST must be an HTTPS origin."); }
  if (base.protocol !== "https:" || base.username || base.password || base.pathname !== "/" || base.search || base.hash) {
    throw new Error("POSTHOG_HOST must be an HTTPS origin.");
  }
  const root = `/api/projects/${projectId}/`;

  async function request<T>(url: URL, method: "GET" | "POST" | "PATCH" = "GET", body?: object): Promise<T> {
    let res: Response;
    try {
      res = await fetch(url, {
        method,
        headers: { authorization: `Bearer ${personalApiKey}`, "content-type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        redirect: "error",
        signal: AbortSignal.timeout(30_000),
      });
    } catch { throw new Error(`PostHog ${method} could not reach the API.`); }
    if (!res.ok) throw new Error(`PostHog ${method} failed (HTTP ${res.status}).`);
    try { return await res.json() as T; } catch { throw new Error("PostHog API returned invalid JSON."); }
  }

  async function list(kind: "dashboards" | "insights", params: string): Promise<Resource[]> {
    const path = `${root}${kind}/`;
    let url = new URL(path + params, base);
    const seen = new Set<string>();
    const items: Resource[] = [];
    for (;;) {
      if (url.origin !== base.origin || url.pathname !== path || url.username || url.password || seen.has(url.href)) {
        throw new Error("PostHog returned an unexpected pagination link.");
      }
      seen.add(url.href);
      const page = await request<{ results: Resource[]; next: string | null }>(url);
      if (!Array.isArray(page.results)) throw new Error("PostHog returned an invalid resource list.");
      items.push(...page.results);
      if (page.next === null) return items;
      if (typeof page.next !== "string" || !page.next) throw new Error("PostHog returned an invalid pagination link.");
      try { url = new URL(page.next, url); } catch { throw new Error("PostHog returned an invalid pagination link."); }
    }
  }

  const [dashboards, insights] = await Promise.all([list("dashboards", "?limit=100"), list("insights", "?limit=100&include_dashboards=true")]);
  const existingDashboard = onlyTagged(dashboards, spec.dashboard.tags[0]!);
  const existingInsights = spec.insights.map(tile => onlyTagged(insights, tile.tags[0]!));
  const { tags, ...dashboardFields } = spec.dashboard;
  const dashboardId = existingDashboard
    ? resourceId(existingDashboard)
    : resourceId(await request<Resource>(new URL(`${root}dashboards/`, base), "POST", { ...dashboardFields, tags }));
  if (existingDashboard) await request(new URL(`${root}dashboards/${dashboardId}/`, base), "PATCH", dashboardFields);

  for (const [index, tile] of spec.insights.entries()) {
    const existing = existingInsights[index];
    if (!existing) {
      await request(new URL(`${root}insights/`, base), "POST", { ...tile, dashboards: [dashboardId] });
    } else {
      if (!Array.isArray(existing.dashboards)) throw new Error("PostHog did not return existing insight dashboard memberships.");
      const { tags: _managedTags, ...fields } = tile;
      const membership = existing.dashboards.includes(dashboardId) ? {} : { dashboards: [...existing.dashboards, dashboardId] };
      await request(new URL(`${root}insights/${resourceId(existing)}/`, base), "PATCH", { ...fields, ...membership });
    }
  }
  return new URL(`/project/${projectId}/dashboard/${dashboardId}`, base).href;
}

async function main(argv: string[]) {
  let game: string | undefined, name: string | undefined, dryRun = false;
  const usage = "Usage: bun posthog-dashboard.ts --game <slug> [--name <display name>] [--dry-run]";
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--dry-run") dryRun = true;
    else if (arg === "--help") { console.log(usage); return; }
    else if ((arg === "--game" || arg === "--name") && argv[i + 1] && !argv[i + 1]!.startsWith("--")) {
      if (arg === "--game") game = argv[++i];
      else name = argv[++i];
    } else throw new Error(usage);
  }
  if (!game || !/^[a-z0-9][a-z0-9-]{0,47}$/.test(game)) throw new Error(usage);
  const spec = dashboardSpec(game, name);
  if (dryRun) console.log(JSON.stringify(spec, null, 2));
  else console.log(await syncDashboard(spec, {
    host: process.env.POSTHOG_HOST,
    projectId: process.env.POSTHOG_PROJECT_ID,
    personalApiKey: process.env.POSTHOG_PERSONAL_API_KEY,
  }));
}

if (import.meta.main) {
  try { await main(process.argv.slice(2)); }
  catch (error) {
    console.error(error instanceof Error ? error.message : "PostHog dashboard sync failed.");
    process.exitCode = 1;
  }
}
