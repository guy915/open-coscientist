import {afterEach, expect, it, vi} from 'vitest';
import {fetchWithSession, resetNetworkFailureForTests} from './runs';
import {DIAGNOSTIC_EVENT} from '@/shared/lib/diagnostic_events';

afterEach(() => {
  vi.unstubAllGlobals();
  resetNetworkFailureForTests();
});

function observe() {
  const details: unknown[] = [];
  const listener = (event: Event) =>
    details.push((event as CustomEvent).detail);
  window.addEventListener(DIAGNOSTIC_EVENT, listener);
  return {
    details,
    stop: () => window.removeEventListener(DIAGNOSTIC_EVENT, listener),
  };
}

it('records failed HTTP status and path without query, headers or body', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response('', {status: 403})),
  );
  const observed = observe();
  await fetchWithSession('/api/runs/private-run?token=secret', {
    method: 'POST',
    headers: {Authorization: 'Bearer secret'},
    body: 'secret',
  });
  observed.stop();
  expect(observed.details).toEqual([
    {
      stage: 'fetch_failed',
      level: 'warning',
      payload: {method: 'POST', path: '/api/runs/private-run', status: 403},
    },
  ]);
  expect(JSON.stringify(observed.details)).not.toContain('secret');
});

it('preserves network failures while excluding their potentially private error text', async () => {
  const error = new Error('private credential in failed transport');
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(error));
  const observed = observe();
  await expect(fetchWithSession('/api/runs')).rejects.toBe(error);
  observed.stop();
  expect(observed.details).toEqual([
    {
      stage: 'fetch_failed',
      level: 'warning',
      payload: {method: 'GET', path: '/api/runs', status: 'network'},
    },
  ]);
});

it('never recursively logs a failed log ingestion request', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response('', {status: 503})),
  );
  const observed = observe();
  await fetchWithSession('/api/logs', {method: 'POST'});
  observed.stop();
  expect(observed.details).toEqual([]);
});

it('does not record a status the caller expects', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response('', {status: 404})),
  );
  const observed = observe();
  const res = await fetchWithSession('/api/runs/r1/report', undefined, [404]);
  observed.stop();
  expect(res.status).toBe(404);
  expect(observed.details).toEqual([]);
});

it('does not record a network failure while the browser is offline', async () => {
  const error = new TypeError('Failed to fetch');
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(error));
  const onLine = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
  const observed = observe();
  await expect(fetchWithSession('/status')).rejects.toBe(error);
  observed.stop();
  onLine.mockRestore();
  expect(observed.details).toEqual([]);
});

it('records one network failure per unreachable spell, then again after recovery', async () => {
  const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
  vi.stubGlobal('fetch', fetchMock);
  const observed = observe();
  await expect(fetchWithSession('/status')).rejects.toThrow();
  await expect(fetchWithSession('/status')).rejects.toThrow();
  await expect(fetchWithSession('/api/launch-status')).rejects.toThrow();
  fetchMock.mockResolvedValueOnce(new Response('{}', {status: 200}));
  await fetchWithSession('/status');
  await expect(fetchWithSession('/status')).rejects.toThrow();
  observed.stop();
  expect(observed.details).toHaveLength(2);
});

it('does not record a request the page aborted', async () => {
  const controller = new AbortController();
  controller.abort();
  vi.stubGlobal(
    'fetch',
    vi.fn().mockRejectedValue(new DOMException('Aborted', 'AbortError')),
  );
  const observed = observe();
  await expect(
    fetchWithSession('/api/runs', {signal: controller.signal}),
  ).rejects.toThrow();
  observed.stop();
  expect(observed.details).toEqual([]);
});
