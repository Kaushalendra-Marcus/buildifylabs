/**
 * MessageStream (F3 + F5 + F6) — the message-stream column region (specs/14
 * §3): the ONLY place visuals render. Renders the message list from the chat
 * store — the four `specs/14` §4 message types (user / answer / clarification /
 * fallback) plus the F5 system notices (§5.6: window-exhausted inline notice,
 * lifetime-cap card, error), the cold-start first-load state (§5.7), and the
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
import { ColdStartNotice } from './messages/ColdStartNotice';
import { ProcessRunning } from './messages/ProcessRunning';
import { useScopeStore } from './scope-store';
import { EmptyThread } from './messages/EmptyThread';
import './message-stream.css';

function isGreeting(query: unknown) {
  return typeof query === 'string' &&
    /^(?:(?:hi+|hey+|hello+|hiya|greetings)(?:\s+there)?|good\s+(?:morning|afternoon|evening)|👋)[\s!?.…,👋\p{Emoji_Modifier}]*$/iu.test(query.trim());
}

export function MessageStream() {
  const allMessages = useChatStore((state) => state.messages);
  const activeConversationId = useChatStore((state) => state.activeConversationId);
  const messages = messagesForConversation(allMessages, activeConversationId);
  const pending = useChatStore((state) => state.pending);
  const pendingStage = useChatStore((state) => state.pendingStage);
  const streamingText = useChatStore((state) => state.streamingText);
  const scope = useScopeStore((state) => state.scope);

  const last = messages.at(-1);
  const greetingPending = last?.role === 'user' && isGreeting(last.content);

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
            return <AssistantMessage key={message.id} message={message} />;
          }
          return <SystemNotice key={message.id} message={message} />;
        })}
        {streamingText !== null && streamingText.length > 0 && (
          <div
            className="message message--assistant-streaming"
            role="status"
            aria-label="Answer streaming"
          >
            <AssistantIdentity />
            {/* sourceCount 0: mid-stream citations stay plain text, never dead links. */}
            <AnswerProse answer={streamingText} />
            <span className="streaming-cursor" aria-hidden="true" />
          </div>
        )}
        {pending === 'cold-start' && <ColdStartNotice />}
        {!greetingPending && (pending === 'searching' || pending === 'judging' || pending === 'thinking') && (
          <ProcessRunning liveWeb={scope === 'live_web'} stage={pending} serverStage={pendingStage} />
        )}
      </div>
    </div>
  );
}
