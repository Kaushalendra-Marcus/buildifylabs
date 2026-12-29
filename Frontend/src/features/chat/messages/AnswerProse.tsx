import { savedBenchmarks } from './SavedBenchmarks';
import { Citation } from '../../../components/Citation';
import { renderInlineMarkdown } from './inline-markdown';

function inline(text: string) {
  return text
    .split(/\[(\d+)\]/g)
    .map((part, i) =>
      i % 2 ? (
        <Citation key={i} index={Number(part)} />
      ) : (
        renderInlineMarkdown(part, String(i))
      ),
    );
}

/** Preserve the original labels and references of sectioned answers. An
 * arrow-separated list isn't a shared score scale or evidence of a rank. */
function sectionedAnswer(answer: string) {
  const parts = answer.split(/(?:^|\s+)\*\*([^*\n:]{2,40}):?\*\*:?\s+/);
  if (parts.length < 5) return null;
  const sections = [];
  for (let i = 1; i < parts.length; i += 2) {
    const body = parts[i + 1].trim();
    if (
      !body ||
      (!answer.includes('**' + parts[i] + ':**') &&
        !answer.includes('**' + parts[i] + '**:'))
    )
      return null;
    sections.push({ title: parts[i], body });
  }
  const closing = sections
    .at(-1)!
    .body.split(/\n+(?=(?:Thus|Overall|In summary|In short|However)\b)/i);
  sections.at(-1)!.body = closing[0];
  const boards = savedBenchmarks(sections);
  if (boards) return boards;
  return (
    <div className="answer-sections">
      {parts[0].trim() && (
        <p className="message__answer-prose">{inline(parts[0].trim())}</p>
      )}
      <div className="answer-sections__grid">
        {sections.map(({ title, body }, i) => {
          const items = body.split(/\s+→\s+|\n+\s*[-•]\s+/).filter(Boolean);
          return (
            <section key={i}>
              <h3>{title}</h3>
              {items.length > 1 ? (
                <ul>
                  {items.map((item, j) => (
                    <li key={j}>{inline(item)}</li>
                  ))}
                </ul>
              ) : (
                <p>{inline(body)}</p>
              )}
            </section>
          );
        })}
      </div>
      {closing.length > 1 && (
        <p className="answer-sections__closing">
          {inline(closing.slice(1).join(' '))}
        </p>
      )}
    </div>
  );
}

/** Render common model formatting as semantic blocks without injecting HTML. */
export function AnswerProse({ answer }: { answer: string }) {
  const sections = sectionedAnswer(answer);
  if (sections) return sections;
  const lines = answer.trim().split(/\r?\n/);
  if (
    lines.length === 1 &&
    lines[0] &&
    !/^(?:#{1,6}|[-*•]|\d+[.)])\s+/.test(lines[0])
  ) {
    return <p className="message__answer-prose">{inline(lines[0])}</p>;
  }
  const blocks = [];
  for (let i = 0; i < lines.length;) {
    const line = lines[i++].trim();
    if (!line) continue;
    const key = i;
    const heading = /^#{1,6}\s+(.+)/.exec(line);
    const bullet = /^[-*•]\s+/;
    const numbered = /^(\d+)[.)]\s+/;
    const number = numbered.exec(line);
    if (heading) {
      blocks.push(<h3 key={key}>{inline(heading[1])}</h3>);
    } else if (number || bullet.test(line)) {
      const marker = number ? numbered : bullet;
      const items = [line];
      while (i < lines.length && marker.test(lines[i].trim()))
        items.push(lines[i++].trim());
      const children = items.map((item, n) => (
        <li key={n}>{inline(item.replace(marker, ''))}</li>
      ));
      blocks.push(
        number ? (
          <ol key={key} start={Number(number[1])}>
            {children}
          </ol>
        ) : (
          <ul key={key}>{children}</ul>
        ),
      );
    } else {
      blocks.push(<p key={key}>{inline(line)}</p>);
    }
  }
  if (!blocks.length) return null;
  return <div className="message__answer-prose">{blocks}</div>;
}
