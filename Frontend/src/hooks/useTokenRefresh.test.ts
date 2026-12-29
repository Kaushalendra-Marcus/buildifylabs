/**
 * Session refresh on app load. Two things must hold:
 *  - StrictMode's double effect (or a second tab) must not fire two rotations
 *    with the same token — the backend rotates token_version, so the loser's
 *    401 used to clear the winner's freshly persisted refresh token and log
 *    the user (very visibly, a guest) out on every reload.
 *  - A stale 401 must never discard a newer token; it should retry with it.
 */
import { StrictMode } from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../lib/http'
import { useAuthStore } from '../features/auth/auth-store'
import type { AuthResponse } from '../types'

vi.mock('../api/auth', () => ({
  signup: vi.fn(),
  signin: vi.fn(),
  guest: vi.fn(),
  google: vi.fn(),
  refresh: vi.fn(),
  verifyEmail: vi.fn(),
  forgotPassword: vi.fn(),
  resetPassword: vi.fn(),
}))

import * as authApi from '../api/auth'
import { useTokenRefresh } from './useTokenRefresh'

const REFRESH_KEY = 'buildifylabs.refresh_token'

const refreshed: AuthResponse = {
  user: { id: 'guest-1', email: null, name: null, plan: 'guest' },
  access_token: 'access-new',
  refresh_token: 'refresh-new',
  token_type: 'bearer',
}

describe('useTokenRefresh', () => {
  beforeEach(() => {
    localStorage.clear()
    useAuthStore.getState().signOut()
    // Mimic a fresh app load: the guard is `idle` until refresh resolves.
    useAuthStore.setState({ status: 'idle' })
    vi.clearAllMocks()
  })

  it('rotates once under StrictMode and restores the guest identity', async () => {
    localStorage.setItem(REFRESH_KEY, 'refresh-old')
    vi.mocked(authApi.refresh).mockResolvedValue(refreshed)

    renderHook(() => useTokenRefresh(), { wrapper: StrictMode })

    await waitFor(() =>
      expect(useAuthStore.getState().status).toBe('authenticated'),
    )
    expect(authApi.refresh).toHaveBeenCalledTimes(1)
    expect(useAuthStore.getState().user?.plan).toBe('guest')
    expect(localStorage.getItem(REFRESH_KEY)).toBe('refresh-new')
  })

  it('a stale 401 retries with the token a concurrent refresh stored', async () => {
    localStorage.setItem(REFRESH_KEY, 'refresh-old')
    vi.mocked(authApi.refresh).mockImplementation(async ({ refresh_token }) => {
      if (refresh_token === 'refresh-old') {
        // A concurrent effect/tab has just won the rotation.
        localStorage.setItem(REFRESH_KEY, 'refresh-winner')
        throw new ApiError(401, { detail: 'Refresh token has been revoked' })
      }
      return {
        ...refreshed,
        refresh_token: 'refresh-retried',
      }
    })

    renderHook(() => useTokenRefresh())

    await waitFor(() =>
      expect(useAuthStore.getState().status).toBe('authenticated'),
    )
    expect(authApi.refresh).toHaveBeenCalledTimes(2)
    expect(localStorage.getItem(REFRESH_KEY)).toBe('refresh-retried')
  })

  it('an explicit 401 for the current token still signs the user out', async () => {
    localStorage.setItem(REFRESH_KEY, 'refresh-only')
    vi.mocked(authApi.refresh).mockRejectedValue(
      new ApiError(401, { detail: 'Invalid or expired token' }),
    )

    renderHook(() => useTokenRefresh())

    await waitFor(() =>
      expect(useAuthStore.getState().status).toBe('unauthenticated'),
    )
    expect(localStorage.getItem(REFRESH_KEY)).toBeNull()
  })
})

it('schedules a rotation after a fresh login and stops on logout', async () => {
  const { act } = await import('@testing-library/react')
  vi.useFakeTimers()
  try {
    localStorage.clear()
    useAuthStore.getState().signOut()
    vi.mocked(authApi.refresh).mockClear().mockResolvedValue(refreshed)
    const hook = renderHook(() => useTokenRefresh())
    act(() => useAuthStore.getState().setSession(refreshed))
    await act(async () => vi.advanceTimersByTimeAsync(59 * 60_000))
    expect(authApi.refresh).toHaveBeenCalledTimes(1)
    act(() => useAuthStore.getState().signOut())
    await act(async () => vi.advanceTimersByTimeAsync(60 * 60_000))
    expect(authApi.refresh).toHaveBeenCalledTimes(1)
    hook.unmount()
  } finally {
    vi.useRealTimers()
  }
})

it('isolates browser history and ignores late responses after account switches', async () => {
  const { useChatStore: chat } = await import('../features/chat/chat-store')
  const { sessionGuard } = await import('../lib/account-storage')
  localStorage.clear()
  const auth = useAuthStore.getState()
  auth.signOut()
  auth.setSession(refreshed)
  chat.getState().addUserMessage('private')
  const active = sessionGuard()
  auth.signOut()
  expect(chat.getState().messages).toEqual([])
  auth.setSession({ ...refreshed, user: { ...refreshed.user, id: 'another' } })
  expect(active()).toBe(false)
  expect(chat.getState().messages).toEqual([])
  auth.setSession(refreshed)
  expect(chat.getState().messages).toMatchObject([{ content: 'private' }])
  auth.signOut()
})
