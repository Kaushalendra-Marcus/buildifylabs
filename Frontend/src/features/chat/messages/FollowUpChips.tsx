import { sendChat } from '../send-chat';
/**
 * FollowUpChips — tap-to-ask follow-up questions under a normal answer.
 *
 * Sends the tapped question as a brand-new user message through the same
 * quota-aware path as a clarification pill. Renders nothing
 * when the answer carries no follow-ups.
 */
import { useAnswerScope } from '../scope-store';

function directRequest(question: string) {
  const task = question.replace(/^(?:would you like|do you want) (?:me )?to (?:see |view |know )?/i, '');
  if (task === question) return question;
  const request = /^(compare|show|list|plot|chart|rank)\b/i.test(task) ? task : 'Show ' + task;
  return request[0].toUpperCase() + request.slice(1).replace(/\?$/, '');
}

export function FollowUpChips({ followups }: { followups: string[] }) {
  const scope = useAnswerScope();

  if (followups.length === 0) return null;

  const handleFollowUp = async (question: string) => {
    await sendChat(question, scope);
  };

  return (
    <div className="followup-chips" aria-label="Suggested follow-up questions">
      {followups.map(directRequest).map((question) => (
        <button
          key={question}
          type="button"
          className="followup-chips__chip"
          onClick={() => void handleFollowUp(question)}
        >
          {question}
        </button>
      ))}
    </div>
  );
}
