import { expect, test } from "bun:test";
import { capacitorIdentityStorage, openPlayerIdentity } from "./player-identity.ts";

test("persists one guest UUID across web launches without a network or provider", async () => {
  const map = new Map<string, string>();
  const storage = { getItem: (key: string) => map.get(key) ?? null, setItem: (key: string, value: string) => { map.set(key, value); } };
  const first = (await openPlayerIdentity({ storage })).getSnapshot();
  expect(first.playerId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  expect(first).toEqual({ playerId: first.playerId, accountId: null, distinctId: first.playerId });
  expect((await openPlayerIdentity({ storage })).getSnapshot()).toEqual(first);
  expect((await openPlayerIdentity({ storage, storageKey: "another-game" })).getSnapshot().playerId).not.toBe(first.playerId);
});

test("persists in native Preferences and notifies only on successful account changes", async () => {
  const values = new Map<string, string>();
  const storage = capacitorIdentityStorage({
    get: async ({ key }) => ({ value: values.get(key) ?? null }),
    set: async ({ key, value }) => { values.set(key, value); },
  });
  let account: string | null = "acct_A";
  const auth = {
    restore: async () => account === null ? null : { accountId: account },
    signIn: async () => account === null ? null : { accountId: account },
    signOut: async () => { account = null; },
  };
  const identity = await openPlayerIdentity({ storage, auth });
  const playerId = identity.getSnapshot().playerId;
  const changes: string[] = [];
  const stop = identity.onIdentityChange((snapshot) => changes.push(snapshot.distinctId));
  expect((await identity.restoreAccount()).distinctId).toBe("acct_A");
  account = null;
  expect((await identity.signIn()).distinctId).toBe("acct_A"); // cancelled provider UI
  account = "acct_B";
  expect((await identity.signIn()).distinctId).toBe("acct_B");
  await identity.signIn();
  expect((await identity.signOut()).distinctId).toBe(playerId);
  expect(changes).toEqual(["acct_A", "acct_B", playerId]);
  stop();
  account = "acct_C";
  await identity.signIn();
  expect(changes).toHaveLength(3);
  expect([...values.values()]).toEqual([playerId, "acct_A"]);
  const reopened = await openPlayerIdentity({ storage, auth });
  expect(reopened.getSnapshot()).toEqual({ playerId, accountId: null, distinctId: playerId });
  expect(reopened.getLinkedAccountId()).toBe("acct_A");
});

test("does not start with unpersisted identity or accept stale, failed or malformed auth results", async () => {
  await expect(openPlayerIdentity({
    storage: { getItem: () => null, setItem: () => { throw new Error("storage unavailable"); } },
  })).rejects.toThrow("storage unavailable");

  const signin = Promise.withResolvers<{ accountId: string }>();
  const identity = await openPlayerIdentity({
    storage: { getItem: () => null, setItem: () => {} },
    auth: {
      restore: async () => null,
      signIn: () => signin.promise,
      signOut: async () => { throw new Error("offline"); },
    },
  });
  const pending = identity.signIn();
  await expect(identity.signOut()).rejects.toThrow("already in progress");
  signin.resolve({ accountId: "acct_A" });
  await pending;
  await expect(identity.signOut()).rejects.toThrow("offline");
  expect(identity.getSnapshot().accountId).toBe("acct_A");
  expect((await identity.restoreAccount()).accountId).toBeNull();

  const invalid = await openPlayerIdentity({
    storage: { getItem: () => null, setItem: () => {} },
    auth: {
      restore: async () => ({ accountId: "email@example.test" }),
      signIn: async () => null,
      signOut: async () => {},
    },
  });
  await expect(invalid.restoreAccount()).rejects.toThrow("opaque");
  expect(invalid.getSnapshot().accountId).toBeNull();
});
