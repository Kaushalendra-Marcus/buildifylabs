import { tableSeries } from './table-series';
import { useState } from 'react';
import { ChartColumn, ChartLine, ChartPie, Table2 } from 'lucide-react';
import type { GraphProps, TableProps } from '../../lib/schemas/visuals';
import { currencyPrefix, seriesDisplay } from './visual-meta';
import { GraphCard } from './GraphCard';
import { BusinessSummaryTable } from './BusinessSummaryTable';

const icons = { table: Table2, line: ChartLine, bar: ChartColumn, pie: ChartPie };
type View = keyof typeof icons;

function ViewPicker({ views, selected, onChange }: {
  views: View[];
  selected: View;
  onChange: (view: View) => void;
}) {
  return (
    <div className="chart-views" role="group" aria-label="Display as">
      {views.map(view => {
        const Icon = icons[view];
        return (
          <button key={view} type="button" aria-pressed={selected === view} onClick={() => onChange(view)}>
            <Icon size={15} aria-hidden="true" />
            {view[0].toUpperCase() + view.slice(1)}
          </button>
        );
      })}
    </div>
  );
}

// Only convert the annual provider table's explicit USD format. Do not infer
// currency, periods or zeroes from arbitrary search snippets or missing cells.
function annualSeries(table: TableProps): GraphProps | null {
  const [key, ...labels] = table.columns;
  if (key !== 'Company' || labels.length < 2 || !labels.every((y, i) =>
    /^20\d{2}$/.test(y) && (!i || +y === +labels[i - 1] + 1))) return null;

  const datasets: GraphProps['datasets'] = [];
  for (const [label, ...cells] of table.values) {
    if (cells.length !== labels.length) return null;
    const values = [];
    for (const cell of cells) {
      if (cell === '—') {
        values.push(null);
        continue;
      }
      const match = /^\$(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d+))?([MB])$/.exec(String(cell));
      if (!match) return null;
      const amount = Number(match[1].replaceAll(',', '') + '.' + (match[2] || '0'));
      if (!Number.isFinite(amount)) return null;
      values.push(Math.round(amount * (match[3] === 'B' ? 1e9 : 1e6)));
    }
    if (values.some(v => v !== null)) {
      datasets.push({ name: String(label).replace(/\s*\[\d+\]$/, ''), values });
    }
  }
  return datasets.length ? { chart_type: 'line', labels, currency: 'USD', datasets } : null;
}

export function AnnualViews({ table, title }: { table: TableProps; title: string }) {
  const [view, select] = useState<View>('table');
  const graph = annualSeries(table);
  if (!graph) return <BusinessSummaryTable props={table} />;
  const hasTrend = graph.datasets.some(d => d.values.some((v, i) =>
    v !== null && i > 0 && d.values[i - 1] !== null));
  const sources = new Map<string, number>();
  for (const [label] of table.values) {
    const match = /^(.*?)\s*\[(\d+)\]$/.exec(String(label));
    if (match) sources.set(match[1], Number(match[2]));
  }
  const omitted = table.values.filter(row => row.slice(1).every(cell => cell === '—'));
  return (
    <>
      <ViewPicker views={hasTrend ? ['table', 'line', 'bar'] : ['table', 'bar']} selected={view} onChange={select} />
      {view === 'table' ? <BusinessSummaryTable props={table} /> : (
        <>
          <GraphCard props={{ ...graph, chart_type: view }} title={title} companySources={sources} />
          {omitted.length > 0 && <small>No annual figures for {omitted.map(row => row[0]).join(', ')}.</small>}
        </>
      )}
    </>
  );
}

export function CategoryViews({ graph, title, grouped, publicSeries }: {
  graph: GraphProps; title: string; grouped: boolean; publicSeries?: boolean;
}) {
  const [override, select] = useState<View | null>(null);
  const { labels, datasets, chart_type } = graph;
  const series = datasets[0];
  const chronological = labels.every((label, i) =>
    /^\d{4}(-\d{2}){0,2}$/.test(label) && label.length === labels[0].length &&
    Number.isFinite(Date.parse(label)) && new Date(label).toISOString().startsWith(label) &&
    (i === 0 || label > labels[i - 1]));
  const trend = (chart_type === 'line' && (grouped || chronological)) || (chart_type === 'bar' && chronological);
  const additive = chart_type === 'pie' ||
    (chart_type === 'bar' && /\(SUM\)$/i.test(series?.name ?? ''));
  const canShare = additive && series?.values.every(n => n !== null && n >= 0)
    && series.values.some(n => n !== null && n > 0);
  if (datasets.length !== 1 || labels.length < 2 || (!trend && chart_type !== 'bar' && !canShare)) {
    return <GraphCard props={graph} title={title} />;
  }
  const views: View[] = trend ? ['line', 'bar', 'table']
    : canShare ? ['bar', 'pie', 'table'] : ['bar', 'table'];
  const view = override && views.includes(override) ? override : chart_type;
  const prefix = currencyPrefix(graph.currency);
  return (
    <>
      <ViewPicker views={views} selected={view} onChange={select} />
      {view === 'table' ? (
        <BusinessSummaryTable publicSeries={publicSeries} props={{
          columns: [title.split(' by ')[1] || (trend ? 'Period' : 'Group'), series.name.replace(/\s*\(SUM\)$/i, '')],
          values: labels.map((label, i) => {
            const value = series.values[i];
            return [label, value == null ? '—' : publicSeries && !prefix ? value : prefix + value.toLocaleString('en-US', {maximumFractionDigits: 10})];
          }),
        }} />
      ) : <GraphCard props={{ ...graph, chart_type: view }} title={title} />}
      {view === 'pie' && <small>Share of the displayed total</small>}
    </>
  );
}

export function TableViews({ table, title, publicSeries }: { table: TableProps; title: string; publicSeries?: boolean }) {
  const [view, select] = useState<View>('table');
  const [index, setIndex] = useState(0);
  const measures = tableSeries(table);
  const series = measures[index] ?? measures[0];
  if (!series) return <BusinessSummaryTable publicSeries={publicSeries} props={table} />;
  const { temporal, pie, labels, name, values, unit } = series;
  const views: View[] = ['table', 'bar'];
  if (temporal) views.push('line');
  if (pie) views.push('pie');
  const active = views.includes(view) ? view : 'table';
  const maximum = Math.max(...values.map(v => v ?? 0));
  return (
    <>
      <ViewPicker views={views} selected={active} onChange={select} />
      {active === 'table' ? <BusinessSummaryTable publicSeries={publicSeries} props={table} /> : (
        <>
          <div className="measure-selector">
            {measures.length === 1 ? name : (
              <select aria-label="Measure" value={index} onChange={e => setIndex(Number(e.target.value))}>
                {measures.map((m, i) => <option key={i} value={i}>{m.name}</option>)}
              </select>
            )}
          </div>
          {active === 'bar' && values.every(v => v === null || v >= 0) ? (
            <ol className="measure-bars" aria-label={name}>
              {labels.map((label, i) => (
                <li key={label}>
                  <span>{label}</span><strong>{publicSeries && values[i] != null ? seriesDisplay(values[i]) : series.text[i] || '—'}</strong>
                  {values[i] !== null && <div><i style={{ width: (maximum ? 100 * values[i] / maximum : 0) + '%' }} /></div>}
                </li>
              ))}
            </ol>
          ) : (
            <GraphCard title={title} suffix={unit === '%' ? '%' : ''} props={{
              chart_type: active, labels, datasets: [{ name, values }],
              currency: unit === '$' ? 'USD' : unit === '₹' ? 'INR' : undefined,
            }} />
          )}
        </>
      )}
    </>
  );
}
