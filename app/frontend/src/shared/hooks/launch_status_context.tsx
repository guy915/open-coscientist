import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import {getLaunchStatus, type LaunchStatus} from '@/shared/api/launch_control';
import {resolveByokRoutes} from '@/shared/lib/client_id';
import {RUNS_CHANGED_EVENT} from '@/shared/lib/dom_events';
import {usePoll} from './timers';

// The server enforces every limit when a run starts, so this only keeps the
// notice current. A blocked visitor waits on it, so recovery shows sooner.
const OPEN_REFRESH_MS = 30_000;
const BLOCKED_REFRESH_MS = 15_000;

export const LaunchStatusContext = createContext<LaunchStatus | null>(null);

export function LaunchStatusProvider({children}: {children: ReactNode}) {
  const [status, setStatus] = useState<LaunchStatus | null>(null);
  const live = useRef(false);
  const pending = useRef(false);
  const refresh = useCallback(async () => {
    if (pending.current) return;
    pending.current = true;
    try {
      const next = await getLaunchStatus();
      if (live.current) setStatus(next);
    } catch {
      // Keep the last known refusal during a transient transport failure.
    } finally {
      pending.current = false;
    }
  }, []);
  useEffect(() => {
    live.current = true;
    void refresh();
    // Starting or stopping a run spends or returns free capacity.
    window.addEventListener(RUNS_CHANGED_EVENT, refresh);
    return () => {
      live.current = false;
      window.removeEventListener(RUNS_CHANGED_EVENT, refresh);
    };
  }, [refresh]);
  const open = status?.free_runs_allowed && status.byok_runs_allowed;
  usePoll(() => void refresh(), open ? OPEN_REFRESH_MS : BLOCKED_REFRESH_MS);
  return (
    <LaunchStatusContext.Provider value={status}>
      {children}
    </LaunchStatusContext.Provider>
  );
}

export function useLaunchStatus() {
  const status = useContext(LaunchStatusContext);
  const byok = resolveByokRoutes() !== null;
  return {
    status,
    runBlocked: status
      ? !(byok ? status.byok_runs_allowed : status.free_runs_allowed)
      : false,
  };
}
