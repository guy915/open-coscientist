import {useRef, useState} from 'react';
import {
  getSpend,
  type ProviderCredit,
  type SpendSnapshot,
} from '@/shared/api/spend';
import {Button, Card, TextField} from '@/shared/ui';

function money(value: number | null, currency: 'USD') {
  return value === null
    ? 'Not configured'
    : new Intl.NumberFormat(undefined, {style: 'currency', currency}).format(
        value,
      );
}

function CreditCard({title, credit}: {title: string; credit: ProviderCredit}) {
  return (
    <Card size="panel">
      <h2>{title}</h2>
      <p>
        Spent this cycle: {money(credit.cycle_spent_usd, 'USD')}. Remaining
        credit after holds: {money(credit.remaining_credit_usd, 'USD')}.
      </p>
      <p>
        Unknown usage: {money(credit.reserved_usd, 'USD')}. Usable before the
        95% stop: {money(credit.usable_allowance_usd, 'USD')}.
      </p>
      <p>
        Reset:{' '}
        {credit.reset_at === null
          ? 'Not configured'
          : new Date(credit.reset_at * 1000).toLocaleString()}
        . Slot {credit.available ? 'available' : 'unavailable'}.
      </p>
      <p className="text-cosci-muted">
        This is the app's ledger. The provider's own balance can be lower.
      </p>
    </Card>
  );
}

export function SpendView() {
  const [token, setToken] = useState('');
  const [snapshot, setSnapshot] = useState<SpendSnapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);

  async function load() {
    const current = ++generation.current;
    setBusy(true);
    setError('');
    setSnapshot(null);
    try {
      const result = await getSpend(token);
      if (generation.current === current) setSnapshot(result);
    } catch (failure) {
      if (generation.current === current) {
        setError(
          failure instanceof Error ? failure.message : 'Spend unavailable.',
        );
      }
    } finally {
      if (generation.current === current) setBusy(false);
    }
  }

  return (
    <section className="mx-auto grid max-w-3xl gap-5 p-6 phone:p-4">
      <h1 className="m-0 text-2xl">Model spend</h1>
      <Card size="panel">
        <label htmlFor="spend-token">Operator token</label>
        <TextField
          id="spend-token"
          type="password"
          autoComplete="off"
          value={token}
          onChange={event => {
            generation.current++;
            setToken(event.target.value);
            setSnapshot(null);
            setBusy(false);
            setError('');
          }}
        />
        <Button
          onClick={() => void load()}
          disabled={!token || busy}
          layoutClassName="mt-3"
        >
          {busy ? 'Loading…' : 'Load spend'}
        </Button>
        <p className="mb-0 text-cosci-muted">
          The token stays in this page's memory.
        </p>
      </Card>
      {error && <p role="alert">{error}</p>}
      {snapshot && (
        <>
          <CreditCard title="OpenAI API credit" credit={snapshot.openai} />
          <CreditCard title="Claude API credit" credit={snapshot.anthropic} />
        </>
      )}
      {snapshot && snapshot.cache_by_role.length > 0 && (
        <Card size="panel">
          <h2>Cache usage by call type</h2>
          <ul className="grid gap-3 pl-5">
            {snapshot.cache_by_role.map(row => (
              <li key={`${row.provider}:${row.role}`}>
                {row.role} ({row.provider}): {row.calls} calls;{' '}
                {row.prompt_tokens.toLocaleString()} prompt tokens;{' '}
                {row.cache_read_tokens.toLocaleString()} read;{' '}
                {row.cache_write_tokens.toLocaleString()} write;{' '}
                {money(row.cost, row.currency)}.
              </li>
            ))}
          </ul>
        </Card>
      )}
    </section>
  );
}
