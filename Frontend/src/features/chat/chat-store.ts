/**
 * Chat message store (Zustand) — the source of truth for the message stream
 * (specs/14 §4). The message types live here as a discriminated union:
 *   - user (4.1): right-aligned bubble + optional uploaded-file chip above
 *   - assistant:kind="answer" (4.2): structured answer block
 *   - assistant:kind="clarification" (4.3): quick-pick prompt
 *   - assistant:kind="fallback" (4.4): degraded neutral notice
 *   - system (F5, §5.6): the two quota 429 states — window-exhausted inline
 *     notice (with reset time) and lifetime-cap permanent card (contact form)
 *     — plus a generic send-error notice. `window-exhausted` is transient
 *     (input stays enabled); `lifetime-cap` reads as a ceiling, not a pause.
 *
 * Assistant messages carry the raw `PipelineOutput`; `classifyOutput`
 * decides at render time which of the three assistant kinds it is — a
 * `clarification` response is never treated as an answer, and a degraded
 * fallback (empty visuals + confidence 0) is never shown as a normal answer
 * block next to an empty confidence meter (specs/14 §4.4).
 *
 * The store also carries two high-level UI states: `activeFileName` (the file
 * chip shown above a user message, 4.1 — set by the upload flow) and
 * `pending` tracks the request until the final response.
 */
import { accountStorage } from '../../lib/account-storage';
import { create } from 'zustand';
import { createJSONStorage, persist } from 'zustand/middleware';
import type { PipelineOutput, VisualOutput } from '../../types/chat';

export type PendingKind = 'searching' | 'judging' | 'thinking';

export interface ChatConversation {
  id: string;
  title: string;
  updatedAt: number;
}

export interface UserChatMessage {
  id: string;
  role: 'user';
  content: string;
  /** Uploaded-file chip rendered ABOVE the bubble (4.1) — F5 fills it. */
  fileName?: string | null;
  /** Epoch ms when the message was sent — the stream renders it as a small
   *  "12:28 AM" timestamp under the bubble. Optional so older/tests state
   *  without it still renders (no timestamp). */
  createdAt?: number;
  /** Owning conversation — the history rail filters the stream by this. */
  conversationId: string;
}

export interface AssistantChatMessage {
  id: string;
  role: 'assistant';
  output: PipelineOutput;
  /** Epoch ms when the answer arrived — the trust footer renders it at the
   *  end of its row. Optional, same as the user timestamp. */
  createdAt?: number;
  /** Owning conversation — the history rail filters the stream by this. */
  conversationId: string;
}

export type SystemNoticeKind = 'window-exhausted' | 'lifetime-cap' | 'error';

export interface SystemChatMessage {
  id: string;
  role: 'system';
  kind: SystemNoticeKind;
  /** Owning conversation — the history rail filters the stream by this. */
  conversationId: string;
  /** Epoch ms when the window rolls over (window-exhausted) — the notice
   *  renders a live countdown from this. Null ⇒ unknown (fall back to
   *  "shortly"). */
  resetAt?: number | null;
  /** Display text for the transient error notice. */
  text?: string | null;
}

export type ChatMessage =
  | UserChatMessage
  | AssistantChatMessage
  | SystemChatMessage;

export type AssistantMessageKind =
  | 'answer'
  | 'clarification'
  | 'fallback';

/** Map a `PipelineOutput` to the assistant message kind it renders as.
 *  A non-null `clarification` always wins (quick-pick prompt, never an
 *  answer block); otherwise an empty-visuals + confidence 0 pipeline is the
 *  degraded fallback; everything else is a normal answer (specs/14 §4.2–4.4). */
export function classifyAssistantOutput(
  output: PipelineOutput,
): AssistantMessageKind {
  if (output.clarification) return 'clarification';
  if (output.visuals.length === 0 && output.confidence === 0) return 'fallback';
  return 'answer';
}

/** Visible stream for one conversation — derived at read time, never stored. */
export function messagesForConversation(
  messages: ChatMessage[],
  conversationId: string | null,
): ChatMessage[] {
  if (conversationId === null) return messages;
  return messages.filter(
    (m) => (m as { conversationId?: string }).conversationId === conversationId,
  );
}

interface ChatState {
  messages: ChatMessage[];
  conversations: ChatConversation[];
  /** Currently selected thread in the history rail. The message stream
   *  renders only this conversation's messages (see
   *  `messagesForConversation`) — selecting a past conversation restores
   *  its transcript. Null only on a store with no conversation yet. */
  activeConversationId: string | null;
  /** In-flight request, independent of server stage. */
  pending: PendingKind | null;
  /** Name of the latest completed upload — the file chip above user bubbles. */
  activeFileName: string | null;
  /** Live pipeline stage from the answer stream (`judging`, `narrating`,
   *  `visuals`, …) — the thinking indicator shows it while a send is
   *  in flight. Null when idle or when the stage is unknown. */
  pendingStage: string | null;
  /** Incremental answer prose from the stream's `text` events — rendered
   *  live while a send is in flight, replaced by the full result when it
   *  arrives. Null when idle. Transient: never persisted. */
  streamingText: string | null;
  pendingMessageId: string | null;
  chartPending: boolean;
  streamingVisuals: VisualOutput[];
  /** Whether the user has at least one completed data file (F6, specs/14 §6):
   *  `null` = unknown (not yet checked), `true` = has data, `false` = none.
   *  Drives the empty-thread invite (registered + no files → invite an upload)
   *  and routes a no-data question through the no-data messaging (07 edge case
   *  2) instead of a generic empty. */
  hasData: boolean | null;
  addUserMessage(content: string, fileName?: string | null): void;
  addAssistantMessage(output: PipelineOutput, conversationId?: string | null): void;
  addSystemNotice(kind: SystemNoticeKind, resetAt?: number | null, text?: string | null, conversationId?: string | null): void;
  setPending(pending: PendingKind | null): void;
  setPendingStage(stage: string | null): void;
  appendStreamingText(delta: string): void;
  appendStreamingVisual(visual: VisualOutput): void;
  clearStreamingText(): void;
  setActiveFileName(fileName: string | null): void;
  setHasData(hasData: boolean | null): void;
  clearChat(): void;
  newChat(): void;
  selectConversation(id: string): void;
}

let nextId = 0;
/**
 * Globally unique id for messages AND conversations. A process-local counter
 * is not enough: conversation ids are persisted (localStorage) and the module
 * reloads with the counter reset, so `m-1` minted after a refresh could collide
 * with the persisted `m-1` thread — "New chat" would then reopen the old
 * transcript and append to it. Message ids share the helper because duplicate
 * React keys after a reload would break rendering the same way.
 */
function makeId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  nextId += 1;
  return `m-${Date.now().toString(36)}-${nextId}-${Math.random().toString(36).slice(2, 10)}`;
}

const idleStream = {
  pending: null, pendingStage: null, pendingMessageId: null,
  streamingText: null, streamingVisuals: [], chartPending: false,
};

export const useChatStore = create<ChatState>()(
  persist(
    (set) => ({
  messages: [],
  conversations: [],
  activeConversationId: null,
  ...idleStream,
  activeFileName: null,
  hasData: null,

addUserMessage: (content, fileName = null) =>
    set((state) => {
      const now = Date.now();
      // One conversation per thread: the active conversation (created here
      // on the first message, or pre-created by newChat) owns every
      // follow-up turn; only its recency is bumped — never one row per
      // message. Selecting a past conversation re-activates it, so new
      // messages there continue that thread.
      const active =
        state.activeConversationId === null
          ? null
          : state.conversations.find((c) => c.id === state.activeConversationId) ?? null;
      if (active !== null) {
        return {
          conversations: state.conversations.map((c) =>
            c.id === active.id ? { ...c, updatedAt: now } : c,
          ),
          messages: [
            ...state.messages,
            { id: makeId(), role: 'user', content, fileName, createdAt: now, conversationId: active.id },
          ],
        };
      }
      // No active conversation row yet: mint one, reusing the id newChat
      // pre-created when present so the thread id stays stable from the
      // "New chat" click through the first request.
      const id = state.activeConversationId ?? makeId();
      return {
        conversations: [
          {
            id,
            title: content.trim().slice(0, 48) || 'New conversation',
            updatedAt: now,
          },
          ...state.conversations,
        ],
        activeConversationId: id,
        messages: [
          ...state.messages,
          { id: makeId(), role: 'user', content, fileName, createdAt: now, conversationId: id },
        ],
      };
    }),

  addAssistantMessage: (output, conversationId = null) =>
    set((state) => ({
      messages: [
        ...state.messages,
        {
          id: makeId(),
          role: 'assistant',
          output,
          createdAt: Date.now(),
          conversationId: conversationId ?? state.activeConversationId ?? 'default',
        },
      ],
    })),

  addSystemNotice: (kind, resetAt = null, text = null, conversationId = null) =>
    set((state) => ({
      messages: [
        ...state.messages,
        {
          id: makeId(),
          role: 'system',
          kind,
          resetAt,
          text,
          conversationId: conversationId ?? state.activeConversationId ?? 'default',
        },
      ],
    })),

  setPending: (pending) =>
    set(state => pending === null ? idleStream : {
      ...idleStream, pending, pendingMessageId: state.messages.at(-1)?.id ?? null,
    }),

  setPendingStage: (pendingStage) => set(pendingStage === 'chart_pending'
    ? { chartPending: true } : { pendingStage }),

  appendStreamingVisual: (visual) =>
    set(state => ({ streamingVisuals: [...state.streamingVisuals, visual] })),

  appendStreamingText: (delta) =>
    set((state) => ({ streamingText: (state.streamingText ?? '') + delta })),

  clearStreamingText: () => set({ streamingText: null }),

  setActiveFileName: (fileName) => set({ activeFileName: fileName }),

  setHasData: (hasData) => set({ hasData }),

  clearChat: () => set({ messages: [], conversations: [], ...idleStream, activeConversationId: null }),

  // New chat keeps every past transcript (the rail restores them by id)
  // and opens a fresh thread id up front, so the stream is empty until
  // the first message and the first request already has a thread_id.
  newChat: () => set({ ...idleStream, activeConversationId: makeId() }),

  selectConversation: (id) => set({ activeConversationId: id }),
    }),
    {
      // Thread history survives reloads (business data included — same
      // localStorage tradeoff as the refresh token, see token-storage.ts).
      // Transient send/upload state never persists; the tail is capped so a
      // long thread with 50-row previews cannot blow the 5MB quota.
      name: 'buildifylabs-chat',
      version: 2,
      storage: createJSONStorage(() => accountStorage),
      // v1 → v2: messages gain `conversationId`. Pre-upgrade persisted
      // messages without it are stamped with the first conversation's id
      // (best-effort, avoids losing history on upgrade).
      migrate: (persistedState, version) => {
        const state = (persistedState ?? {}) as Record<string, unknown>;
        if (version < 2) {
          const conversations = (state.conversations ?? []) as ChatConversation[];
          const fallbackId =
            conversations.length > 0 ? conversations[0].id : 'default';
          const messages = ((state.messages ?? []) as Array<Record<string, unknown>>).map(
            (m) =>
              'conversationId' in m && typeof m.conversationId === 'string'
                ? m
                : { ...m, conversationId: fallbackId },
          );
          return { ...state, messages } as unknown as ChatState;
        }
        return persistedState as ChatState;
      },
      partialize: (state) => ({
        messages: state.messages.slice(-50),
        conversations: [...state.conversations].sort((a, b) => b.updatedAt - a.updatedAt).slice(0, 20),
        activeConversationId: state.activeConversationId,
        hasData: state.hasData,
      }),
    },
  ),
);