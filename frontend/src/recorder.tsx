import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { get } from './api';

interface RecorderStatus {
  state: string;
  pending_ticks: number;
  durable_ticks_pending: number;
  last_committed_received_at: string | null;
  dropped_ticks: number;
  queue_age_seconds: number | null;
}

const labels: Record<string, string> = {
  SCHEDULED: 'Scheduled', KITE_SIGN_IN_NEEDED: 'Kite sign-in needed', CONNECTING: 'Connecting',
  AWAITING_TICKS: 'Waiting for ticks', RECORDING: 'Recording', DATABASE_BEHIND: 'Database catching up',
  CAPTURE_ISSUE: 'Capture issue', FEED_STALE: 'Feed stale', FEED_DISCONNECTED: 'Feed disconnected',
  CLOSED: 'Session closed', DRAINING: 'Final flush pending', DISABLED: 'Disabled',
};

export function RecorderControl() {
  const query = useQuery({
    queryKey: ['standalone-recorder'],
    queryFn: () => get<RecorderStatus>('recorder/status'),
    refetchInterval: 5000,
    retry: false,
  });
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');
  const status = query.data;
  const state = query.isError ? 'UNREACHABLE' : status?.state;
  const alert = ['CAPTURE_ISSUE', 'DATABASE_BEHIND', 'FEED_STALE', 'FEED_DISCONNECTED', 'KITE_SIGN_IN_NEEDED', 'UNREACHABLE'].includes(state ?? '');

  async function start() {
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/v1/recorder/start', { method: 'POST', headers: { 'X-Research-Action': '1' } });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(data?.detail || 'Recorder start failed');
      }
      await query.refetch();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(false); }
  }

  const committed = status?.last_committed_received_at && new Date(status.last_committed_received_at)
    .toLocaleTimeString('en-IN', { hour12: false, timeZone: 'Asia/Kolkata' });
  return <div className="recorder-control" aria-label="Tick recording">
    <div className="kv" title={status ? String(status.pending_ticks) + ' pending, ' + status.dropped_ticks + ' dropped' : undefined}>
      <span className="lbl">Tick recorder {committed && '· DB ' + committed}</span>
      <span aria-live="polite" className={alert ? 'warn-t' : state === 'RECORDING' ? 'up' : ''}>
        {state === 'UNREACHABLE' ? 'Recorder unreachable' : state ? (labels[state] || state) : 'Checking…'}
      </span>
    </div>
    {state === 'SCHEDULED' && <button type="button" className="btn sm" disabled={busy} onClick={() => void start()}>Start recording</button>}
    {state === 'KITE_SIGN_IN_NEEDED' && <a className="btn sm" href="http://127.0.0.1:8765/api/v1/kite/auth/start">Sign in to Kite</a>}
    {error && <span className="warn-t" role="alert">{error}</span>}
  </div>;
}
