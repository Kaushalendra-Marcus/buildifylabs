/**
 * BusinessSummaryTable (F4) — `table` visual (src/lib/schemas/visuals.ts).
 * Spans two columns in the grid (specs/14 §4.2).
 *
 * - ["Figure", "Context"] → real table with clear headers: accent figure
 *   cell, tidied context (snippet windows can leak markdown "||"/"####",
 *   marked with "…" where cut). Rows separated by hairlines.
 * - ["Date", "Event"]     → vertical timeline rail (dot + date chip +
 *   wrapped event), the design that worked before.
 * - anything else         → generic table with numeric right-alignment.
 */
import { seriesDisplay } from './visual-meta';
import { Citation } from '../Citation';
import { CalendarDays } from 'lucide-react';
import type { TableProps } from '../../lib/schemas/visuals';

/** "18.9% [2]" → { value: "18.9%", ref: "2" }; falls back to raw text. */
function splitFigureCited(cell: string): { value: string; ref: string | null } {
  const match = /^(.*?)\s*\[(\d+)\]\s*$/.exec(cell.trim());
  if (match) return { value: match[1].trim() || cell.trim(), ref: match[2] };
  return { value: cell.trim(), ref: null };
}

/** "Event text [3]" → { text, ref }; falls back to raw text. */
function splitEventCited(cell: string): { text: string; ref: string | null } {
  const match = /^(.*?)\s*\[(\d+)\]\s*$/.exec(cell.trim());
  if (match) return { text: match[1].trim() || cell.trim(), ref: match[2] };
  return { text: cell.trim(), ref: null };
}

/** Compact ISO dates; anything else passes through. */
function shortDate(raw: string): string {
  const text = raw.trim();
  const iso = /^(\d{4})-(\d{2})-(\d{2})/.exec(text);
  if (iso) {
    const months = [
      'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
      'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
    ];
    const month = months[Number(iso[2]) - 1] ?? iso[2];
    return `${month} ${Number(iso[3])}, ${iso[1]}`;
  }
  return text;
}

/** Real 1–2 letter words: never mistaken for a mid-word cut stub. */
const SHORT_REAL_WORDS = new Set([
  'a', 'i', 'an', 'as', 'at', 'be', 'by', 'do', 'go', 'he', 'if', 'in', 'is',
  'it', 'me', 'my', 'no', 'of', 'on', 'or', 'so', 'to', 'up', 'us', 'we',
]);

/** Strip markdown/table junk that leaks from raw web snippets.
 *
 *  Search providers join excerpt fragments with "..." or "…" ("Title ...: body").
 *  A run of dots in the middle of text is a join artifact, never content, so it
 *  becomes a clean break (or vanishes before punctuation). A cut at either end
 *  is marked with ONE attached "…", so a sliced window reads as a quote
 *  fragment instead of a typo. */
function cleanProse(raw: string): string {
  let text = String(raw ?? '').replace(/\s+/g, ' ');
  text = text.replace(/\[[^\]]*\]/g, ' '); // [...] / stray [n] fragments
  text = text.replace(/#+\s*/g, ''); // markdown headings
  text = text.replace(/\|+/g, ' · '); // table pipes → separator
  text = text.replace(/(·\s*){2,}/g, '· ');
  text = text.replace(/[-–—]{2,}/g, ' – ');
  text = text.replace(/\*{1,2}([^*]+?)\*{1,2}/g, '$1');

  // (?!\.) makes a dot run match as a WHOLE: without it the engine can settle
  // for two of three dots to satisfy a following lookahead and leave a stray
  // period behind ("generator ... will" → "generator. will").
  const cutAtStart = /^\s*(?:\.{2,}(?!\.)|…)/.test(text);
  const cutAtEnd = /(?:\.{2,}(?!\.)|…)\s*$/.test(text);
  text = text
    .replace(/^\s*(?:\.{2,}(?!\.)|…)\s*/, '')
    .replace(/\s*(?:\.{2,}(?!\.)|…)\s*$/, '');
  text = text.replace(/\s*(?:\.{2,}(?!\.)|…)\s*(?=[:;,.!?])/g, ''); // "...:" → ":"
  text = text.replace(/\s*(?:\.{2,}(?!\.)|…)\s*/g, ' – '); // inner join → break
  text = text.replace(/^[\s:;,.\-–—]+/, '');
  text = text.replace(/\s{2,}/g, ' ').trim();

  // Leading 1–2 char stub from a mid-word cut ("b outlook", "le Energy") —
  // but never delete a real word ("it became…", "an outlook…").
  const stub = /^([A-Za-z]{1,2})\s+(?=[A-Za-z])/.exec(text);
  if (
    stub &&
    /^[a-z]/.test(text) &&
    !SHORT_REAL_WORDS.has(stub[1].toLowerCase())
  ) {
    text = text.slice(stub[0].length);
  }
  if (cutAtStart || /^[a-z]/.test(text)) text = `…${text}`;
  if (text && (cutAtEnd || !/[.!?…:;]$/.test(text))) {
    text = `${text.replace(/…$/, '')}…`;
  }
  return text;
}

function TimelineList({ values }: { values: (string | number)[][] }) {
  return (
    <ol className="visual-timeline" aria-label="Timeline events">
      {values.map((row, rowIndex) => {
        const [dateCell = '', eventCell = ''] = row;
        const { text, ref } = splitEventCited(String(eventCell));
        return (
          <li key={rowIndex} className="visual-timeline__item">
            <span className="visual-timeline__dot" aria-hidden="true" />
            <div className="visual-timeline__body">
              <span className="visual-timeline__date">
                <CalendarDays size={12} aria-hidden="true" />
                {shortDate(String(dateCell))}
              </span>
              <p className="visual-timeline__event">
                {cleanProse(text)}
                {ref !== null && (
                  <Citation index={Number(ref)} />
                )}
              </p>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function BusinessSummaryTable({ props, publicSeries = false }: { props: TableProps; publicSeries?: boolean }) {
  const { columns, values } = props;

  if (values.length === 0) {
    return <p className="visual-table__empty">No rows to show.</p>;
  }

  const normalized = columns.map((column) => column.toLowerCase().trim());
  const valuation = normalized.join('|') === 'rank|company|revenue|market cap';
  const annual = normalized[0] === 'company' && normalized.length > 1 &&
    normalized.slice(1).every(column => /^20\d{2}$/.test(column));
  const isFigures =
    normalized.length === 2 &&
    normalized[0] === 'figure' &&
    normalized[1] === 'context';
  const isTimeline =
    normalized.length === 2 &&
    normalized[0] === 'date' &&
    normalized[1] === 'event';

  if (isTimeline) {
    return (
      <div className="visual-table-wrap visual-table-wrap--flush">
        <TimelineList values={values} />
      </div>
    );
  }

  // Generic table: detect numeric columns once for right-alignment.
  const numericColumn = columns.map((_, columnIndex) =>
    valuation ? columnIndex >= 2 : annual ? columnIndex > 0 : values.every((row) => {
      const cell = row[columnIndex];
      return (
        typeof cell === 'number' ||
        (typeof cell === 'string' &&
          cell.trim() !== '' &&
          !Number.isNaN(Number(cell.replace(/[,₹$%]/g, ''))))
      );
    }),
  );

  return (
    <div className={valuation ? "visual-table-wrap valuation-results" : "visual-table-wrap"}>
      <table className={annual ? "visual-table annual-values" : "visual-table"}>
        <thead>
          <tr>
            {columns.map((column, index) => (
              <th key={index} scope="col" className={numericColumn[index] ? 'visual-table__num' : undefined}>
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {values.map((row, rowIndex) => (
            <tr key={rowIndex}>
              {row.map((cell, cellIndex) => {
                if (annual && cellIndex === 0) {
                  const { value, ref } = splitFigureCited(String(cell));
                  return (
                    <th key={cellIndex} scope="row">
                      {value} {ref && <Citation index={Number(ref)} />}
                    </th>
                  );
                }
                if (isFigures && cellIndex === 0) {
                  const { value, ref } = splitFigureCited(String(cell));
                  return (
                    <td
                      key={cellIndex}
                      className="visual-table__key visual-table__figure"
                      title={String(cell)}
                    >
                      {value}
                      {ref !== null && (
                        <span className="visual-table__ref"> [{ref}]</span>
                      )}
                    </td>
                  );
                }
                if (isFigures && cellIndex === 1) {
                  return (
                    <td key={cellIndex} className="visual-table__prose">
                      {cleanProse(String(cell))}
                    </td>
                  );
                }
                if (isTimeline && cellIndex === 0) {
                  return (
                    <td
                      key={cellIndex}
                      className="visual-table__key visual-table__datecell"
                    >
                      {shortDate(String(cell))}
                    </td>
                  );
                }
                if (isTimeline && cellIndex === 1) {
                  const { text, ref } = splitEventCited(String(cell));
                  return (
                    <td key={cellIndex} className="visual-table__prose">
                      {cleanProse(text)}
                      {ref !== null && (
                        <Citation index={Number(ref)} />
                      )}
                    </td>
                  );
                }
                return (
                  <td
                    key={cellIndex}
                    title={publicSeries && typeof cell === 'number' ? String(cell) : undefined}
                    data-missing={cell === '—' || undefined}
                    className={
                      numericColumn[cellIndex]
                        ? 'visual-table__num'
                        : undefined
                    }
                  >
                    {publicSeries && typeof cell === 'number' ? seriesDisplay(cell) : cell}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="visual-table__count">
        {values.length} row{values.length === 1 ? '' : 's'}
      </p>
    </div>
  );
}
