import {useEffect, useState} from 'react';
import {api} from './api';
import type {components} from './generated';
import {Button, formatDate} from './ui';

type Counts = components['schemas']['OperationCounts'];

export function SnapshotStatus({at, loading, error}: {at?: string; loading?: boolean; error?: unknown}) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!at) return;
    const timer = window.setInterval(() => setNow(Date.now()), 10_000);
    return () => window.clearInterval(timer);
  }, [at]);
  const age = Math.max(Date.now(), now) - Date.parse(at || '');
  const label = loading ? 'Refreshing' : error ? 'Refresh failed' : !at ? 'Not checked yet'
    : !Number.isFinite(age) || age < 0 || age >= 60_000 ? 'Stale' : 'Recent';
  return <span role="status" className="muted">{label}{at && <> · snapshot <time dateTime={at}>{formatDate(at)}</time></>}</span>;
}

export type ActiveProbe = {label: string; controller: AbortController};

export function ProbeProgress({probe, counts}: {probe: ActiveProbe; counts?: boolean}) {
  const [progress, setProgress] = useState<Counts>();
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const start = Date.now();
    let pending = false;
    const timer = window.setInterval(() => {
      setSeconds(Math.floor((Date.now() - start) / 1000));
      if (!counts || pending) return;
      pending = true;
      void api<Counts>('/operations', {signal: controller.signal})
        .then(value => {if (!controller.signal.aborted) setProgress(value);})
        .catch(() => setProgress(undefined)).finally(() => {pending = false;});
    }, 1000);
    return () => {controller.abort(); window.clearInterval(timer);};
  }, [probe, counts]);
  return <div className="notice task-choice">
    <span role="status">{probe.label} · in progress · {seconds}s
      {progress && <> · this session {progress.active} running, {progress.queued} queued, {progress.canceling} stopping</>}
    </span>
    <Button onClick={() => probe.controller.abort()}>Cancel check</Button>
  </div>;
}
