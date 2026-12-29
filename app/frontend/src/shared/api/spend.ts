import {fetchJson} from './runs';

export interface ProviderCredit {
  available: boolean;
  cycle_spent_usd: number;
  reserved_usd: number;
  grant_usd: number | null;
  remaining_credit_usd: number | null;
  usable_allowance_usd: number | null;
  reset_at: number | null;
}

export interface SpendSnapshot {
  openai: ProviderCredit;
  anthropic: ProviderCredit;
  cache_by_role: {
    provider: 'openai' | 'anthropic';
    currency: 'USD';
    role: string;
    calls: number;
    prompt_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cost: number;
  }[];
}

export function getSpend(token: string): Promise<SpendSnapshot> {
  return fetchJson('/api/spend', {
    headers: {'X-Logs-Token': token},
    cache: 'no-store',
  });
}
