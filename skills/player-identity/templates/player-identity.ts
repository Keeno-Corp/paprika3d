export interface IdentityStorage {
  getItem(key: string): string | null | Promise<string | null>;
  setItem(key: string, value: string): void | Promise<void>;
}

export interface PreferencesLike {
  get(options: { key: string }): Promise<{ value: string | null }>;
  set(options: { key: string; value: string }): Promise<void>;
}

export function capacitorIdentityStorage(preferences: PreferencesLike): IdentityStorage {
  return {
    getItem: async (key) => (await preferences.get({ key })).value,
    setItem: (key, value) => preferences.set({ key, value }),
  };
}

export interface PlayerSnapshot {
  readonly playerId: string;
  readonly accountId: string | null;
  readonly distinctId: string;
}

export interface PlayerAuth {
  restore(): Promise<{ accountId: string } | null>;
  signIn(): Promise<{ accountId: string } | null>;
  signOut(): Promise<void>;
}

export interface PlayerIdentity {
  getSnapshot(): PlayerSnapshot;
  getLinkedAccountId(): string | null;
  onIdentityChange(listener: (snapshot: PlayerSnapshot) => void): () => void;
  restoreAccount(): Promise<PlayerSnapshot>;
  signIn(): Promise<PlayerSnapshot>;
  signOut(): Promise<PlayerSnapshot>;
}

const UUID = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i;
const ACCOUNT_ID = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$/;

export async function openPlayerIdentity(options: {
  storage: IdentityStorage;
  storageKey?: string;
  legacyInstallIdKey?: string;
  auth?: PlayerAuth;
}): Promise<PlayerIdentity> {
  const { storage, storageKey = "paprika_player_v1:player_id", legacyInstallIdKey, auth } = options;
  const load = async () => {
    const stored = await storage.getItem(storageKey);
    const existing = stored ?? (legacyInstallIdKey ? await storage.getItem(legacyInstallIdKey) : null);
    if (existing !== null && !UUID.test(existing)) throw new Error("Stored player ID is not a UUID");
    const playerId = existing ?? globalThis.crypto.randomUUID();
    if (stored === null) await storage.setItem(storageKey, playerId);
    return playerId;
  };
  const locks = globalThis.navigator?.locks;
  const withLock = <T>(fn: () => Promise<T>) => locks ? locks.request(storageKey, fn) : fn();
  const playerId = await withLock(load);
  const linkKey = `${storageKey}:linked_account:${playerId}`;
  let linkedAccountId = await storage.getItem(linkKey);
  const snapshot = (accountId: string | null): PlayerSnapshot =>
    Object.freeze({ playerId, accountId, distinctId: accountId ?? playerId });
  let current = snapshot(null);
  const changes = new EventTarget();
  let pending = false;

  const transition = async (operation: "restore" | "signIn" | "signOut") => {
    if (!auth) {
      if (operation !== "signIn") return current;
      throw new Error("Player sign-in is not configured");
    }
    if (pending) throw new Error("A player auth operation is already in progress");
    pending = true;
    try {
      let accountId: string | null = null;
      if (operation === "signOut") await auth.signOut();
      else {
        const session = await auth[operation]();
        if (session === null && operation === "signIn") return current;
        if (session !== null) {
          accountId = session.accountId;
          if (typeof accountId !== "string" || !ACCOUNT_ID.test(accountId) || UUID.test(accountId)) {
            throw new Error("Expected an opaque, namespaced account ID distinct from player UUIDs");
          }
          if (linkedAccountId === null) {
            const verifiedAccountId = accountId;
            linkedAccountId = await withLock(async () => {
              const existing = await storage.getItem(linkKey);
              if (existing !== null) return existing;
              await storage.setItem(linkKey, verifiedAccountId);
              return verifiedAccountId;
            });
          }
        }
      }
      if (accountId !== current.accountId) {
        current = snapshot(accountId);
        changes.dispatchEvent(new Event("change"));
      }
      return current;
    } finally {
      pending = false;
    }
  };

  return {
    getSnapshot: () => current,
    getLinkedAccountId: () => linkedAccountId,
    onIdentityChange(listener) {
      const notify = () => listener(current);
      changes.addEventListener("change", notify);
      return () => changes.removeEventListener("change", notify);
    },
    restoreAccount: () => transition("restore"),
    signIn: () => transition("signIn"),
    signOut: () => transition("signOut"),
  };
}
