/**
 * MessageStream (F3 + F5 + F6) — the message-stream column region (specs/14
 * §3): the ONLY place visuals render. Renders the message list from the chat
 * store — the four `specs/14` §4 message types (user / answer / clarification /
 * fallback) plus the F5 system notices (§5.6: window-exhausted inline notice,
 * lifetime-cap card, error), and the
 * F6 remaining states (§6): the empty-thread invite (guest / registered+no
 * files), the no-data question messaging, and the small inline thinking
 * indicator.
 */
import { messagesForConversation, useChatStore } from './chat-store';
import { UserMessage } from './messages/UserMessage';
import { AssistantMessage } from './messages/AssistantMessage';
import { AssistantIdentity } from './messages/AssistantIdentity';
import { AnswerProse } from './messages/AnswerProse';
import { SystemNotice } from './messages/SystemNotice';
import { ProcessRunning } from './messages/ProcessRunning';
import { useAnswerScope } from './scope-store';
import { EmptyThread } from './messages/EmptyThread';
import './message-stream.css';

import { useEffect, useState } from 'react';
import { VisualCardsGrid } from './messages/VisualCardsGrid';
import { isGreeting, resultVisuals } from './answer-quality';

function ChartSkeleton() {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setVisible(true), 350);
    return () => clearTimeout(timer);
  }, []);
  if (!visible) return null;
  return (
    <div className="chart-skeleton" role="status" aria-label="Preparing chart">
      <span>Preparing chart…</span>
      <div aria-hidden="true">
        {[32, 56, 42, 78, 60, 88].map(height => <i key={height} style={{ height: height + '%' }} />)}
      </div>
    </div>
  );
}

export function MessageStream() {
  const allMessages = useChatStore((state) => state.messages);
  const activeConversationId = useChatStore((state) => state.activeConversationId);
  const messages = messagesForConversation(allMessages, activeConversationId);
  const pending = useChatStore((state) => state.pending);
  const pendingStage = useChatStore((state) => state.pendingStage);
  const streamingText = useChatStore((state) => state.streamingText);
  const scope = useAnswerScope();
  const pendingId = useChatStore(state => state.pendingMessageId);
  const chartPending = useChatStore(state => state.chartPending);
  const streamingVisuals = useChatStore(state => state.streamingVisuals);
  const request = messages.find(message => message.id === pendingId);
  const question = request?.role === 'user' ? request.content : '';
  const preview = resultVisuals({ visuals: streamingVisuals, news_context: [] }, question, scope !== "own_data");
  const showPending = pending && (!pendingId || request);

  const greetingPending = isGreeting(question);

  // F6 §6: no messages yet → the empty-thread invite (guest / no-files).
  if (messages.length === 0) {
    return (
      <div className="message-stream" role="region" aria-label="Message stream">
        <EmptyThread />
      </div>
    );
  }

  return (
    <div className="message-stream" role="region" aria-label="Message stream">
      <div className="message-stream__list">
        {messages.map((message, index) => {
          if (message.role === 'user') {
            return <UserMessage key={message.id} message={message} />;
          }
          if (message.role === 'assistant') {
            const previous = messages[index - 1];
            const state = message.output.research_state;
            // Older saved greetings can carry charts generated from web snippets.
            const query = previous?.role === 'user' && previous.conversationId === message.conversationId
              ? previous.content : state?.canonical_query;
            if (state?.intent === 'greeting' || isGreeting(query)) {
              return (
                <div key={message.id} className="message message--assistant-answer">
                  <AssistantIdentity />
                  <p>{state?.intent === 'greeting' ? message.output.answer : 'Hi! How can I help you today?'}</p>
                </div>
              );
            }
            return <AssistantMessage key={message.id} message={message} question={typeof query === "string" ? query : undefined} />;
          }
          return <SystemNotice key={message.id} message={message} />;
        })}
        {showPending && !greetingPending && (streamingText || preview.length > 0) && (
          <div
            className="message message--assistant-answer message--assistant-streaming"
            role="status"
            aria-label="Answer streaming"
          >
            <AssistantIdentity />
            {/* sourceCount 0: mid-stream citations stay plain text, never dead links. */}
            {streamingText && <AnswerProse answer={streamingText} />}
            {preview.length > 0 && <VisualCardsGrid visuals={preview} />}
          </div>
        )}
        {!greetingPending && showPending && !streamingText && !preview.length && (
          <ProcessRunning scope={scope} serverStage={pendingStage} />
        )}
        {showPending && !greetingPending && chartPending && !streamingVisuals.length &&
          <ChartSkeleton key={pendingId} />}
      </div>
    </div>
  );
}
