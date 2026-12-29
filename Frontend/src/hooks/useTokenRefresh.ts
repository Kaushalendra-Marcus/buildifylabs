/**
 * useTokenRefresh — re-establishes a session on app load and keeps it alive.
 *
 * Because the access token lives in memory only (F0 decision), a page reload
 * starts with no access token. If a 7-day refresh token is stored, this hook
 * exchanges it for a fresh access token on mount, then re-runs the exchange
 * shortly before the access token would expire (60 min TTL), so an active
 * session never hits a dead token. No stored refresh token ⇒ unauthenticated.
 *
 * /auth/refresh rotates the refresh token (the backend bumps `token_version`),
 * so two concurrent refreshes with the same token are destructive: the loser
 * gets a 401 for the now-superseded token. StrictMode double-runs effects in
 * development, and a second tab can race too — requests are deduped per tab
 * and a stale 401 never clears a token a concurrent refresh just persisted.
 */
import { useEffect } from 'react';
import * as authApi from '../api/auth';
import { useAuthStore } from '../features/auth/auth-store';
import { ApiError } from '../lib/http';
import { tokenStorage } from '../lib/token-storage';
import type { TokenResponse } from '../types';

export const ACCESS_TOKEN_TTL_MS = 60 * 60 * 1000; // backend: access 60 min
export const REFRESH_TOKEN_TTL_MS = 7 * 24 * 60 * 60 * 1000; // backend: refresh 7 days

const REFRESH_MARGIN_MS = 60 * 1000; // refresh 1 min before expiry

/** In-flight rotation, shared by every effect/timer in this tab. */
let refreshInFlight: Promise<TokenResponse> | null = null;
let refreshInFlightToken: string | null = null;

function refreshOnce(token: string): Promise<TokenResponse> {
  if (refreshInFlight === null || refreshInFlightToken !== token) {
    refreshInFlightToken = token;
    refreshInFlight = authApi
      .refresh({ refresh_token: token })
      .finally(() => {
        // Only clear the slot this request owns — a newer refresh may have
        // replaced it while this one was settling.
        if (refreshInFlightToken === token) {
          refreshInFlight = null;
          refreshInFlightToken = null;
        }
      });
  }
  return refreshInFlight;
}

export function useTokenRefresh(): void {
  const accessToken = useAuthStore((state) => state.accessToken);
  useEffect(() => {
    let cancelled = false;

    const refreshToken = tokenStorage.getRefreshToken();
    if (!refreshToken) {
      if (!accessToken) useAuthStore.getState().setStatus('unauthenticated');
      return;
    }

    const refresh = async (retried = false): Promise<void> => {
      // Read the token on every tick instead of closing over the one captured
      // at mount: /auth/refresh rotates the refresh token, and setTokens()
      // persists the new one. Using the stale value would end the session 7
      // days after the ORIGINAL login even though a fresh token was stored.
      const current = tokenStorage.getRefreshToken();
      if (!current) {
        if (!cancelled) useAuthStore.getState().signOut();
        return;
      }

      try {
        const res = await refreshOnce(current);
        if (cancelled || useAuthStore.getState().accessToken !== accessToken) return;
        const stored = tokenStorage.getRefreshToken();
        if (stored === current) useAuthStore.getState().setTokens(res);
        else if (stored && !retried) await refresh(true);
        else useAuthStore.getState().setStatus('unauthenticated');
      } catch (error) {
        if (cancelled || useAuthStore.getState().accessToken !== accessToken) return;

        const stored = tokenStorage.getRefreshToken();
        if (stored !== null && stored !== current) {
          // Another effect/tab won the rotation and persisted a newer token.
          // This rejected token is superseded, not evidence the session ended.
          if (!retried) {
            await refresh(true);
            return;
          }
          // A second supersession is a pathological race; never destroy the
          // newer token — leave it for the next reload to rotate.
          useAuthStore.getState().setStatus('unauthenticated');
          return;
        }

        // Only an explicit auth rejection discards the stored token. On a
        // network blip / 5xx the token is kept (a reload or the next login can
        // reuse it), but the UI still leaves the loading state instead of
        // spinning forever.
        if (
          error instanceof ApiError &&
          (error.status === 401 || error.status === 403)
        ) {
          useAuthStore.getState().signOut();
          return;
        }
        useAuthStore.getState().setStatus('unauthenticated');
      }
    };

    if (!accessToken) void refresh();

    const timer = setInterval(refresh, ACCESS_TOKEN_TTL_MS - REFRESH_MARGIN_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [accessToken]);
}
