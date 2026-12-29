import { useState } from 'react';
import type { GraphProps } from '../../lib/schemas/visuals';
import { formatCompactNumber } from '../../lib/format';
import { GraphCard } from './GraphCard';

export function SeriesComparison({
  graph,
  title,
}: {
  graph: GraphProps;
  title: string;
}) {
  const { labels, datasets } = graph;
  const [selected, select] = useState<string | null>(null);
  const year =
    selected && labels.includes(selected)
      ? selected
      : labels[labels.length - 1];
  const index = labels.indexOf(year);
  const rows = datasets.map(({ name, values }) => ({
    name,
    value: values[index]!,
    previous: values[index - 1],
  }));
  const max = Math.max(...rows.map((row) => row.value));
  const money = graph.currency === 'USD';
  const format = (v: number) => (money ? '$' : '') + formatCompactNumber(v);
  return (
    <section className="annual-comparison" aria-label={title}>
      <div className="period-picker" role="group" aria-label="Comparison year">
        {labels.map((y) => (
          <button
            key={y}
            type="button"
            aria-pressed={year === y}
            onClick={() => select(y)}
          >
            {y}
          </button>
        ))}
      </div>
      <div className="versus-cards" aria-live="polite">
        {rows.map(({ name, value, previous }) => {
          const change = previous ? (value / previous - 1) * 100 : null;
          return (
            <div className="versus-stat" key={name}>
              <span>{name}</span>
              <strong title={value.toLocaleString()}>{format(value)}</strong>
              {change !== null && (
                <small
                  data-direction={
                    change > 0 ? 'up' : change < 0 ? 'down' : 'flat'
                  }
                >
                  {change > 0 ? '+' : ''}
                  {change.toFixed(1)}% vs {labels[index - 1]}
                </small>
              )}
            </div>
          );
        })}
      </div>
      <ul
        className="visual-comparison__groups"
        aria-label={year + ' comparison'}
      >
        {rows.map(({ name, value }) => (
          <li
            className="visual-comparison__group"
            key={name}
            title={name + ' · ' + year + ' · ' + value.toLocaleString()}
          >
            <span>{name}</span>
            <span className="visual-comparison__group-track" aria-hidden="true">
              <span
                className="visual-comparison__group-fill"
                style={{ width: (max ? (value / max) * 100 : 0) + '%' }}
              />
            </span>
            <span className="visual-comparison__group-value">
              {format(value)}
            </span>
          </li>
        ))}
      </ul>
      <details className="series-trend">
        <summary>View trend across all years</summary>
        <GraphCard props={graph} title={title} />
      </details>
    </section>
  );
}
