/**
 * AssistantMessage dispatcher — maps a `PipelineOutput` to one of the three
 * assistant message kinds (specs/14 §4.2–4.4) via `classifyAssistantOutput`:
 *   - answer (4.2) → AssistantAnswer (prose, visuals grid, insights, trust
 *     footer, news row)
 *   - clarification (4.3) → ClarificationMessage (quick-pick, accent edge)
 *   - fallback (4.4) → FallbackMessage (degraded neutral notice) — unless the
 *     user has no data at all, in which case the fallback is the no-data
 *     messaging (F6 §6 / 07 edge case 2), not a generic empty.
 */
import type { AssistantChatMessage } from '../chat-store';
import { classifyAssistantOutput } from '../chat-store';
import { useChatStore } from '../chat-store';
import { invalidSavedResult } from '../answer-quality';
import { useScopeStore } from '../scope-store';
import { AssistantIdentity } from './AssistantIdentity';
import { FollowUpChips } from './FollowUpChips';
import { SavedRevenue } from './SavedRevenue';
import { AssistantAnswer } from './AssistantAnswer';
import { ClarificationMessage } from './ClarificationMessage';
import { FallbackMessage } from './FallbackMessage';
import { NoDataMessage } from './NoDataMessage';

function hasInvalidComparison(output: AssistantChatMessage['output']) {
  return output.visuals.some(v => ['Products compared', 'Cited amounts compared'].includes(v.title)) &&
    /\brevenues?\b/i.test(String(output.research_state?.canonical_query ?? output.answer)) &&
    !output.visuals.some(v => v.provenance?.intent === 'annual_revenue');
}

export function AssistantMessage({ message, question }: { message: AssistantChatMessage; question?: string }) {
  const hasData = useChatStore((state) => state.hasData);
  const scope = useScopeStore((state) => state.scope);
  const kind = classifyAssistantOutput(message.output);
  if (kind === 'clarification') {
    return <ClarificationMessage output={message.output} />;
  }
  if (kind === 'fallback') {
    // A degraded response while the user provably has no data is the no-data
    // messaging (07 edge case 2), not a generic "couldn't answer" notice.
    // However, live web queries don't require data, so don't show no-data message.
    if (hasData === false && scope !== 'live_web') {
      return <NoDataMessage />;
    }
    return <FallbackMessage reason={message.output.answer} />;
  }
  const query = question || String(message.output.research_state?.canonical_query ?? '');
  if (invalidSavedResult(message.output, query)) {
    return (
      <div className="message message--assistant-answer">
        <AssistantIdentity />
        <p>The saved result couldn’t be verified against the requested comparison.</p>
        {scope === 'live_web' && !/\b(these|those|them|their|same)\b/i.test(query) && <FollowUpChips followups={[query]} />}
      </div>
    );
  }
  if (hasInvalidComparison(message.output)) return <SavedRevenue message={message} />;
  return <AssistantAnswer question={query} output={message.output} answeredAt={message.createdAt} conversationId={message.conversationId} />;
}