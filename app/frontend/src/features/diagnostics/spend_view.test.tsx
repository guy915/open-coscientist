import {act, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {
  getSpend,
  type ProviderCredit,
  type SpendSnapshot,
} from '@/shared/api/spend';
import {SpendView} from './spend_view';

vi.mock('@/shared/api/spend', () => ({getSpend: vi.fn()}));
afterEach(() => vi.clearAllMocks());

function credit(spent: number): ProviderCredit {
  return {
    available: true,
    cycle_spent_usd: spent,
    reserved_usd: 0,
    grant_usd: 100,
    remaining_credit_usd: 100 - spent,
    usable_allowance_usd: 95 - spent,
    reset_at: null,
  };
}

it('shows the credit of each paid provider', async () => {
  vi.mocked(getSpend).mockResolvedValue({
    openai: credit(1),
    anthropic: {...credit(2), available: false},
    cache_by_role: [],
  });
  render(<SpendView />);
  fireEvent.change(screen.getByLabelText('Operator token'), {
    target: {value: 'private-token'},
  });
  fireEvent.click(screen.getByRole('button', {name: 'Load spend'}));
  const openai = await screen.findByText('OpenAI API credit');
  expect(openai.parentElement).toHaveTextContent('Spent this cycle: $1.00');
  expect(openai.parentElement).toHaveTextContent('Slot available');
  const claude = screen.getByText('Claude API credit').parentElement;
  expect(claude).toHaveTextContent('Spent this cycle: $2.00');
  expect(claude).toHaveTextContent('Slot unavailable');
});

it('keeps the token out of storage and hides old spend on a failed refresh', async () => {
  vi.mocked(getSpend).mockRejectedValue(new Error('not found'));
  const local = vi.spyOn(Storage.prototype, 'setItem');
  render(<SpendView />);
  expect(getSpend).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Operator token'), {
    target: {value: 'private-token'},
  });
  fireEvent.click(screen.getByRole('button', {name: 'Load spend'}));
  await waitFor(() =>
    expect(screen.getByRole('alert')).toHaveTextContent('not found'),
  );
  expect(getSpend).toHaveBeenCalledWith('private-token');
  expect(local).not.toHaveBeenCalled();
  expect(screen.queryByText('Claude API credit')).not.toBeInTheDocument();
  local.mockRestore();
});

it('discards a reply after the operator changes the token', async () => {
  let finish: (result: SpendSnapshot) => void = () => {};
  vi.mocked(getSpend).mockReturnValue(
    new Promise(resolve => {
      finish = resolve;
    }),
  );
  render(<SpendView />);
  const input = screen.getByLabelText('Operator token');
  fireEvent.change(input, {target: {value: 'first'}});
  fireEvent.click(screen.getByRole('button', {name: 'Load spend'}));
  fireEvent.change(input, {target: {value: 'second'}});
  await act(async () => {
    finish({openai: credit(1), anthropic: credit(2), cache_by_role: []});
  });
  expect(screen.queryByText('Claude API credit')).not.toBeInTheDocument();
  expect(screen.getByRole('button', {name: 'Load spend'})).toBeEnabled();
});
