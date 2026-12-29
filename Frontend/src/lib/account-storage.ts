import type { StateStorage } from 'zustand/middleware';

// The server-confirmed identity selects the namespace. Unowned legacy keys
// cannot safely be attributed to whoever happens to sign in next.
let owner: string | null = null;
let generation = 0;

export function selectAccount(id: string | null) {
  owner = id;
  generation++;
}

// Capture before awaiting a response so a late completion cannot write into
// a different session, even if the same person signed back in.
export function sessionGuard() {
  const current = generation;
  return () => current === generation;
}

export const accountStorage: StateStorage = {
  getItem: (key) => owner ? localStorage.getItem(key + ':' + owner) : null,
  setItem(key, value) {
    if (owner) localStorage.setItem(key + ':' + owner, value);
  },
  removeItem(key) {
    if (owner) localStorage.removeItem(key + ':' + owner);
  },
};
