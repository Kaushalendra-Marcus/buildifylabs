/**
 * Conversation ids must stay unique across page reloads. They are persisted
 * (localStorage) while the module that mints them reloads and resets its
 * counter — a counter-backed `m-1` would collide with the first persisted
 * thread, so "New chat" reopened the old transcript instead of starting one.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const STORAGE_KEY = 'buildifylabs-chat:test'

describe('chat conversation ids across reloads', () => {
  beforeEach(async () => {
    vi.resetModules()
    const { selectAccount } = await import('../../lib/account-storage')
    selectAccount('test')
    localStorage.clear()
  })

  it('a new chat after a reload never reuses a persisted conversation id', async () => {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        version: 2,
        state: {
          messages: [
            {
              id: 'old-message',
              role: 'user',
              content: 'old question',
              conversationId: 'm-1',
            },
          ],
          conversations: [{ id: 'm-1', title: 'old question', updatedAt: 1 }],
          activeConversationId: 'm-1',
          hasData: null,
        },
      }),
    )

    // Simulate a fresh page load: module counter state is reset, persisted
    // conversations are rehydrated by zustand/persist.
    const { messagesForConversation, useChatStore } = await import('./chat-store')
    useChatStore.getState().newChat()
    const newId = useChatStore.getState().activeConversationId

    expect(newId).toBeTruthy()
    expect(newId).not.toBe('m-1')
    expect(messagesForConversation(useChatStore.getState().messages, newId)).toHaveLength(0)

    useChatStore.getState().addUserMessage('new question')

    const { conversations, messages } = useChatStore.getState()
    expect(conversations).toHaveLength(2)
    expect(conversations.some((conversation) => conversation.id === newId)).toBe(true)
    expect(messagesForConversation(messages, newId)).toHaveLength(1)
    expect(messagesForConversation(messages, 'm-1')).toHaveLength(1)
  })

  it('message ids stay unique across reloads (no duplicate React keys)', async () => {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        version: 2,
        state: {
          messages: [
            {
              id: 'm-1',
              role: 'user',
              content: 'old question',
              conversationId: 'm-1',
            },
          ],
          conversations: [{ id: 'm-1', title: 'old question', updatedAt: 1 }],
          activeConversationId: 'm-1',
          hasData: null,
        },
      }),
    )

    const { useChatStore } = await import('./chat-store')
    useChatStore.getState().addUserMessage('new question')

    const ids = useChatStore.getState().messages.map((message) => message.id)
    expect(new Set(ids).size).toBe(ids.length)
  })
})
