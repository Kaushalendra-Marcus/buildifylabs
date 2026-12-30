/**
 * GraphCard (F4) — `graph` visual (src/lib/schemas/visuals.ts). A Recharts
 * chart switched on `chart_type` (line / bar / pie / area). Spans two columns
 * in the grid (specs/14 §4.2). Dataset colours come from the design tokens so
 * both themes stay correct.
 *
 * InsightDeck rules applied here: one chart never uses more than five
 * colours (pie slices fold into an "Other" bucket), axis/legend text is
 * readable rather than muted, and the presentation variant gets a larger
 * canvas without changing the chart's data.
 */
import { useState } from 'react';
import { Citation } from '../Citation';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { GraphProps } from '../../lib/schemas/visuals';
import { currencyPrefix } from './visual-meta';
import { formatCompactNumber } from '../../lib/format';

const DATASET_COLORS = [
  'var(--accent)',
  'var(--success)',
  'var(--warning)',
  'var(--danger)',
  'var(--chart-pie-4)',
];

/** InsightDeck ceiling: never encode more than five series/categorical
 * colours in one chart. The fifth colour exists; a sixth would repeat. */
const MAX_SERIES = 5;
const MAX_PIE_SLICES = 5;

/** Donut ramp fallbacks (dark theme) — live values come from the
 * `--chart-pie-*` tokens so the ramp follows the theme. */
const PIE_COLOR_FALLBACKS = [
  '#ffbf48',
  '#c96a24',
  '#8f8a83',
  '#5f5a53',
  '#403b36',
];

interface PieSlice {
  name: string;
  value: number;
}

/** Fold a long tail into one honest "Other" slice so the donut never cycles
 * colours or presents two indistinguishable categories. */
function foldPieSlices(slices: PieSlice[]): PieSlice[] {
  if (slices.length <= MAX_PIE_SLICES) return slices;
  const ranked = [...slices].sort((a, b) => b.value - a.value);
  const head = ranked.slice(0, MAX_PIE_SLICES - 1);
  const tail = ranked.slice(MAX_PIE_SLICES - 1);
  return [
    ...head,
    {
      name: `Other (${tail.length} categories)`,
      value: tail.reduce((sum, slice) => sum + slice.value, 0),
    },
  ];
}

// Resolve at paint time so entering chat or toggling themes updates existing
// slices and their legend together, including charts inside a portal.
function pieColor(index: number): string {
  const slot = index % PIE_COLOR_FALLBACKS.length;
  return `var(--chart-pie-${slot + 1}, ${PIE_COLOR_FALLBACKS[slot]})`;
}

const TOOLTIP_STYLE = {
  background: 'var(--surface-raised)',
  border: '1px solid var(--border-default)',
  borderRadius: 10,
  padding: '9px 12px',
  boxShadow: 'var(--elevation-card)',
  fontSize: 12,
  color: 'var(--text-secondary)',
};

const TOOLTIP_LABEL_STYLE = {
  color: 'var(--text-primary)',
  fontSize: 12,
  fontWeight: 600,
  marginBottom: 4,
};

/** Hover wash: a whisper of amber, never Recharts' default grey block. */
const BAR_CURSOR = {
  fill: 'color-mix(in srgb, var(--accent) 8%, transparent)',
  stroke: 'none',
};
const LINE_CURSOR = {
  stroke: 'color-mix(in srgb, var(--accent) 45%, transparent)',
  strokeDasharray: '4 4',
};

type Row = Record<string, string | number | null>;

function buildRows(props: GraphProps): Row[] {
  return props.labels.map((label, index) => {
    const row: Row = { label };
    for (const dataset of props.datasets) {
      const value = dataset.values[index];
      row[dataset.name] = Number.isFinite(value) ? value : null;
    }
    return row;
  });
}

interface GraphCardProps {
  suffix?: string;
  props: GraphProps;
  title?: string;
  presentation?: boolean;
  companySources?: Map<string, number>;
}

export function GraphCard({
  suffix = "",
  props,
  title,
  presentation = false,
  companySources,
}: GraphCardProps) {
  const { chart_type, labels, datasets } = props;
  const [hidden, setHidden] = useState<string[]>([]);
  const prefix = currencyPrefix(props.currency);
  const data = buildRows(props);
  const chartHeight = presentation ? 440 : 240;
  const donutHeight = presentation ? 360 : 200;
  const chartLabel = title
    ? `${title} — ${chart_type} chart`
    : `${chart_type} chart`;
  if (chart_type === 'pie') {
    const pieData = foldPieSlices(
      labels.map((label, index) => ({
        name: label,
        value: Math.max(0, datasets[0]?.values[index] ?? 0),
      })).filter((slice) => slice.value > 0),
    );
    const total = pieData.reduce((sum, slice) => sum + slice.value, 0);
    return (
      <div
        className={[
          'visual-graph',
          'visual-graph--donut',
          presentation ? 'visual-graph--presentation' : '',
        ]
          .filter(Boolean)
          .join(' ')}
        role="img"
        aria-label={chartLabel}
      >
        <div className="visual-donut__chart">
          <ResponsiveContainer width="100%" height={donutHeight}>
            <PieChart>
              <Pie
                isAnimationActive={false}
                data={pieData}
                dataKey="value"
                nameKey="name"
                innerRadius={presentation ? 100 : 54}
                outerRadius={presentation ? 148 : 80}
                paddingAngle={2}
                stroke="var(--surface-card)"
                strokeWidth={presentation ? 4 : 3}
              >
                {pieData.map((slice, index) => (
                  <Cell
                    key={`${slice.name}-${index}`}
                    fill={pieColor(index)}
                  />
                ))}
              </Pie>
              <Tooltip
                contentStyle={TOOLTIP_STYLE}
                labelStyle={TOOLTIP_LABEL_STYLE}
                formatter={(value) => prefix + Number(value).toLocaleString() + suffix}
              />
            </PieChart>
          </ResponsiveContainer>
          <div
            className="visual-donut__center"
            style={{ height: donutHeight }}
            aria-hidden="true"
          >
            <span className="visual-donut__total" title={prefix + total.toLocaleString() + suffix}>
              {prefix}{formatCompactNumber(total)}{suffix}
            </span>
            <span className="visual-donut__caption">total</span>
          </div>
        </div>
        <ul className="visual-donut__legend">
          {pieData.map((slice, index) => (
            <li key={`${slice.name}-${index}`}>
              <i aria-hidden="true" style={{ background: pieColor(index) }} />
              <span className="visual-donut__legend-name">{slice.name}</span>
              <span>{prefix}{slice.value.toLocaleString()}{suffix}</span>
              <span className="visual-donut__legend-value">
                {total > 0
                  ? `${((slice.value / total) * 100).toFixed(1)}%`
                  : '—'}
              </span>
            </li>
          ))}
        </ul>
      </div>
    );
  }

  const visibleDatasets = datasets.slice(0, MAX_SERIES);
  const shownCount = visibleDatasets.filter(d => !hidden.includes(d.name)).length;
  const hiddenSeriesCount = datasets.length - visibleDatasets.length;

  const monthly = labels.every(label => /^\d{4}-(0[1-9]|1[0-2])$/.test(label));
  const sameYear = monthly && labels.every(label => label.slice(0, 4) === labels[0].slice(0, 4));
  const monthLabel = (label: string, year: boolean) => monthly
    ? new Date(label + '-01T00:00:00Z').toLocaleDateString('en-US', {
        month: 'short', year: year ? 'numeric' : undefined, timeZone: 'UTC',
      }) : label;
  // Recharts defaults to [0, auto], which flattens small changes in
  // high-baseline series. Only lines can safely use a nonzero baseline.
  const lineValues = chart_type === 'line'
    ? visibleDatasets.filter(d => !hidden.includes(d.name)).flatMap(d => d.values.filter(n => n !== null))
    : [];
  const fitLine = lineValues.some(n => n !== lineValues[0]);
  const axes = (
    <>
      <CartesianGrid
        strokeDasharray="4 6"
        stroke="var(--border-subtle)"
        vertical={false}
      />
      <XAxis
        dataKey="label"
        tickFormatter={label => monthLabel(label, !sameYear)}
        interval="preserveStartEnd"
        minTickGap={10}
        tick={{ fontSize: 12, fill: 'var(--text-secondary)' }}
        tickMargin={9}
        tickLine={false}
        axisLine={{ stroke: 'var(--border-default)' }}
      />
      <YAxis
        domain={fitLine ? ['auto', 'auto'] : undefined}
        tick={{ fontSize: 12, fill: 'var(--text-secondary)' }}
        tickFormatter={(value: number) => prefix + formatCompactNumber(Number(value)) + suffix}
        tickMargin={8}
        tickLine={false}
        axisLine={false}
        width={prefix || suffix || fitLine ? 62 : 48}
      />
      {!companySources && visibleDatasets.length > 1 && <Legend
        iconType="circle"
        iconSize={8}
        wrapperStyle={{ fontSize: 12, paddingTop: 10 }}
      />}
    </>
  );

  const tooltip = (cursor: typeof BAR_CURSOR | typeof LINE_CURSOR) => (
    <Tooltip
      contentStyle={TOOLTIP_STYLE}
      labelStyle={TOOLTIP_LABEL_STYLE}
      cursor={cursor}
      labelFormatter={label => monthLabel(String(label), true)}
      formatter={(value, name) => [
        prefix + Number(value).toLocaleString() + suffix,
        String(name).replace(/\s*\(SUM\)$/i, ''),
      ]}
    />
  );

  return (
    <>
    <div
      className={[
        'visual-graph',
        presentation ? 'visual-graph--presentation' : '',
      ]
        .filter(Boolean)
        .join(' ')}
      role="img"
      aria-label={chartLabel}
    >
      <ResponsiveContainer width="100%" height={chartHeight}>
        {chart_type === 'line' ? (
          <LineChart
            data={data}
            margin={{ top: 8, right: 12, bottom: 4, left: 0 }}
          >
            {axes}
            {tooltip(LINE_CURSOR)}
            {visibleDatasets.map((dataset, index) => (
              <Line
                isAnimationActive={false}
                key={`${dataset.name}-${index}`}
                type={labels.length <= 12 ? "linear" : "monotone"}
                dataKey={dataset.name}
                hide={hidden.includes(dataset.name)}
                stroke={DATASET_COLORS[index % DATASET_COLORS.length]}
                strokeWidth={2.5}
                dot={labels.length <= 12 ? { r: 3, fill: DATASET_COLORS[index % DATASET_COLORS.length] } : false}
                connectNulls={false}
                activeDot={{ r: 4, strokeWidth: 0 }}
              />
            ))}
          </LineChart>
        ) : chart_type === 'bar' ? (
          <BarChart
            data={data}
            margin={{ top: 8, right: 12, bottom: 4, left: 0 }}
          >
            {axes}
            {tooltip(BAR_CURSOR)}
            {visibleDatasets.map((dataset, index) => (
              <Bar
                isAnimationActive={false}
                key={`${dataset.name}-${index}`}
                dataKey={dataset.name}
                hide={hidden.includes(dataset.name)}
                fill={DATASET_COLORS[index % DATASET_COLORS.length]}
                radius={[6, 6, 0, 0]}
                maxBarSize={presentation ? 84 : 56}
              />
            ))}
          </BarChart>
        ) : (
          <AreaChart
            data={data}
            margin={{ top: 8, right: 12, bottom: 4, left: 0 }}
          >
            {axes}
            {tooltip(LINE_CURSOR)}
            {visibleDatasets.map((dataset, index) => (
              <Area
                isAnimationActive={false}
                key={`${dataset.name}-${index}`}
                type="monotone"
                dataKey={dataset.name}
                hide={hidden.includes(dataset.name)}
                stroke={DATASET_COLORS[index % DATASET_COLORS.length]}
                strokeWidth={2.5}
                fill={DATASET_COLORS[index % DATASET_COLORS.length]}
                fillOpacity={0.18}
              />
            ))}
          </AreaChart>
        )}
      </ResponsiveContainer>
      {hiddenSeriesCount > 0 && (
        <p className="visual-graph__note">
          Showing {MAX_SERIES} of {datasets.length} series to keep the chart
          readable. Filter the data to compare the rest.
        </p>
      )}
    </div>
    {companySources && (
      <div className="chart-references" role="group" aria-label="Companies shown on chart">
        {visibleDatasets.map(({ name }, index) => {
          const shown = !hidden.includes(name);
          const source = companySources.get(name);
          return (
            <span key={name}>
              <button
                type="button"
                aria-pressed={shown}
                disabled={shown && shownCount === 1}
                title={shown ? 'Hide ' + name : 'Show ' + name}
                onClick={() => setHidden(prev => shown ? [...prev, name] : prev.filter(item => item !== name))}
              >
                <i aria-hidden="true" style={{ background: DATASET_COLORS[index] }} />
                {name}
              </button>
              {source && <Citation index={source} />}
            </span>
          );
        })}
      </div>
    )}
    </>
  );
}
