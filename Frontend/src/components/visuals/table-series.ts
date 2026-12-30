import type { TableProps } from '../../lib/schemas/visuals';

const scales: Record<string, number> = { K: 1e3, M: 1e6, B: 1e9, T: 1e12 };
const clean = (value: unknown) => String(value ?? '').replace(/\s*\[\d+\]$/, '').trim();

// Read whole cells only. A number embedded in prose is not a measurement.
function measurement(cell: unknown) {
  const text = clean(cell);
  if (/^(?:—|–|-|n\/a)?$/i.test(text)) return null;
  const match = /^([$₹]?)(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)([KMBT%]?)$/.exec(text);
  if (!match || (match[1] && match[3] === '%')) return undefined;
  const value = Number(match[2].replaceAll(',', '')) * (scales[match[3]] ?? 1);
  if (!Number.isFinite(value)) return undefined;
  return { value, unit: match[1] || (match[3] === '%' ? '%' : '') };
}

export function tableSeries({ columns, values }: TableProps) {
  const key = /^(rank|#)$/i.test(columns[0]) ? 1 : 0;
  if (values.length < 2 || values.length > 30 || !columns[key] ||
      /^(figure|context|source|id|url)$/i.test(columns[key]) ||
      values.some(row => row.length !== columns.length)) return [];
  const rows = values.map(row => ({ label: clean(row[key]), row }));
  if (rows.some(({ label }) => !label || label === '—' || label.length > 90) ||
      new Set(rows.map(r => r.label.toLowerCase())).size !== rows.length) return [];
  const temporal = rows.every(({ label }) => /^\d{4}(?:-\d\d(?:-\d\d)?)?$/.test(label) &&
    label.length === rows[0].label.length && Number.isFinite(Date.parse(label)) &&
    new Date(label).toISOString().startsWith(label));
  if (temporal) rows.sort((a, b) => a.label.localeCompare(b.label));
  else if (rows.every(r => !isNaN(Number(r.label)))) return [];

  return columns.flatMap((name, i) => {
    if (i <= key || !name || /\b(rank|id|year|zip|code|source|context|date|url)\b/i.test(name) ||
        /^(\d{4}|#)$/.test(name)) return [];
    const cells = rows.map(({ row }) => measurement(row[i]));
    const valid = cells.filter(c => c != null);
    if (cells.includes(undefined) || valid.length < 2 || new Set(valid.map(c => c.unit)).size !== 1) return [];
    const unit = valid[0].unit;
    const numbers = valid.map(c => c.value);
    const pie = !temporal && unit === '%' && /\b(share|split|composition|distribution|mix|proportion)\b/i.test(name)
      && valid.length === rows.length && numbers.every(n => n >= 0)
      && Math.abs(numbers.reduce((sum, n) => sum + n, 0) - 100) < 0.01;
    return [{ name, temporal, pie, unit, labels: rows.map(r => r.label),
      text: rows.map(r => clean(r.row[i])), values: cells.map(c => c?.value ?? null) }];
  });
}
