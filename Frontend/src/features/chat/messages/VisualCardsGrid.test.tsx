import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { normalizePipelineOutput, type VisualOutput } from '../../../types/chat';
import { VisualCardsGrid } from './VisualCardsGrid';

const visuals: VisualOutput[] = [
  {
    visual_type: 'metric',
    title: 'Revenue',
    subtitle: 'Revenue grew 12% versus last month.',
    props: { label: 'Revenue', value: 4.2, change_pct: 12, direction: 'up' },
  },
  {
    visual_type: 'insight',
    title: 'What changed',
    subtitle: 'Growth was concentrated in the enterprise segment.',
    props: {
      text: 'Enterprise drove most of the increase.',
      context: 'Compared with the prior month.',
    },
  },
];

describe('VisualCardsGrid — InsightDeck card layer', () => {
  it('renders a title and insight subtitle for every visual', () => {
    render(<VisualCardsGrid visuals={visuals} />);

    expect(screen.getByLabelText('Visual results')).toHaveClass(
      'visual-cards-grid',
    );
    expect(
      document.querySelectorAll('.visual-cards-grid__title'),
    ).toHaveLength(2);
    expect(
      screen.getByText('Revenue grew 12% versus last month.'),
    ).toHaveClass('visual-cards-grid__subtitle');
    expect(
      screen.getByText('Growth was concentrated in the enterprise segment.'),
    ).toHaveClass('visual-cards-grid__subtitle');
  });

  it('opens a keyboard-navigable presentation deck and restores focus on exit', async () => {
    const user = userEvent.setup();
    render(<VisualCardsGrid visuals={visuals} />);

    const present = screen.getByRole('button', { name: 'Present 2 visuals' });
    await user.click(present);

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByRole('heading', { name: 'Revenue' })).toBeInTheDocument();
    expect(
      within(dialog).getByText('Revenue grew 12% versus last month.'),
    ).toBeInTheDocument();
    expect(within(dialog).getByText('1 / 2')).toBeInTheDocument();

    await user.keyboard('{ArrowRight}');
    expect(
      within(dialog).getByRole('heading', { name: 'What changed' }),
    ).toBeInTheDocument();
    expect(within(dialog).getByText('2 / 2')).toBeInTheDocument();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(present).toHaveFocus();
  });
});

it('switches annual comparisons without changing the units or inventing growth', async () => {
  const user = userEvent.setup();
  const response = normalizePipelineOutput({answer: 'Annual estimates', visuals: [{
    visual_type: 'graph', title: 'Revenue estimates',
    props: {
      chart_type: 'line', labels: ['2024', '2025'], currency: 'USD',
      datasets: [
        { name: 'East', values: [1e9, 1.5e9] },
        { name: 'West', values: [0, 1e9] },
      ],
    },
  }] });
  render(<VisualCardsGrid visuals={response!.visuals} />);
  expect(screen.getByText('+50.0% vs 2024')).toBeInTheDocument();
  expect(screen.getAllByText('$1.5B')).toHaveLength(2);
  await user.click(screen.getByRole('button', { name: '2024' }));
  expect(screen.getByRole('list', { name: '2024 comparison' })).toHaveTextContent('West$0');
  expect(screen.queryByText(/% vs/)).not.toBeInTheDocument();
  expect(screen.getByText('View trend across all years')).toBeInTheDocument();
});

it('shows a single measured high with its unit and label only for complete, unambiguous charts', () => {
  const chart = (values: (number | null)[]): VisualOutput => ({
    visual_type: 'graph', title: 'Sales',
    props: { chart_type: 'bar', labels: ['North', 'South', 'West'], currency: 'USD', datasets: [{ name: 'Sales', values }] },
  });
  const { rerender } = render(<VisualCardsGrid visuals={[chart([5, 12, 8])]} />);
  const high = screen.getByText('Highest value').parentElement!;
  expect(high).toHaveTextContent('$12');
  expect(high).toHaveTextContent('South');
  for (const values of [[5, 12, 12], [null, 12, 8]]) {
    rerender(<VisualCardsGrid visuals={[chart(values)]} />);
    expect(screen.queryByText('Highest value')).toBeNull();
  }
  rerender(<VisualCardsGrid visuals={[visuals[0], chart([5, 12, 8])]} />);
  expect(screen.queryByText('Highest value')).toBeNull();
});
