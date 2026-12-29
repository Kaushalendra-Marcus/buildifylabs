import { useChatStore, type AssistantChatMessage } from '../chat-store';
import { useScopeStore } from '../scope-store';
import { AssistantIdentity } from './AssistantIdentity';
import { FollowUpChips } from './FollowUpChips';

const families = new Map([
  ['Claude', 'Anthropic'], ['GPT', 'OpenAI'], ['Gemini', 'Alphabet'],
  ['Grok', 'xAI'], ['Llama', 'Meta'], ['DeepSeek', 'DeepSeek'], ['Qwen', 'Alibaba'],
]);

// Older answers used prices pulled from unrelated snippets. Keep the saved
// message intact and let the reader explicitly run a fresh, scoped search.
export function SavedRevenue({ message }: { message: AssistantChatMessage }) {
  const messages = useChatStore(state => state.messages);
  const scope = useScopeStore(state => state.scope);
  const history = messages.slice(0, messages.indexOf(message))
    .filter(m => m.conversationId === message.conversationId);
  const question = history.at(-1);
  const prior = history.at(-2);
  const years = question?.role === 'user' &&
    question.content.match(/\b(?:last|past|previous)\s+([2-9]|10)\s+years?\b/i)?.[1];
  const providers = new Set<string>();
  if (prior?.role === 'assistant' && question?.role === 'user' &&
      /\b(these|those|their|them|above|same)\b/i.test(question.content)) {
    for (const v of prior.output.visuals) {
      if (v.provenance?.intent !== 'leaderboard' || !('labels' in v.props)) continue;
      for (const label of v.props.labels ?? []) {
        const name = families.get(String(label).split(/[\s‑-]/)[0]);
        if (name) providers.add(name);
      }
    }
  }
  return (
    <div className="message message--assistant-answer">
      <AssistantIdentity />
      <strong>Revenue comparison unavailable</strong>
      <p>The saved chart used unrelated amounts. Those figures can’t establish annual company revenue.</p>
      {years && providers.size > 0 && scope === 'live_web' && (
        <FollowUpChips followups={['Compare annual company revenue for ' +
          [...providers].join(', ') + ' over the last ' + years + ' years']} />
      )}
    </div>
  );
}
