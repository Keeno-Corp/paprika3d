export type Env = Record<string, string | undefined>;

export const absent = (v: string | undefined): v is undefined =>
  !v || !v.trim() || /^\$\{[^}]*\}$/.test(v.trim()) || v.trim().toLowerCase() === "none";

export function envKey(env: Env, ...names: string[]): { name: string; value: string } | undefined {
  for (const name of names) {
    const value = env[name];
    if (!absent(value)) return { name, value: value.trim() };
  }
}

export const missingKey = (provider: string, setup: string) => `no key for ${provider} (${setup})`;
