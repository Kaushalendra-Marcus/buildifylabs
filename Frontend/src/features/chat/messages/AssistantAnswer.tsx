/**
 * AssistantAnswer (specs/14 §4.2) — the normal answer. A single left-aligned
 * block, NO bubble background (structured response, not a short chat turn):
 *   1. `answer` prose with `[n]` citation superscripts → source cards
 *   2. VisualCardsGrid — `repeat(auto-fit, minmax(240px, 1fr))`; graph/table
 *      span 2 columns (F3 lays the grid, F4 fills the cards)
 *   3. DataSources — expandable "· N sources" receipt (your-data + live web)
 *   4. ProcessTrace — expandable "· Process · N steps" (derived, no fake ms)
 *   5. InsightsStrip — collapsed "· Insights · N items", hedged copy
 *   6. TrustFooter — ALWAYS visible: show-the-query | evidence limits | flag
 *   7. News-context row — only when `news_context` is non-empty
 */
import type { TableProps } from '../../../lib/schemas/visuals';
import { SourceContext } from '../../../components/source-context';
import { Newspaper } from 'lucide-react';
import { useId, useState } from 'react';
import type { PipelineOutput } from '../../../types/chat';
import { AssistantIdentity } from './AssistantIdentity';
import { AnswerProse } from './AnswerProse';
import { FollowUpChips } from './FollowUpChips';
import { VisualCardsGrid } from './VisualCardsGrid';
import { DataSources } from './DataSources';
import { ProcessTrace } from './ProcessTrace';
import { InsightsStrip } from './InsightsStrip';
import { TrustFooter } from './TrustFooter';
import { deriveSources } from './evidence';
import { useReportsStore } from '../../reports/reports-store';

function evidenceCaution(output: PipelineOutput, sourceCount: number) {
  if (!(output.confidence >= 0 && output.confidence < 0.7)) return;
  const notes = output.research_state?.sql_sanity;
  if (Array.isArray(notes) && typeof notes[0]?.message === 'string') return notes[0].message;
  if (output.sql_query && output.data_preview?.length) {
    return 'This result is uncertain. Review the query and sample rows.';
  }
  return sourceCount
    ? 'Some details are uncertain. Check the sources before relying on them.'
    : 'No supporting source is available. Check the details independently.';
}

export function AssistantAnswer({
  output,
  answeredAt,
  conversationId = 'default',
}: {
  output: PipelineOutput;
  answeredAt?: number;
  conversationId?: string;
}) {
  const sourceId = useId();
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const sourceCount =
    output.web_sources?.length || deriveSources(output).length;
  // Scope-downgrade disclosure: the backend records the kill-switch fallback
  // in research_state — surface it in the trust footer, never silently.
  const scopeDowngraded = output.research_state?.scope_downgraded === true;
  const pinReport = useReportsStore((s) => s.pinReport);
  const reports = useReportsStore((s) => s.reports);
  const [justPinned, setJustPinned] = useState(false);
  const alreadyPinned =
    output.query_log_id !== null &&
    reports.some((r) => r.output.query_log_id === output.query_log_id);
  const pinned = justPinned || alreadyPinned;

  // Source fragments are not presentation data. Keep original citation indices.
  const excerpts = output.visuals.filter((v) => {
    if (v.visual_type !== 'table') return false;
    const columns = (v.props as TableProps).columns?.join('|');
    return (
      (v.title === 'Figures cited' && columns === 'Figure|Context') ||
      (v.title === 'Recommended' && columns === 'Item|Source')
    );
  });
  const visuals = output.visuals.filter((v) => !excerpts.includes(v));
  const query = output.research_state?.canonical_query;
  const unsupported =
    visuals.length === 0 &&
    excerpts.length > 0 &&
    !/\[\d+\]/.test(output.answer) &&
    typeof query === 'string' &&
    /\btop\s+\d+\b/i.test(query) &&
    /\brevenues?\b/i.test(query) &&
    /\byears?\b/i.test(query);
  return (
    <div className="message message--assistant-answer">
      <AssistantIdentity />
      <SourceContext.Provider
        value={{
          id: sourceId,
          count: sourceCount,
          open: () => setSourcesOpen(true),
        }}
      >
        <AnswerProse
          answer={
            unsupported
              ? 'This ranking has no cited annual comparison. Run the comparison again to check the available years.'
              : output.answer
          }
        />
        <VisualCardsGrid visuals={visuals} />
      </SourceContext.Provider>

      <div className="answer-evidence">
        <DataSources
          output={output}
          sourceId={sourceId}
          open={sourcesOpen}
          onToggle={() => setSourcesOpen(!sourcesOpen)}
        />
        <ProcessTrace output={{ ...output, visuals }} />

        {!unsupported && (
          <InsightsStrip
            insights={output.insights}
            rootCauses={output.root_causes}
            recommendations={output.recommendations}
          />
        )}
      </div>

      <TrustFooter
        queryLogId={output.query_log_id}
        sqlQuery={output.sql_query}
        dataPreview={output.data_preview}
        caution={unsupported ? undefined : evidenceCaution(output, sourceCount)}
        answeredAt={answeredAt}
        scopeDowngraded={scopeDowngraded}
        pinned={pinned}
        onPin={() => {
          pinReport(output, conversationId);
          setJustPinned(true);
        }}
      />

      <FollowUpChips
        followups={unsupported ? [query] : (output.followups ?? [])}
      />

      {!unsupported && output.news_context.length > 0 && (
        <div className="news-context-row">
          <p className="news-context-row__label">
            <Newspaper size={13} aria-hidden="true" />
            From the web
          </p>
          <ul className="news-context-row__list">
            {output.news_context.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
