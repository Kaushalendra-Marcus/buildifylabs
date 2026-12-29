/**
 * Auth session store (Zustand). Token persistence is delegated to
 * `src/lib/token-storage.ts` (F0 decision: access token in memory, refresh
 * token in localStorage). This store is the reactive mirror for React consumers.
 */
import { selectAccount } from '../../lib/account-storage';
import { useChatStore } from '../chat/chat-store';
import { useQuotaStore } from '../chat/quota-store';
import { useDocFilterStore } from '../chat/doc-filter-store';
import { useScopeStore } from '../chat/scope-store';
import { useReportsStore } from '../reports/reports-store';
import { create } from 'zustand';
import { tokenStorage } from '../../lib/token-storage';
import type { AuthResponse, AuthUserResponse, TokenResponse } from '../../types';

export type AuthStatus =
  | 'idle' // nothing known yet (app load)
  | 'loading' // an auth request is in flight
  | 'authenticated'
  | 'unauthenticated';

interface AuthState {
  user: AuthUserResponse | null;
  accessToken: string | null;
  status: AuthStatus;
  setStatus(status: AuthStatus): void;
  /** Persist + activate a full AuthResponse (signup/signin/guest/google). */
  setSession(auth: AuthResponse): void;
  /** Persist + activate a refresh response and restore identity. */
  setTokens(tokens: TokenResponse): void;
  setUser(user: AuthUserResponse): void;
  signOut(): void;
}

export const useAuthStore = create<AuthState>((set) => ({
  user: null,
  accessToken: null,
  status: 'idle',

  setStatus: (status) => set({ status }),

  setSession: (auth) => {
    tokenStorage.setTokens(auth.access_token, auth.refresh_token ?? null);
    set({
      user: auth.user,
      accessToken: auth.access_token,
      status: 'authenticated',
    });
  },

  setTokens: (tokens) => {
    tokenStorage.setTokens(tokens.access_token, tokens.refresh_token ?? null);
    set((state) => ({
      // A refresh response carries the user, so identity (name, plan, guest
      // restrictions) survives a full page reload. Older/other token payloads
      // without a user keep whatever identity is already in the store.
      user: tokens.user ?? state.user,
      accessToken: tokens.access_token,
      status: tokens.access_token ? 'authenticated' : 'unauthenticated',
    }));
  },

  setUser: (user) => set({ user }),

  signOut: () => {
    tokenStorage.clear();
    set({ user: null, accessToken: null, status: 'unauthenticated' });
  },
}));

useAuthStore.subscribe((next, previous) => {
  const id = next.user?.id ?? null;
  if (id === (previous.user?.id ?? null)) return;
  // Disable writes while resetting so neither account loses saved data.
  selectAccount(null);
  useChatStore.setState(useChatStore.getInitialState(), true);
  useQuotaStore.setState(useQuotaStore.getInitialState(), true);
  useDocFilterStore.setState(useDocFilterStore.getInitialState(), true);
  useScopeStore.setState(useScopeStore.getInitialState(), true);
  useReportsStore.setState(useReportsStore.getInitialState(), true);
  if (id) {
    selectAccount(id);
    const stores = [useChatStore, useQuotaStore, useDocFilterStore, useScopeStore, useReportsStore];
    for (const store of stores) void store.persist.rehydrate();
  }
});
