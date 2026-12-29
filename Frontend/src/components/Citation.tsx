import { useContext } from 'react';
import { SourceContext } from './source-context';

export function Citation({ index }: { index: number }) {
  const source = useContext(SourceContext);
  if (!source || index < 1 || index > source.count) return <>[{index}]</>;
  return (
    <a
      className="answer-cite"
      href={`#${source.id}source-${index}`}
      onClick={source.open}
      aria-label={`Source ${index}`}
    >
      {index}
    </a>
  );
}
