import { ChartNoAxesCombined, Database, Globe, Layers, ScanSearch, TextAlignStart } from 'lucide-react';
import type { SourceScope } from '../../../types/chat';

const stages = {
  judging: [ScanSearch, 'Checking the evidence'],
  narrating: [TextAlignStart, 'Writing your answer'],
  visuals: [ChartNoAxesCombined, 'Preparing the results'],
} as const;

const sources = {
  own_data: [Database, 'Reading your data'],
  live_web: [Globe, 'Searching the web'],
  both: [Layers, 'Checking your data and the web'],
} as const;

export function ProcessRunning({ scope, serverStage }: {
  scope: SourceScope;
  serverStage: string | null;
}) {
  const [Icon, label] = serverStage && Object.hasOwn(stages, serverStage)
    ? stages[serverStage as keyof typeof stages]
    : serverStage === 'evidence' ? sources[scope] : [ScanSearch, 'Reading your question'] as const;

  return (
    <div className="answer-progress" role="status" aria-live="polite" aria-atomic="true">
      <Icon size={17} aria-hidden="true" />
      <span>{label}</span>
      <span className="answer-progress__pulse" aria-hidden="true"><i /><i /><i /></span>
    </div>
  );
}
