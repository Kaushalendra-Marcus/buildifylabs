/**
 * VisualCardsGrid (4.2 step 2) — the inline visual card layout rule from
 * specs/14 §4.2: `repeat(auto-fit, minmax(240px, 1fr))`, with `graph` and
 * `table` spanning two columns.
 *
 * F3 lays the GRID (title + `data-visual-type` + wide-span classes);
 * F4 fills each card with the real per-`visual_type` component via the
 * plain type→component lookup in `VisualCard`.
 *
 * InsightDeck layer: each card is a figure with a readable title and a
 * one-sentence insight subtitle, and the whole answer can open in a
 * read-only presentation deck.
 */
import { useState } from 'react';
import { Citation } from '../../../components/Citation';
import { Play, Code2, BrainCircuit, ChartNoAxesColumn } from 'lucide-react';
import type { VisualOutput } from '../../../types/chat';
import { VisualCard } from '../../../components/visuals/VisualCard';
import type { GraphProps } from '../../../lib/schemas/visuals';
import { formatCompactNumber } from '../../../lib/format';
import { currencyPrefix, seriesDisplay, visualSubtitle } from '../../../components/visuals/visual-meta';
import { PresentationDeck } from './PresentationDeck';

const WIDE_VISUAL_TYPES = new Set(['graph', 'table', 'comparison']);

// A standalone chart can supply its own headline, but only if there is
// one unambiguous maximum and every category has a measurement.
function chartHigh(visual: VisualOutput) {
  if (visual.visual_type !== 'graph') return null;
  const { chart_type, datasets, labels, currency } = visual.props as GraphProps;
  if (chart_type === 'pie' || datasets.length !== 1 || labels.length < 2) return null;
  const { values } = datasets[0];
  if (values.length !== labels.length || !values.every((v): v is number => v !== null && Number.isFinite(v))) return null;
  const high = values.reduce((a, b) => Math.max(a, b));
  const index = values.indexOf(high);
  if (index !== values.lastIndexOf(high) || !labels[index]?.trim()) return null;
  const prefix = currencyPrefix(currency);
  return (
    <div className="chart-high">
      <span>Highest value</span>
      <strong title={prefix + high}>{prefix}{Math.abs(high) < 1 ? seriesDisplay(high) : formatCompactNumber(high)}</strong>
      <span>{labels[index]}</span>
    </div>
  );
}

export function VisualCardsGrid({ visuals, allowCharts = true }: { visuals: VisualOutput[]; allowCharts?: boolean }) {
  const [presenting, setPresenting] = useState(false);

  if (visuals.length === 0) return null;
  const ranked = visuals.every((v) => v.provenance?.intent === 'leaderboard');

  return (
    <div className={ranked ? 'visual-deck ranked-deck' : 'visual-deck'}>
      <div className="visual-deck__toolbar">
        <p className="visual-deck__label">
          {ranked ? 'Benchmark results' : 'Visual analysis'}
        </p>
        <button
          type="button"
          className="visual-deck__present"
          onClick={() => setPresenting(true)}
          aria-haspopup="dialog"
          aria-label={`Present ${visuals.length} visual${visuals.length === 1 ? '' : 's'}`}
        >
          <Play size={13} aria-hidden="true" fill="currentColor" />
          Present
        </button>
      </div>

      <div
        className="visual-cards-grid"
        role="group"
        aria-label="Visual results"
      >
        {visuals.map((visual, index) => {
          const isWide = !ranked && WIDE_VISUAL_TYPES.has(visual.visual_type);
          const ids = visual.provenance?.source_ids;
          const ref =
            Array.isArray(ids) && /^web:\d+$/.test(ids[0])
              ? Number(ids[0].slice(4)) + 1
              : 0;
          const Icon =
            visual.title === 'Coding'
              ? Code2
              : visual.title === 'Reasoning'
                ? BrainCircuit
                : ChartNoAxesColumn;
          const high = !ranked && visuals.length === 1 && allowCharts ? chartHigh(visual) : null;
          const subtitle = high && !visual.subtitle && (visual.props as GraphProps).chart_type === 'bar'
            ? null : visualSubtitle(visual);
          const card = <VisualCard visual={visual} allowCharts={allowCharts} />;
          return (
            <figure
              key={`${visual.visual_type}-${index}`}
              className={[
                'visual-cards-grid__card',
                isWide ? 'visual-cards-grid__card--wide' : '',
              ]
                .filter(Boolean)
                .join(' ')}
              data-visual-type={visual.visual_type}
            >
              <figcaption className="visual-cards-grid__caption">
                {ranked && (
                  <span className="board-icon">
                    <Icon size={19} aria-hidden="true" />
                  </span>
                )}
                <p className="visual-cards-grid__title">
                  {visual.title}
                  {ranked && ref > 0 && <Citation index={ref} />}
                </p>
                {subtitle && (
                  <p className="visual-cards-grid__subtitle">{subtitle}</p>
                )}
              </figcaption>
              {high ? (
                <div className="chart-summary">
                  {high}
                  <div className="chart-summary__plot">{card}</div>
                </div>
              ) : card}
            </figure>
          );
        })}
      </div>

      {presenting && (
        <PresentationDeck
          visuals={visuals}
          onClose={() => setPresenting(false)}
        />
      )}
    </div>
  );
}
