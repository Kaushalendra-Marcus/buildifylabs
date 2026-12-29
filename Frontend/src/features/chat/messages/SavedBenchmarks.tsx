import { BrainCircuit, Code2 } from 'lucide-react';
import { Citation } from '../../../components/Citation';

type Section = { title: string; body: string };
const ordinals = [
  'first',
  'second',
  'third',
  'fourth',
  'fifth',
  'sixth',
  'seventh',
  'eighth',
  'ninth',
  'tenth',
];

// Older answers only stored prose. Keep each score bound to its own test.
// If a row or its source is ambiguous, fall back to the original sections.
function readSection({ title, body }: Section) {
  const normalized = body.replace(/\s+/g, ' ').trim();
  const cited = normalized.match(/^(.*?)\s*\[(\d+)\]\.?$/);
  if (!cited || !/^(Coding|Reasoning)$/i.test(title)) return null;
  const source = Number(cited[2]);
  const intro = cited[1].match(/^(.+?\b(?:models?|tests?)\b.*?)\bare\s+(.+)$/i);
  const text = intro?.[2] ?? cited[1];
  const evaluation = intro?.[1].match(
    /according to (?:the )?(.+?) evaluation/i,
  )?.[1];
  const entries = text.split(/\)\s*(?:→|,\s*(?:and )?|and )\s*/);
  if (entries.length < 2 || entries.length > 10 || !text.endsWith(')'))
    return null;
  const rows = [];
  for (const [i, entry] of entries.entries()) {
    const pair = entry
      .replace(/\)$/, '')
      .match(/^([^()[\]]{1,60})\s+\(([^()[\]]+)$/);
    if (!pair) return null;
    const [, model, detail] = pair;
    if (detail.toLowerCase() === ordinals[i]) {
      rows.push({ model, label: '', value: String(i + 1), ordered: true });
      continue;
    }
    const metric = detail.match(
      /(?:^|score of |,\s*|with (?:a )?)(\d+(?:\.\d+)?)\s*(%?)\s+(?:on )?(.+)$/i,
    );
    if (!metric) return null;
    rows.push({
      model,
      label: metric[3],
      value: metric[1] + metric[2],
      ordered: false,
    });
  }
  const ordered = rows[0].ordered;
  if (rows.some((row) => row.ordered !== ordered)) return null;
  return { title, source, ordered, evaluation, rows };
}

export function savedBenchmarks(sections: Section[]) {
  if (sections.length !== 2) return null;
  const [a, b] = sections.map(readSection);
  if (!a || !b || a.title === b.title || a.ordered === b.ordered) return null;
  return (
    <div className="saved-benchmarks">
      <p className="message__answer-prose">
        Only {a.ordered ? a.title.toLowerCase() : b.title.toLowerCase()} has a
        shared ranking. The other scores come from different tests.
      </p>
      <div className="saved-boards">
        {[a, b].map(({ title, source, ordered, evaluation, rows }) => {
          const Icon = title.toLowerCase() === 'coding' ? Code2 : BrainCircuit;
          return (
            <section key={title}>
              <header>
                <span className="board-icon">
                  <Icon size={19} aria-hidden="true" />
                </span>
                <h3>
                  {title} <Citation index={source} />
                </h3>
                <span>
                  {ordered
                    ? evaluation || 'Reported ranking'
                    : 'Separate tests'}
                </span>
              </header>
              <ul aria-label={title}>
                {rows.map(({ model, label, value }, i) => (
                  <li key={i}>
                    {ordered && <span className="saved-place">{value}</span>}
                    <div>
                      <strong>{model}</strong>
                      {label && <small>{label}</small>}
                    </div>
                    {!ordered && <span className="saved-value">{value}</span>}
                  </li>
                ))}
              </ul>
            </section>
          );
        })}
      </div>
    </div>
  );
}
