import { sessionGuard } from '../../lib/account-storage';
import { sendQuery } from '../../api/chat';
import { getErrorMessage } from '../../lib/errors';
import { isQuotaError } from '../../lib/http';
import type { SourceScope } from '../../types/chat';
import { useChatStore, type PendingKind } from './chat-store';
import { documentFilter } from './doc-filter-store';
import { WINDOW_MS, useQuotaStore } from './quota-store';

export async function sendChat(text: string, scope: SourceScope, fileName: string | null = null) {
  const pending: PendingKind = scope === 'live_web' ? 'searching' : 'thinking';
  const store = useChatStore.getState();
  store.addUserMessage(text, fileName);
  store.setPending(pending);
  const active = sessionGuard();
  const { activeConversationId: conversationId, pendingMessageId } = useChatStore.getState();
  // An older response may finish after a new send. Its final result still
  // belongs in the original thread, but it cannot update the new preview.
  const current = () => active() && useChatStore.getState().pendingMessageId === pendingMessageId;

  try {
    const output = await sendQuery(
      {
        query: text,
        source_scope: scope,
        thread_id: conversationId ?? undefined,
        ...documentFilter(scope),
      },
      (stage) => current() && useChatStore.getState().setPendingStage(stage),
      (delta) => current() && useChatStore.getState().appendStreamingText(delta),
      (visual) => current() && store.appendStreamingVisual(visual),
    );
    if (!active()) return;
    useQuotaStore.getState().recordQuestion();
    useChatStore.getState().addAssistantMessage(output, conversationId);
  } catch (caught) {
    if (!active()) return;
    if (isQuotaError(caught)) {
      if (caught.body.contact_form) {
        useQuotaStore.getState().applyLifetimeExhausted();
        useChatStore.getState().addSystemNotice('lifetime-cap', null, null, conversationId);
      } else {
        useQuotaStore.getState().applyWindowExhausted();
        const started = useQuotaStore.getState().windowStartedAt;
        useChatStore.getState().addSystemNotice(
          'window-exhausted',
          started === null ? null : started + WINDOW_MS,
          null,
          conversationId,
        );
      }
    } else {
      useChatStore
        .getState()
        .addSystemNotice('error', null, getErrorMessage(caught), conversationId);
    }
  } finally {
    if (current()) store.setPending(null);
  }
}
