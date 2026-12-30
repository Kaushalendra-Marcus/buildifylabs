import type { TableProps } from '../../lib/schemas/visuals';
import type { PipelineOutput } from '../../types/chat';

export function isGreeting(query: unknown) {
  return typeof query === 'string' &&
    /^(?:(?:hi+|hey+|hello+|hiya|greetings)(?:\s+there)?|good\s+(?:morning|afternoon|evening)|👋)[\s!?.…,👋\p{Emoji_Modifier}]*$/iu.test(query.trim());
}

export function isTimelineRequest(query: string) {
  return /\b(timeline|chronology|news|headlines|events|milestones|developments|updates|what happened|what.s going on)\b/i.test(query);
}

export function resultVisuals(output: Pick<PipelineOutput, 'visuals' | 'web_sources' | 'news_context'>, query: string, web = Boolean(output.web_sources?.length || output.news_context?.length)) {
  return output.visuals.filter(v => {
    if (v.visual_type !== 'table') return true;
    const columns = (v.props as TableProps).columns?.join('|');
    if (query && web &&
        !isTimelineRequest(query) && (v.title === 'Timeline' || columns === 'Date|Event')) return false;
    return !(v.title === 'Figures cited' && columns === 'Figure|Context') &&
      !(v.title === 'Recommended' && columns === 'Item|Source');
  });
}

// Older saved answers may only contain publication dates or snippet counts.
export function invalidSavedResult(output: PipelineOutput, query: string) {
  if (output.research_state?.intent === 'us_revenue_valuation') return false;
  const ranking = /\b(top|ranked|largest)\b/i.test(query);
  const valuation = /\b(market cap(?:italization)?s?|valuations?)\b/i.test(query);
  if (ranking && valuation && output.visuals.some(v =>
    /^(Cited (counts|amounts)|Revenue|Products) compared$/i.test(v.title))) return true;
  if (ranking && valuation && /\bby revenue\b/i.test(query) && output.visuals.every(v => ['Figures cited', 'Recommended', 'Timeline'].includes(v.title)) &&
      (output.answer.match(/\$\s*\d/g)?.length ?? 0) >= 2) return true;
  return !isTimelineRequest(query) && output.visuals.length > 0 &&
    output.visuals.every(v => v.title === 'Timeline') && /\b(these|those|their|them|same)\b/i.test(query);
}
