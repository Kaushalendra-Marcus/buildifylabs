import { Citation } from '../../../components/Citation';
import { renderInlineMarkdown } from './inline-markdown';

function inline(text: string) {
  return text.split(/\[(\d+)\]/g).map((part, i) =>
    i % 2 ? <Citation key={i} index={Number(part)} /> : renderInlineMarkdown(part, String(i)),
  );
}

/** Render common model formatting as semantic blocks without injecting HTML. */
export function AnswerProse({ answer }: { answer: string }) {
  const lines = answer.trim().split(/\r?\n/);
  if (lines.length === 1 && lines[0] && !/^(?:#{1,6}|[-*•]|\d+[.)])\s+/.test(lines[0])) {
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
      while (i < lines.length && marker.test(lines[i].trim())) items.push(lines[i++].trim());
      const children = items.map((item, n) => <li key={n}>{inline(item.replace(marker, ''))}</li>);
      blocks.push(number
        ? <ol key={key} start={Number(number[1])}>{children}</ol>
        : <ul key={key}>{children}</ul>);
    } else {
      blocks.push(<p key={key}>{inline(line)}</p>);
    }
  }
  if (!blocks.length) return null;
  return <div className="message__answer-prose">{blocks}</div>;
}
