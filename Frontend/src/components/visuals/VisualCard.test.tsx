import userEvent from '@testing-library/user-event'
/**
 * VisualCard (F4) — specs/14 §4.2 step 2 + §8 acceptance: each of the 7
 * visual types renders its component inline via the plain type→component
 * lookup, and an unrecognized `visual_type` degrades to the fallback instead
 * of crashing the message.
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { VisualCard } from './VisualCard'
import type { VisualOutput } from '../../types/chat'

describe('VisualCard — type→component lookup (F4)', () => {
  it('renders a MetricCard for metric', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'metric',
          title: 'Revenue',
          props: { label: 'Revenue', value: 4.2, change_pct: 12, direction: 'up' },
        }}
      />,
    )

    expect(screen.getByText('Revenue')).toHaveClass('visual-metric__label')
    expect(screen.getByText('4.2')).toHaveClass('visual-metric__value')
    expect(screen.getByText('+12%')).toHaveClass(
      'visual-metric__change--up',
    )
  })

  it('compacts huge metric values but keeps the exact figure available', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'metric',
          title: 'Total revenue',
          props: { label: 'Total revenue', value: 47000000000, change_pct: null, direction: 'flat' },
        }}
      />,
    )

    const value = screen.getByText('47B')
    expect(value).toHaveClass('visual-metric__value')
    expect(value).toHaveAttribute('title', '47,000,000,000')
  })

  it('renders a pie graph as a donut with a total and percent legend', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'graph',
          title: 'Split',
          props: {
            chart_type: 'pie',
            labels: ['Enterprise API', 'Other'],
            datasets: [{ name: 'Revenue', values: [40, 60] }],
          },
        }}
      />,
    )

    expect(screen.getByText('100')).toHaveClass('visual-donut__total')
    expect(screen.getByText('Enterprise API')).toHaveClass('visual-donut__legend-name')
    expect(screen.getByText('40.0%')).toBeInTheDocument()
    expect(screen.getByText('60.0%')).toBeInTheDocument()
  })

  it('keeps the pie ramp linked to live theme tokens with fallback colors', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'graph',
          title: 'Split',
          props: {
            chart_type: 'pie',
            labels: ['Enterprise API', 'Other'],
            datasets: [{ name: 'Revenue', values: [40, 60] }],
          },
        }}
      />,
    )
    const swatches = document.querySelectorAll<HTMLElement>('.visual-donut__legend li i')
    expect(swatches[0].style.background).toBe('var(--chart-pie-1, #ffbf48)')
    expect(swatches[1].style.background).toBe('var(--chart-pie-2, #c96a24)')
  })

  it('folds pie categories beyond five into one Other slice', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'graph',
          title: 'Long tail',
          props: {
            chart_type: 'pie',
            labels: ['A', 'B', 'C', 'D', 'E', 'F', 'G'],
            datasets: [{ name: 'Share', values: [1, 2, 3, 4, 5, 6, 7] }],
          },
        }}
      />,
    )

    expect(document.querySelectorAll('.visual-donut__legend li')).toHaveLength(5)
    expect(screen.getByText('Other (3 categories)')).toBeInTheDocument()
    expect(
      document.querySelectorAll('.visual-donut__legend li i'),
    ).toHaveLength(5)
  })

  it('renders a GraphCard for graph across line, bar, pie and area', () => {
    const chartTypes = ['line', 'bar', 'pie', 'area'] as const
    for (const chart_type of chartTypes) {
      const { unmount } = render(
        <VisualCard
          visual={{
            visual_type: 'graph',
            title: 'Trend',
            props: {
              chart_type,
              labels: ['Jan', 'Feb'],
              datasets: [{ name: 'Revenue', values: [4.2, 5.1] }],
            },
          }}
        />,
      )
      expect(
        screen.getByRole('img', { name: `Trend — ${chart_type} chart` }),
      ).toBeInTheDocument()
      unmount()
    }
  })

  it('renders a BusinessSummaryTable for table', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'table',
          title: 'Rows',
          props: {
            columns: ['month', 'revenue'],
            values: [
              ['Jan', 1200],
              ['Feb', 980],
            ],
          },
        }}
      />,
    )

    expect(screen.getByRole('table')).toHaveClass('visual-table')
    expect(
      screen.getByRole('columnheader', { name: 'revenue' }),
    ).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'Jan' })).toBeInTheDocument()
  })

  it('renders Figures cited as a real table with Figure/Context headers', () => {
    const { container } = render(
      <VisualCard
        visual={{
          visual_type: 'table',
          title: 'Figures cited',
          props: {
            columns: ['Figure', 'Context'],
            values: [
              ['18.9% [2]', 'Job outlook is exceptionally bright.'],
              ['$222,203 [3]', 'Top cities for tech jobs in 2026.'],
            ],
          },
        }}
      />,
    )

    expect(screen.getByRole('table')).toHaveClass('visual-table')
    expect(
      screen.getByRole('columnheader', { name: 'Figure' }),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('columnheader', { name: 'Context' }),
    ).toBeInTheDocument()
    expect(screen.getByText('18.9%')).toBeInTheDocument()
    // Rows separated by hairlines, not cards: no list markup.
    expect(container.querySelector('.visual-figures')).not.toBeInTheDocument()
  })

  it('renders Timeline as a vertical rail, not a table', () => {
    const { container } = render(
      <VisualCard
        visual={{
          visual_type: 'table',
          title: 'Timeline',
          props: {
            columns: ['Date', 'Event'],
            values: [
              ['2026-09-09', 'LEAP 2026 reflections [1]'],
              ['2026-09-08', 'Top cities for tech jobs [2]'],
            ],
          },
        }}
      />,
    )

    const rail = container.querySelector('ol.visual-timeline')
    expect(rail).toBeInTheDocument()
    expect(rail?.querySelectorAll('.visual-timeline__item')).toHaveLength(2)
    expect(rail?.querySelectorAll('.visual-timeline__dot')).toHaveLength(2)
    expect(screen.getByText('Sep 9, 2026')).toHaveClass(
      'visual-timeline__date',
    )
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('renders a ComparisonCard for comparison', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'comparison',
          title: 'vs baseline',
          props: {
            value: 1200,
            baseline: 1000,
            groups: [
              { label: 'North', value: 600 },
              { label: 'South', value: 400 },
            ],
          },
        }}
      />,
    )

    expect(screen.getByText('1.2K')).toHaveClass('visual-comparison__value')
    expect(screen.getByText('Baseline: 1K')).toBeInTheDocument()
    expect(screen.getByText('20.0%')).toHaveClass(
      'visual-comparison__delta--up',
    )
    expect(screen.getByText('North')).toHaveClass(
      'visual-comparison__group-label',
    )
  })

  it('renders an InsightCard for insight', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'insight',
          title: 'Why',
          props: {
            text: 'Seasonality correlates with the drop.',
            context: 'Compared to the prior six months.',
          },
        }}
      />,
    )

    expect(screen.getByText('Seasonality correlates with the drop.')).toHaveClass(
      'visual-insight__text',
    )
    expect(screen.getByText('Compared to the prior six months.')).toHaveClass(
      'visual-insight__context',
    )
  })

  it('renders an AlertList for alert', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'alert',
          title: 'Alerts',
          props: {
            level: 'critical',
            summary: 'Stock below safety level',
            reason: 'Current level is 12 vs a minimum of 40.',
          },
        }}
      />,
    )

    const summary = screen.getByText('Stock below safety level')
    expect(summary).toHaveClass('visual-alert__summary')
    expect(summary.closest('.visual-alert')).toHaveClass(
      'visual-alert--critical',
    )
  })

  it('renders a StatusBadge for status', () => {
    render(
      <VisualCard
        visual={{
          visual_type: 'status',
          title: 'Status',
          props: {
            state: 'on_track',
            detail: 'Revenue is tracking 4% ahead of plan.',
          },
        }}
      />,
    )

    expect(screen.getByText('On track')).toHaveClass('visual-status__badge')
    expect(screen.getByText('Revenue is tracking 4% ahead of plan.')).toHaveClass(
      'visual-status__detail',
    )
  })

  it('degrades gracefully to the fallback for an unknown type', () => {
    render(
      <VisualCard
        visual={
          { visual_type: 'mystery', title: 'X', props: {} } as unknown as VisualOutput
        }
      />,
    )

    expect(
      screen.getByText("This visual type isn't supported yet."),
    ).toBeInTheDocument()
    expect(screen.getByText('mystery')).toBeInTheDocument()
  })
})

it('switches the cited annual table to line and bar without offering a pie', async () => {
  const user = userEvent.setup()
  render(<VisualCard visual={{
    title: 'Annual revenue', visual_type: 'table', provenance: {intent:'annual_revenue'},
    props: {columns:['Company','2022','2023','2024'], values:[
      ['Alpha [1]', '$1.2B', '$985M', '—'], ['Beta', '—', '—', '—']
    ]},
  }}/>)

  expect(screen.queryByRole('button',{name:'Pie'})).toBeNull()
  await user.click(screen.getByRole('button',{name:'Line'}))
  expect(screen.getByRole('img', {name:/line chart/})).toBeVisible()
  expect(screen.getByText(/No annual figures for Beta/)).toBeVisible()
  await user.click(screen.getByRole('button',{name:'Bar'}))
  expect(screen.getByRole('img', {name:/bar chart/})).toBeVisible()
  await user.click(screen.getByRole('button',{name:'Table'}))
  expect(screen.getByRole('table')).toHaveTextContent('$985M')
})

it('does not infer trends from isolated observations or unparseable amounts', () => {
  const view = (last: string) => <VisualCard visual={{
    title: 'Annual revenue', visual_type: 'table', provenance: {intent:'annual_revenue'},
    props: {columns:['Company','2022','2023','2024'], values:[['A','$1M','—',last]]},
  }}/>
  const {rerender} = render(view('$3B'))
  expect(screen.queryByRole('button',{name:'Line'})).toBeNull()
  expect(screen.getByRole('button',{name:'Bar'})).toBeVisible()
  rerender(view('unknown'))
  expect(screen.queryByRole('button',{name:'Bar'})).toBeNull()
})

it('offers pie for category totals and never for averages or negative values', async () => {
  const user = userEvent.setup()
  const view = (name: string, second: number) => <VisualCard visual={{
    title: 'Sales by region', visual_type:'graph',
    props:{chart_type:'bar', labels:['West','East'], datasets:[{name,values:[30,second]}]},
  }}/>
  const {rerender} = render(view('Sales (SUM)',70))
  await user.click(screen.getByRole('button',{name:'Pie'}))
  expect(screen.getByText('70.0%')).toBeVisible()
  rerender(view('Sales (AVG)',70))
  expect(screen.queryByRole('button',{name:'Pie'})).toBeNull()
  rerender(view('Sales (SUM)',-5))
  expect(screen.queryByRole('button',{name:'Pie'})).toBeNull()
})

it('can hide an outlier and keeps one company visible', async () => {
  const user = userEvent.setup()
  render(<VisualCard visual={{
    title: 'Annual revenue', visual_type:'table', provenance:{intent:'annual_revenue'},
    props:{columns:['Company','2023','2024'],values:[['A','$1M','$2M'],['B','$300B','$400B']]},
  }}/>)
  await user.click(screen.getByRole('button',{name:'Bar'}))
  await user.click(screen.getByRole('button',{name:'B'}))
  expect(screen.getByRole('button',{name:'B'})).toHaveAttribute('aria-pressed','false')
  expect(screen.getByRole('button',{name:'A'})).toBeDisabled()
  await user.click(screen.getByRole('button',{name:'B'}))
  expect(screen.getByRole('button',{name:'A'})).toBeEnabled()
})

it('keeps rupees and precise amounts when switching pie to table', async () => {
  const user = userEvent.setup()
  render(<VisualCard visual={{
    title: 'Revenue by category', visual_type: 'graph', provenance: {intent:'grouped_total'},
    props:{chart_type:'pie', currency:'INR', labels:['Beverages','Other'],
      datasets:[{name:'Revenue (SUM)',values:[722870,994700]}]},
  }}/>)
  expect(screen.getByText('42.1%')).toBeVisible()
  expect(screen.getByText('₹722,870')).toBeVisible()
  await user.click(screen.getByRole('button',{name:'Table'}))
  expect(screen.getByRole('table')).toHaveTextContent('₹722,870')
})

it('provides the grouped trend as bars or an exact table without a pie', async () => {
  const user = userEvent.setup()
  render(<VisualCard visual={{
    title:'Passengers by month', visual_type:'graph', provenance:{intent:'grouped_total'},
    props:{chart_type:'line', labels:['1960-06','1960-07'],
      datasets:[{name:'Passengers', values:[535000,622000]}]},
  }}/>)
  expect(screen.queryByRole('button',{name:'Pie'})).toBeNull()
  await user.click(screen.getByRole('button',{name:'Bar'}))
  expect(screen.getByRole('img',{name:/bar chart/})).toBeVisible()
  await user.click(screen.getByRole('button',{name:'Table'}))
  expect(screen.getByRole('table')).toHaveTextContent('622,000')
})

it('switches measures without reordering the ranked entities', async () => {
  const user = userEvent.setup()
  render(<VisualCard visual={{
    title:'Hospital capacity', visual_type:'table',
    props:{columns:['Rank','Site','Patients','Beds'],values:[[1,'West',500,23],[2,'East',230,54]]},
  }}/>)
  await user.click(screen.getByRole('button',{name:'Bar'}))
  await user.selectOptions(screen.getByLabelText('Measure'),'Beds')
  expect(screen.getByRole('list',{name:'Beds'})).toHaveTextContent('West23East54')
  expect(screen.queryByRole('button',{name:'Pie'})).toBeNull()
})

it('allows an exact table but no pie for non-additive measurements', async () => {
  const user = userEvent.setup()
  render(<VisualCard visual={{title:'Diameter by planet',visual_type:'graph',
    props:{chart_type:'bar',labels:['A','B'],datasets:[{name:'Diameter',values:[1.5,12.4]}]}}}/>)
  expect(screen.queryByRole('button',{name:'Pie'})).toBeNull()
  await user.click(screen.getByRole('button',{name:'Table'}))
  expect(screen.getByRole('table')).toHaveTextContent('12.4')
})

it('lets a chronological bar follow-up switch back to a line without another query', async () => {
  const user = userEvent.setup()
  render(<VisualCard visual={{
    title: 'Brazil · Population by year', visual_type: 'graph', provenance: {intent: 'public_series'},
    props: {chart_type: 'bar', labels: ['2018','2019','2020'],
      datasets: [{name: 'Population', values: [206107261,207455459,208660842]}]},
  }}/>)
  await user.click(screen.getByRole('button', {name:'Line'}))
  expect(screen.getByRole('img', {name:/line chart/})).toBeVisible()
  await user.click(screen.getByRole('button', {name:'Table'}))
  expect(screen.getByRole('table')).toHaveTextContent('207,455,459')
  expect(screen.queryByRole('button', {name:'Pie'})).toBeNull()
})

it('keeps original World Bank values available while displaying readable decimals', async () => {
  const user = userEvent.setup()
  const original = 82.5756097560976
  const props = {chart_type: 'line' as const, labels:['2017','2018'],
    datasets:[{name:'Life expectancy',values:[original,82.6756097561]}]}
  render(<VisualCard visual={{title:'France by year', visual_type:'graph',
    provenance:{intent:'public_series'},props}}/>)
  await user.click(screen.getByRole('button',{name:'Table'}))
  expect(screen.getByText('82.58')).toHaveAttribute('title',String(original))
  expect(screen.getByText('82.68')).toBeVisible()
  expect(props.datasets[0].values[0]).toBe(original)
})
