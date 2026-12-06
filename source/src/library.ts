// The hosted asset library's sizes, in one place: the tool descriptions and replies format them from here, and
// test/repo-rules.test.ts fails when a shipped text or manifest (skills, README.public.md, package.json, plugin.json,
// context7.json) names another number. Change them here when the library grows.
export const LIBRARY = { models: 84_249, textures: 3_747, hdris: 1_434 } as const;
export const MODELS = LIBRARY.models.toLocaleString("en-US");
