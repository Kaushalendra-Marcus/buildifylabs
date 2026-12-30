import { WEB_STARTERS } from '../scope-store';
/**
 * EmptyThread (F6, specs/14 §6) — the states shown when the thread has no
 * messages yet:
 *   - guest: invite a question; NO upload affordance at all (§5.3 — the
 *     composer's upload button is already absent for guests)
 *   - registered + no completed files: invite an upload ("Add a CSV, PDF, or
 *     spreadsheet to get started"), the UploadPopover one tap away
 *   - registered + has files: invite a question (same as guest)
 *
 * Also reports whether the user has any uploaded data into the chat store
 * (`hasData`), which the stream uses to route a no-data question through the
 * no-data messaging (07 edge case 2) instead of a generic empty.
 */
import { FileUp, Sparkles, ChartNoAxesCombined, Columns2, Users } from 'lucide-react';
import { useEffect, useState } from 'react';
import { listFiles } from '../../../api/files';
import { useAuth } from '../../../hooks/useAuth';
import { useChatStore } from '../chat-store';
import { UploadPopover } from '../UploadPopover';

/** Starter questions shown in an empty thread. Clicking one only pre-fills
 *  the composer (the user still presses Send), so no request is fired here. */
const STARTER_QUESTIONS = [
  'Why did revenue change last week?',
  'Compare this quarter with the last one',
  'Which customers are driving the most growth?',
] as const;

const STARTER_ICONS = [ChartNoAxesCombined, Columns2, Users];

function fillComposer(question: string) {
  window.dispatchEvent(
    new CustomEvent<string>('bl:ask-suggestion', { detail: question }),
  );
}

export function EmptyThread() {
  const { user } = useAuth();
  const isGuest = user?.plan === 'guest';
  const hasData = useChatStore((state) => state.hasData);
  const [checking, setChecking] = useState(true);
  const [popoverOpen, setPopoverOpen] = useState(false);

  useEffect(() => {
    if (isGuest) {
      // Guests can never upload (specs/04 FR1) — they have no data, full stop.
      // isGuest short-circuits the render before `checking` is ever consulted.
      useChatStore.getState().setHasData(false);
      return;
    }
    let cancelled = false;
    listFiles()
      .then((files) => {
        if (cancelled) return;
        useChatStore
          .getState()
          .setHasData(files.some((file) => file.status === 'completed'));
      })
      .catch(() => {
        // Leave hasData unknown — the upload popover sets it on the first
        // successful upload; the fallback keeps the generic notice until then.
      })
      .finally(() => {
        if (!cancelled) setChecking(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isGuest]);

  const questionInvite = (
    <div className="empty-thread">
      <svg className="empty-thread__wave" viewBox="0 0 276 68" aria-hidden="true">
        {Array.from({ length: 55 }, (_, i) => {
          const x = i - 27;
          const height = 2 + 29 * Math.exp(-x*x / 225) * (0.5 + 0.5 * Math.cos(x * 0.55));
          const mid = 34 + 6 * Math.sin(x * 0.35);
          return <line key={i} x1={3 + i*5} x2={3 + i*5} y1={mid-height} y2={mid+height}
            opacity={1 - Math.abs(x)/30} stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" />;
        })}
      </svg>
      <span className="empty-thread__icon">
        <Sparkles size={26} aria-hidden="true" />
      </span>
      <p className="empty-thread__eyebrow">Buildify Intelligence</p>
      <p className="empty-thread__title">{isGuest ? 'Ask a question on the live web' : 'Ask anything about your business data'}</p>
      <p className="empty-thread__body">
        {isGuest ? 'Explore public data and check the sources behind each answer.' :
          'Ask a question in plain English and see the results and the query behind them.'}
      </p>
      <div className="empty-thread__starters" aria-label="Example questions">
        <p className="empty-thread__starters-label">Try asking</p>
        <div className="empty-thread__starters-row">
          {(isGuest ? WEB_STARTERS : STARTER_QUESTIONS).map((question, i) => {
            const Icon = STARTER_ICONS[i];
            return (
              <button
                key={question}
                type="button"
                className="empty-thread__chip"
                onClick={() => fillComposer(question)}
              >
                <Icon className="empty-thread__starter-icon" size={17} aria-hidden="true" />
                {question}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );

  // Guests, and registered users with data, invite a question directly.
  if (isGuest || hasData === true) {
    return questionInvite;
  }

  // Registered user, no data (or still checking): invite an upload first.
  return (
    <div className="empty-thread">
      {checking && hasData === null ? (
        <span className="empty-thread__loading" role="status">
          Loading your workspace…
        </span>
      ) : (
        <>
          <span className="empty-thread__icon">
            <FileUp size={22} aria-hidden="true" />
          </span>
          <p className="empty-thread__title">
            Add a CSV, PDF, or spreadsheet to get started
          </p>
          <p className="empty-thread__body">
            Upload your business data, then ask questions about it in plain
            English.
          </p>
          <button
            type="button"
            className="empty-thread__action"
            onClick={() => setPopoverOpen(true)}
          >
            Add a file
          </button>
          {popoverOpen && (
            <div className="empty-thread__popover">
              <UploadPopover onClose={() => setPopoverOpen(false)} />
            </div>
          )}
        </>
      )}
    </div>
  );
}
