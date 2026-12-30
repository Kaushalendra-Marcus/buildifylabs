import { useScopeStore } from './scope-store'
/**
 * Evidence stack tests — sources / citations / process (amber, derived).
 * Covers the mockup-driven fixes: grouped history rail, expandable sources
 * with citation targets, `[n]` superscripts in prose, and the derived
 * process trace with no invented timings.
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { MessageStream } from './MessageStream'
import { HistoryRail } from './HistoryRail'
import { useChatStore } from './chat-store'
import type { PipelineOutput } from '../../types/chat'

function makeOutput(overrides: Partial<PipelineOutput> = {}): PipelineOutput {
  return {
    answer: 'Gross margin held steady at 71.3% [1] after the migration.',
    visuals: [],
    insights: [],
    summary: '',
    root_causes: [],
    recommendations: [],
    news_context: [],
    anomalies: [],
    confidence: 0.91,
    clarification: null,
    sql_query: 'SELECT margin FROM financials JOIN costs ON costs.id = financials.id;',
    data_preview: [{ margin: 71.3, month: 'Jun' }],
    query_log_id: 'log-1',
    web_sources: [
      {
        title: 'Infrastructure cost breakdown',
        url: 'https://example.com/costs',
        provider: 'Example',
        retrieved_at: new Date('2026-07-01T10:00:00Z').toISOString(),
      },
    ],
    ...overrides,
  }
}

beforeEach(() => {
  localStorage.clear()
  useChatStore.getState().clearChat()
  useChatStore.setState({ conversations: [], activeConversationId: null })
  useChatStore.getState().setHasData(null)
})

describe('Evidence stack — sources, citations, process', () => {
  it('renders [n] citations as superscript links to the numbered source cards', async () => {
    const user = userEvent.setup()
    useChatStore.getState().addAssistantMessage(makeOutput())
    render(<MessageStream />)

    const cites = screen.getAllByRole('link', { name: /Source \d/ })
    expect(cites).toHaveLength(1)
    const target = cites[0].getAttribute('href')!.slice(1)

    await user.click(cites[0])
    expect(document.getElementById(target)).toHaveTextContent('Infrastructure cost breakdown')
  })

  it('shows the sources line with a your-data badge and derived table names', async () => {
    const user = userEvent.setup()
    useChatStore.getState().addAssistantMessage(makeOutput())
    render(<MessageStream />)

    expect(screen.getByRole('button', { name: /2 sources/ })).toHaveTextContent('1 your data')
    expect(screen.getByRole('button', { name: /2 sources/ })).toHaveTextContent('1 live web')

    await user.click(screen.getByRole('button', { name: /2 sources/ }))
    expect(screen.getByText('financials, costs')).toBeInTheDocument()
    expect(screen.getByText('Infrastructure cost breakdown')).toBeInTheDocument()
    // Titles only: no raw URL text, no provider tag in the cards —
    // the heading itself stays the clickable link.
    expect(screen.queryByText('https://example.com/costs')).not.toBeInTheDocument()
    expect(screen.queryByText('Example')).not.toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: 'Infrastructure cost breakdown' }),
    ).toHaveAttribute('href', 'https://example.com/costs')
  })

  it('expands the process trace with derived steps and no invented timings', async () => {
    const user = userEvent.setup()
    useChatStore.getState().addAssistantMessage(makeOutput())
    render(<MessageStream />)

    await user.click(screen.getByRole('button', { name: /Process · 5 steps/ }))
    expect(screen.getByRole('list', { name: 'Process steps' })).toBeInTheDocument()
    expect(screen.getByText('SQL executed')).toBeInTheDocument()
    expect(screen.getByText('1 rows · 2 cols')).toBeInTheDocument()
    // No fake millisecond timings anywhere in the trace.
    expect(screen.queryByText(/\d+ms/)).not.toBeInTheDocument()
  })

  it('shows one status without invented progress before the server responds', () => {
    useChatStore.getState().addUserMessage('Why did revenue drop last week?')
    useChatStore.getState().setPending('thinking')
    render(<MessageStream />)

    expect(screen.getByRole('status')).toHaveTextContent('Reading your question')
    expect(screen.queryByText('running..')).toBeNull()
  })

  it('exposes provenance ids on source cards matching backend evidence indices', async () => {
    const user = userEvent.setup()
    useChatStore.getState().addAssistantMessage(makeOutput())
    render(<MessageStream />)

    await user.click(screen.getByRole('button', { name: /2 sources/ }))
    // your-data receipt traces to `rows`; the first web source to `web:0`
    // (0-based backend provenance vs 1-based `#source-n` citations).
    expect(document.querySelector('.source-card:last-child')).toHaveAttribute(
      'data-provenance-id',
      'rows',
    )
    expect(document.querySelector('.source-card:first-child')).toHaveAttribute(
      'data-provenance-id',
      'web:0',
    )
  })

  it('shows the scope-downgrade notice when live web was unavailable', () => {
    useChatStore.getState().addAssistantMessage(
      makeOutput({
        research_state: {
          scope_requested: 'live_web',
          scope_effective: 'own_data',
          scope_downgraded: true,
        },
      }),
    )
    render(<MessageStream />)

    expect(screen.getByRole('note')).toHaveTextContent(
      'Live web unavailable, answered from your data.',
    )
  })

  it('hides the scope-downgrade notice when scope was not downgraded', () => {
    useChatStore.getState().addAssistantMessage(makeOutput())
    render(<MessageStream />)

    expect(screen.queryByRole('note')).not.toBeInTheDocument()
  })

  it("labels your_documents sources as your documents, not live web", async () => {
    const user = userEvent.setup()
    useChatStore.getState().addAssistantMessage(
      makeOutput({
        sql_query: null,
        data_preview: null,
        web_sources: [
          {
            title: 'Q3 report.pdf',
            url: '',
            provider: 'your_documents',
            retrieved_at: new Date('2026-09-01T10:00:00Z').toISOString(),
          },
        ],
      }),
    )
    render(<MessageStream />)

    const toggle = screen.getByRole('button', { name: /1 source/ })
    expect(toggle).toHaveTextContent('1 your documents')
    expect(toggle).not.toHaveTextContent('live web')

    await user.click(toggle)
    expect(screen.getByText('Q3 report.pdf')).toBeInTheDocument()
  })
})

describe('HistoryRail — grouped threads', () => {
  it('groups threads under Today/Yesterday with New chat and an active row', async () => {
    const user = userEvent.setup()
    const noon = new Date();
    noon.setHours(12, 0, 0, 0);
    const todayNoon = noon.getTime();
    const yesterdayNoon = todayNoon - 24 * 60 * 60 * 1000;
    useChatStore.setState({
      conversations: [
        { id: 'c-today', title: 'Revenue drop analysis', updatedAt: todayNoon },
        { id: 'c-yesterday', title: 'Gross margin breakdown', updatedAt: yesterdayNoon },
      ],
      activeConversationId: 'c-today',
    })
    render(<HistoryRail open />)

    expect(screen.getByRole('button', { name: 'New chat' })).toBeInTheDocument()
    expect(screen.getByText('Today')).toBeInTheDocument()
    expect(screen.getByText('Yesterday')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Revenue drop analysis' })).toHaveAttribute(
      'aria-current',
      'true',
    )

    await user.click(screen.getByRole('button', { name: 'Gross margin breakdown' }))
    expect(useChatStore.getState().activeConversationId).toBe('c-yesterday')
  })

  it('clicking a past conversation shows that conversation’s messages', async () => {
    const user = userEvent.setup()
    useChatStore.getState().addUserMessage('question in A')
    const conversationA = useChatStore.getState().activeConversationId as string
    useChatStore.getState().newChat()
    useChatStore.getState().addUserMessage('question in B')

    useChatStore.getState().selectConversation(conversationA)
    render(<MessageStream />)

    expect(screen.getByText('question in A')).toBeInTheDocument()
    expect(screen.queryByText('question in B')).not.toBeInTheDocument()

    await user.click(screen.getByText('question in A'))
    expect(useChatStore.getState().activeConversationId).toBe(conversationA)
  })
})

it('opens the cited source for the correct answer and formats lists', async () => {
  const user = userEvent.setup()
  for (const name of ['First', 'Second']) {
    useChatStore.getState().addAssistantMessage(makeOutput({
      answer: '## Findings\n- **Sales** rose [1]\n- Costs held steady',
      web_sources: [{ ...makeOutput().web_sources![0], title: name }],
    }))
  }
  render(<MessageStream />)
  expect(screen.getAllByRole('heading', { name: 'Findings' })).toHaveLength(2)
  expect(screen.getAllByRole('listitem')).toHaveLength(4)
  const links = screen.getAllByRole('link', { name: 'Source 1' })
  expect(links[0].getAttribute('href')).not.toBe(links[1].getAttribute('href'))
  await user.click(links[1])
  expect(screen.getByText('Second')).toBeInTheDocument()
  expect(screen.queryByText('First')).not.toBeInTheDocument()
})

it('opens a PDF citation at the original page number in the source list', async () => {
  const user = userEvent.setup()
  useChatStore.getState().addAssistantMessage(makeOutput({
    sql_query: null,
    data_preview: [],
    web_sources: [{
      title: 'report.pdf',
      provider: 'your_documents',
      url: '',
      page_number: 4,
      retrieved_at: '2026-07-01T10:00:00Z',
    }],
  }))
  render(<MessageStream />)
  await user.click(screen.getByRole('link', { name: /Source 1/ }))
  expect(screen.getByText('Page 4')).toBeInTheDocument()
})

it('keeps raw search tables out of the main comparison and hides unsupported saved rankings', () => {
  useChatStore.getState().addAssistantMessage(makeOutput({
    answer: 'Unsupported ranking',
    sql_query: null, data_preview: [],
    research_state: { canonical_query: 'compare ai revenues of last 3 years of top 3 companies' },
    visuals: [
      { visual_type: 'table', title: 'Figures cited', props: { columns: ['Figure', 'Context'], values: [['$2', 'Market cap']] } },
      { visual_type: 'table', title: 'Recommended', props: { columns: ['Item', 'Source'], values: [['Article', 'Link']] } },
    ],
  }))
  render(<MessageStream />)
  expect(screen.queryByText('Unsupported ranking')).not.toBeInTheDocument()
  expect(screen.queryByText('Show the query')).not.toBeInTheDocument()
  expect(screen.queryByText(/Market cap/)).not.toBeInTheDocument()
  expect(screen.queryByText('Search excerpts')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Present/ })).not.toBeInTheDocument()
})

it('keeps coding and reasoning scorecards linked to the right sources', async () => {
  const user = userEvent.setup()
  useChatStore.getState().addAssistantMessage(makeOutput({
    answer: 'Two evaluations.',
    sql_query: null, data_preview: [],
    visuals: ['Coding','Reasoning'].map(title => ({
      visual_type: 'graph', title, subtitle: title + ' test',
      provenance: { intent: 'leaderboard', units: 'percent', source_ids: ['web:0'] },
      props: { chart_type: 'bar', labels: ['Alpha', 'Beta'], datasets: [{name: 'Score',values: [92, 83]}] },
    })),
  }))
  render(<MessageStream />)
  expect(screen.getByRole('list', {name:'Coding scores'})).toHaveTextContent('Alpha92%')
  expect(screen.getByRole('list', {name:'Reasoning scores'})).toHaveTextContent('Beta83%')
  await user.click(screen.getAllByRole('link', { name: 'Source 1' })[0])
  expect(screen.getByText('Infrastructure cost breakdown')).toBeVisible()
})

it('formats older labeled answers without assigning mixed scores a common rank', () => {
  useChatStore.getState().addAssistantMessage(makeOutput({
    answer: 'Two tests.\n**Coding:** Alpha (85%) → Beta (40% on a different test) [1].\n**Reasoning:** Beta leads [1].',
    visuals: [{ visual_type: 'table', title:'Figures cited', props:{columns:['Figure','Context'],values:[['$0','Cost axis']]}}],
  }))
  render(<MessageStream />)
  expect(screen.getByRole('heading', {name:'Coding'})).toBeVisible()
  expect(screen.getByRole('heading', {name:'Reasoning'})).toBeVisible()
  expect(screen.queryByText('Cost axis')).not.toBeInTheDocument()
  expect(screen.getAllByRole('listitem').length).toBeGreaterThanOrEqual(2)
})

it('recovers individual rows and citations from a saved mixed benchmark response', async () => {
  const user = userEvent.setup()
  const source = makeOutput().web_sources![0]
  useChatStore.getState().addAssistantMessage(makeOutput({
    sql_query: null, data_preview: [],
    web_sources: Array.from({length: 7}, (_, i) => ({ ...source, title: 'Evaluation ' + (i+1) })),
    answer: [
      'Different tests.',
      '**Coding:** The top three models on the latest coding tests are Alpha 1 (the highest overall coding score of 96.3 on Bench A, Dec 2026) → Beta 2 (the most cost-efficient, 61.2 % on Bench B) → Gamma 3 (staff-level judgment with a 46.1 % level 7 pass rate) [6].',
      '**Reasoning:** According to the Research evaluation, the leading models for reasoning are Alpha (first), Beta (second), and Delta (third) [7].',
      'Thus, Alpha leads both categories.',
    ].join('\n'),
  }))
  render(<MessageStream />)
  for (const name of ['Coding', 'Reasoning']) {
    expect(screen.getByRole('list', { name }).children).toHaveLength(3)
  }
  expect(screen.getByText('96.3')).toBeVisible()
  expect(screen.queryByText('96.3%')).not.toBeInTheDocument()
  expect(screen.getByText('61.2%')).toBeVisible()
  expect(screen.getByText('level 7 pass rate')).toBeVisible()
  expect(screen.getByText('Delta').closest('li')).toHaveTextContent('3Delta')
  expect(screen.queryByText(/Alpha leads both/)).not.toBeInTheDocument()
  await user.click(screen.getByRole('link', {name: 'Source 7'}))
  expect(screen.getByText('Evaluation 7')).toBeVisible()
})

it('replaces unrelated price charts with a provider-specific retry in the original thread', () => {
  useScopeStore.getState().setScope('live_web')
  const store = useChatStore.getState()
  store.addUserMessage('top models')
  store.addAssistantMessage(makeOutput({
    visuals: [{visual_type:'graph', title:'Coding', provenance:{intent:'leaderboard'},
      props:{chart_type:'bar',labels:['Claude A','Claude B','GPT-5'], datasets:[{name:'Score',values:[92,88,75]}]}}],
  }))
  store.addUserMessage('now compare the revenue of these in last 4 years os these top 4')
  store.addAssistantMessage(makeOutput({
    answer:'Partial revenue data', visuals:[{visual_type:'table',title:'Products compared',
      props:{columns:['Product','Price'], values:[['However','$100M']]}}],
  }))
  render(<MessageStream />)
  expect(screen.queryByText('However')).not.toBeInTheDocument()
  expect(screen.getByRole('button',{name:'Compare annual company revenue for Anthropic, OpenAI over the last 4 years'})).toBeVisible()
  useScopeStore.setState({scope:'own_data'})
})

it('shows missing years and links annual revenue to the row source', async () => {
  useChatStore.getState().addAssistantMessage(makeOutput({
    answer:'Annual revenue', visuals:[{visual_type:'table',title:'Annual company revenue',
      props:{columns:['Company','2023','2024'],values:[['Alpha [1]','$20M','—']]}}],
  }))
  render(<MessageStream />)
  expect(screen.getByRole('rowheader')).toHaveTextContent('Alpha')
  expect(screen.getByRole('cell',{name:'—'})).toBeVisible()
  await userEvent.click(screen.getByRole('link',{name:'Source 1'}))
  expect(screen.getByText('Infrastructure cost breakdown')).toBeVisible()
})

it('shows only a greeting for saved hi turns and keeps analysis for real questions', () => {
  const store = useChatStore.getState()
  store.addUserMessage('hi')
  store.addAssistantMessage(makeOutput({
    visuals: [{visual_type:'table', title:'Count compared',
      props:{columns:['Item','Count'],values:[['Quizzes Games',8949]]}}],
  }))
  const view = render(<MessageStream />)
  expect(screen.getByText('Hi! How can I help you today?')).toBeVisible()
  expect(screen.queryByText('Count compared')).not.toBeInTheDocument()
  expect(screen.queryByText('Confidence')).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:/Present/})).not.toBeInTheDocument()
  view.unmount()
  store.addUserMessage('Hi, compare sales')
  store.addAssistantMessage(makeOutput({answer:'Sales rose.'}))
  render(<MessageStream />)
  expect(screen.getByText('Sales rose.')).toBeVisible()
})

it('does not announce a search while a greeting is in flight', () => {
  const store = useChatStore.getState()
  store.addUserMessage('Hey there 👋')
  store.setPending('searching')
  render(<MessageStream />)
  expect(screen.queryByText(/Searching the live web|Running SQL|Generating visual cards/i)).toBeNull()
})

it('offers a fresh lookup instead of displaying a saved snippet chart as a valuation', () => {
  const query = 'Provide latest market capitalization for the top 10 US companies by revenue'
  useScopeStore.getState().setScope('live_web')
  const store = useChatStore.getState()
  store.addUserMessage(query)
  store.addAssistantMessage(makeOutput({
    answer: 'Unmatched company amounts',
    visuals: [{visual_type:'graph', title:'Cited counts compared',
      props:{chart_type:'bar',labels:['KOSE A005930','NYSE JPM'],datasets:[{name:'Count',values:[943,863]}]}}],
  }))
  render(<MessageStream />)
  expect(screen.queryByText('Unmatched company amounts')).toBeNull()
  expect(screen.getByRole('button', {name:query})).toBeVisible()
  useScopeStore.setState({scope:'own_data'})
})
