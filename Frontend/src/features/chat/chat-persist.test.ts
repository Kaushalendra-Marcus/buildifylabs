/**
 * Chat thread persistence — the stream survives a reload via zustand/persist
 * (localStorage), capped so previews can't blow the quota. Transient send
 * state (pending/stage) never persists.
 */
import { beforeEach, describe, expect, it } from 'vitest'
import { useChatStore } from './chat-store'

const STORAGE_KEY = 'buildifylabs-chat:test'

function storedMessages(): Array<{ content?: string }> {
  const raw = localStorage.getItem(STORAGE_KEY)
  expect(raw).toBeTruthy()
  const parsed = JSON.parse(raw as string) as {
    state: { messages: Array<{ content?: string }> }
  }
  return parsed.state.messages
}

describe('chat thread persistence', () => {
  beforeEach(async () => {
    const { selectAccount } = await import('../../lib/account-storage')
    selectAccount('test')
    localStorage.clear()
    useChatStore.getState().clearChat()
  })

  it('writes user messages to localStorage', () => {
    useChatStore.getState().addUserMessage('persist me?')

    expect(storedMessages().at(-1)).toMatchObject({ content: 'persist me?' })
  })

  it('never persists the in-flight pending state', () => {
    useChatStore.getState().addUserMessage('q?')
    useChatStore.getState().setPending('thinking')

    const raw = localStorage.getItem(STORAGE_KEY) as string
    expect(raw).not.toContain('thinking')
  })

  it('caps the persisted tail at 50 messages', () => {
    for (let index = 0; index < 60; index += 1) {
      useChatStore.getState().addUserMessage(`question ${index}`)
    }

    expect(storedMessages().length).toBeLessThanOrEqual(50)
    expect(useChatStore.getState().messages.length).toBe(60)
  })

  it('accumulates streaming text deltas and clears them', () => {
    expect(useChatStore.getState().streamingText).toBeNull()
    useChatStore.getState().appendStreamingText('Revenue ')
    useChatStore.getState().appendStreamingText('grew 5%.')
    expect(useChatStore.getState().streamingText).toBe('Revenue grew 5%.')
    useChatStore.getState().clearStreamingText()
    expect(useChatStore.getState().streamingText).toBeNull()
  })

  it('never persists the streaming text', () => {
    useChatStore.getState().addUserMessage('q?')
    useChatStore.getState().appendStreamingText('partial prose')

    const raw = localStorage.getItem(STORAGE_KEY) as string
    expect(raw).not.toContain('partial prose')
  })

  it('stamps messages with their conversation id', () => {
    useChatStore.getState().addUserMessage('q?')
    const activeId = useChatStore.getState().activeConversationId
    expect(activeId).toBeTruthy()

    expect(storedMessages().at(-1)).toMatchObject({ conversationId: activeId })
  })
})

it('keeps the 20 most recently used threads after reload', async () => {
  const { selectAccount } = await import('../../lib/account-storage')
  selectAccount('recency')
  useChatStore.getState().clearChat()
  for (let i = 1; i <= 21; i++) {
    useChatStore.getState().newChat()
    useChatStore.getState().addUserMessage('Question ' + i)
  }
  await useChatStore.persist.rehydrate()
  const titles = useChatStore.getState().conversations.map(c => c.title)
  expect(titles).toHaveLength(20)
  expect(titles).toContain('Question 21')
  expect(titles).not.toContain('Question 1')
})
