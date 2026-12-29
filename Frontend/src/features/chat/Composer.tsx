import { sessionGuard } from './../../lib/account-storage';
/**
 * Composer (F5, specs/14 §5) — the composer region pinned to the foot of the
 * message stream column. Delivers all five §5 controls:
 *   5.1  multiline auto-grow text input; placeholder is a real example query
 *   5.2  source-scope selector (Your data / Live web / Both), always visible,
 *        defaults to and persists "Your data"; Live web / Both are live,
 *        gated only by the backend's `ENABLE_LIVE_WEB_SCOPE` switch — never
 *        switched silently (07 FR4), the composer just annotates and lets
 *        the backend's honest fallback answer
 *   5.3  upload button ABSENT for `guest` plans (never shown disabled), opens
 *        the UploadPopover (drag-drop, "CSV, PDF, or XLSX", size hint)
 *   5.4  Send disabled ONLY when the input is empty — never by quota: the
 *        send happens and the 429 surfaces as a proper notice (§5.6)
 *   5.6  the two quota-429 states are store notices rendered in the stream
 *   5.7  cold start: the session's first request marks pending as
 *        `cold-start` (named wake-up state, distinct from thinking)
 */
import { ArrowUp, SendHorizontal, Paperclip, Database, Globe, Layers } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import type { FormEvent, KeyboardEvent } from 'react';
import { sendQuery } from '../../api/chat';
import { useEffectiveTheme } from '../../lib/theme-store';
import { useAuth } from '../../hooks/useAuth';
import { getErrorMessage } from '../../lib/errors';
import { isQuotaError } from '../../lib/http';
import type { SourceScope } from '../../types/chat';
import { useChatStore, type PendingKind } from './chat-store';
import { useScopeStore } from './scope-store';
import { ScopePopover } from './ScopePopover';
import { documentFilter } from './doc-filter-store';
import { DocumentPicker } from './DocumentPicker';
import { WINDOW_MS, useQuotaStore } from './quota-store';
import { QuotaChip } from './QuotaChip';
import { UploadPopover } from './UploadPopover';
import './composer.css';

/** First request of a session only (§5.7) — plain module flag, resets on reload. */
let coldStartSeen = false;

const SCOPE_SEGMENTS: Array<{ value: SourceScope; label: string }> = [
  { value: 'own_data', label: 'Your data' },
  { value: 'live_web', label: 'Live web' },
  { value: 'both', label: 'Both' },
];

/** Mobile-compact scope button icon per scope (the full row hides ≤768px). */
const SCOPE_ICON = {
  own_data: Database,
  live_web: Globe,
  both: Layers,
} as const;

export function Composer() {
  const { user } = useAuth();
  const dark = useEffectiveTheme() === 'dark';
  const SendIcon = dark ? ArrowUp : SendHorizontal;
  const isGuest = user?.plan === 'guest';

  const scope = useScopeStore((state) => state.scope);
  const setScope = useScopeStore((state) => state.setScope);

  const [draft, setDraft] = useState('');
  const [popoverOpen, setPopoverOpen] = useState(false);
  const [scopeOpen, setScopeOpen] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // Overview quick-ask handoff: a template stored as `bl-pending-question`
  // pre-fills the draft once on mount (user still presses Send).
  useEffect(() => {
    try {
      const pending = sessionStorage.getItem('bl-pending-question');
      if (pending && pending.trim()) {
        setDraft(pending.trim());
        sessionStorage.removeItem('bl-pending-question');
        inputRef.current?.focus();
      }
    } catch {
      /* storage unavailable — composer stays empty */
    }
  }, []);

  // Empty-thread starter chips (and any future suggestion surface) fill the
  // composer through a tiny DOM event instead of duplicating draft state.
  useEffect(() => {
    function handleSuggestion(event: Event) {
      const question = (event as CustomEvent<string>).detail;
      if (typeof question !== 'string' || !question.trim()) return;
      setDraft(question.trim());
      window.requestAnimationFrame(() => inputRef.current?.focus());
    }
    window.addEventListener('bl:ask-suggestion', handleSuggestion);
    return () => window.removeEventListener('bl:ask-suggestion', handleSuggestion);
  }, []);

  const canSend = draft.trim().length > 0; // §5.4: quota NEVER disables send.
  const ScopeIcon =
    SCOPE_ICON[scope as keyof typeof SCOPE_ICON] ?? Database;

  // 5.1 auto-grow: shrink-free sizing from content (capped, scrolls past max).
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [draft]);

  async function submit(text: string) {
    // Guard: identical for the button/submit and the Enter key, and only for
    // non-empty text. A 429 flows through as a quota notice in the stream —
    // the input never gets locked by quota (§5.4/§5.6).
    const pending: PendingKind =
      scope === 'live_web' ? 'searching' : coldStartSeen ? 'thinking' : 'cold-start';
    coldStartSeen = true;
    useChatStore.getState().setPending(pending);
    useChatStore.getState().clearStreamingText();
    useChatStore
      .getState()
      .addUserMessage(text, useChatStore.getState().activeFileName);
    const active = sessionGuard();
    const conversationId = useChatStore.getState().activeConversationId;

    try {
      if (scope === 'live_web') {
        window.setTimeout(() => {
          if (active() && useChatStore.getState().pending === 'searching') {
            useChatStore.getState().setPending('judging');
          }
        }, 700);
        window.setTimeout(() => {
          if (active() && useChatStore.getState().pending === 'judging') {
            useChatStore.getState().setPending('thinking');
          }
        }, 1400);
      }
      const output = await sendQuery(
        {
          query: text,
          source_scope: scope,
          thread_id: conversationId ?? undefined,
          ...documentFilter(scope),
        },
        (stage) => active() && useChatStore.getState().setPendingStage(stage),
        (delta) => active() && useChatStore.getState().appendStreamingText(delta),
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
      // The full result (or a notice) replaces the live prose — never show both.
      if (active()) {
        useChatStore.getState().clearStreamingText();
        useChatStore.getState().setPending(null);
      }
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (!text) return;
    setDraft('');
    void submit(text);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault(); // newline stays Shift+Enter
      const text = draft.trim();
      if (!text) return;
      setDraft('');
      void submit(text);
    }
  }

  return (
    <div className="composer" role="region" aria-label="Composer">


      <form className="composer__form" onSubmit={handleSubmit}>
        {/* Ambient row: 5.2 source-scope selector (always visible, persisted)
            left, 5.5 quota chip right — the footer's status line. */}
        <div className="composer__top">
          <div className="composer__scope" role="group" aria-label="Source scope">
            {SCOPE_SEGMENTS.map((segment) => {
              const Icon = SCOPE_ICON[segment.value];
              return (
                <button
                  key={segment.value}
                  type="button"
                  className="composer__scope-segment"
                  aria-pressed={scope === segment.value}
                  title={
                    segment.value === 'own_data'
                      ? 'Questions are answered from your uploaded data.'
                      : 'Questions are answered using live web search and your uploaded data.'
                  }
                  onClick={() => setScope(segment.value)}
                >
                  {dark && <Icon size={14} aria-hidden="true" />}
                  {segment.label}
                </button>
              );
            })}
          </div>
          <QuotaChip />
        </div>

        {/* Document picker: PDF multi-select for Your data / Both scopes. */}
        <DocumentPicker />

        {/* 5.1 text input + 5.3 upload + 5.4 send */}
        <div className="composer__row">
          {/* Mobile-compact scope + quota (the top row hides ≤768px). */}
          <button
            type="button"
            className="composer__compact-scope"
            aria-expanded={scopeOpen}
            aria-haspopup="dialog"
            aria-label="Change answer source"
            title="Answer source and quota"
            onClick={() => setScopeOpen((value) => !value)}
          >
            <ScopeIcon size={15} aria-hidden="true" />
          </button>
          <textarea
            ref={inputRef}
            className="composer__input"
            value={draft}
            rows={1}
            placeholder="Why did revenue drop last week?"
            aria-label="Ask about your data"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={handleKeyDown}
          />

          {!isGuest && (
            <button
              type="button"
              className="composer__icon-button"
              aria-expanded={popoverOpen}
              aria-haspopup="dialog"
              aria-label="Upload files"
              title="Upload a CSV, PDF, or XLSX"
              onClick={() => setPopoverOpen((value) => !value)}
            >
              <Paperclip size={18} aria-hidden="true" />
            </button>
          )}

          <button
            type="submit"
            className="composer__send"
            disabled={!canSend}
            aria-label="Send message"
            title={canSend ? 'Send question' : 'Type a question first'}
          >
            <SendIcon size={18} aria-hidden="true" />
          </button>
        </div>
      </form>

      {scopeOpen && (
        <div className="composer__popover-layer">
          <button
            type="button"
            className="composer__popover-backdrop"
            aria-label="Close source options"
            tabIndex={-1}
            onClick={() => setScopeOpen(false)}
          />
          <ScopePopover onClose={() => setScopeOpen(false)} />
        </div>
      )}

      {popoverOpen && (
        <div className="composer__popover-layer">
          <button
            type="button"
            className="composer__popover-backdrop"
            aria-label="Close upload"
            tabIndex={-1}
            onClick={() => setPopoverOpen(false)}
          />
          <UploadPopover onClose={() => setPopoverOpen(false)} />
        </div>
      )}
    </div>
  );
}