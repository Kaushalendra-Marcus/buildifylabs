/**
 * VisualCard (F4) — the plain type→component lookup for the 7 visual types
 * (specs/14 §4.2 step 2 + §8: "no interception layer"). Each visual renders
 * inline via its matching component; an unrecognized `visual_type` degrades
 * to UnknownVisualCard rather than crashing the message.
 *
 * The `props` casts below are the single boundary between the frozen
 * contract's union type (`VisualProps`) and each component's narrowed props —
 * the backend contract (visuals.ts) guarantees the shape per type.
 */
import type {
  AlertProps,
  ComparisonProps,
  GraphProps,
  InsightProps,
  MetricProps,
  StatusProps,
  TableProps,
} from '../../lib/schemas/visuals';
import type { VisualOutput } from '../../types/chat';
import { AlertList } from './AlertList';
import { BusinessSummaryTable } from './BusinessSummaryTable';
import { ComparisonCard } from './ComparisonCard';
import { SeriesComparison } from './SeriesComparison';
import { isAnnualComparison } from './visual-meta';
import { AnnualViews, CategoryViews, TableViews } from './ChartViews';
import { GraphCard } from './GraphCard';
import { InsightCard } from './InsightCard';
import { MetricCard } from './MetricCard';
import { StatusBadge } from './StatusBadge';
import { UnknownVisualCard } from './UnknownVisualCard';
import './visuals.css';

interface VisualCardProps {
  visual: VisualOutput;
  /** Enlarged chart canvas for the read-only presentation deck. */
  presentation?: boolean;
  allowCharts?: boolean;
}

export function VisualCard({ visual, presentation = false, allowCharts = true }: VisualCardProps) {
  switch (visual.visual_type) {
    case 'metric':
      return <MetricCard props={visual.props as MetricProps} />;
    case 'graph':
      if (
        visual.provenance?.intent === 'leaderboard' &&
        visual.provenance.units === 'percent'
      ) {
        const { labels, datasets } = visual.props as GraphProps;
        const scores = datasets[0]?.values;
        if (
          datasets.length === 1 &&
          labels.length === scores.length &&
          scores.every(
            (n) => n !== null && Number.isFinite(n) && n >= 0 && n <= 100,
          )
        ) {
          return (
            <ol className="score-list" aria-label={visual.title + ' scores'}>
              {labels.map((label, i) => (
                <li key={i}>
                  <span className="score-rank" aria-hidden="true">
                    {i + 1}
                  </span>
                  <span className="score-model">{label}</span>
                  <strong>{scores[i]}%</strong>
                  <span className="score-track" aria-hidden="true">
                    <span style={{ width: scores[i] + '%' }} />
                  </span>
                </li>
              ))}
            </ol>
          );
        }
      }
      if (!presentation && isAnnualComparison(visual.props as GraphProps)) {
        return (
          <SeriesComparison
            graph={visual.props as GraphProps}
            title={visual.title}
          />
        );
      }
      if (!presentation) {
        return <CategoryViews publicSeries={visual.provenance?.intent === 'public_series'} grouped={visual.provenance?.intent === "grouped_total"} graph={visual.props as GraphProps} title={visual.title} />;
      }
      return (
        <GraphCard
          props={visual.props as GraphProps}
          title={visual.title}
          presentation={presentation}
        />
      );
    case 'table':
      if (presentation || !allowCharts) return <BusinessSummaryTable publicSeries={visual.provenance?.intent === 'public_series'} props={visual.props as TableProps} />;
      if (visual.provenance?.intent === 'annual_revenue') {
        return <AnnualViews table={visual.props as TableProps} title={visual.title} />;
      }
      return <TableViews publicSeries={visual.provenance?.intent === 'public_series'} table={visual.props as TableProps} title={visual.title} />;
    case 'comparison':
      return <ComparisonCard props={visual.props as ComparisonProps} />;
    case 'insight':
      return <InsightCard props={visual.props as InsightProps} />;
    case 'alert':
      return <AlertList props={visual.props as AlertProps} />;
    case 'status':
      return <StatusBadge props={visual.props as StatusProps} />;
    default:
      return <UnknownVisualCard visual={visual} />;
  }
}
