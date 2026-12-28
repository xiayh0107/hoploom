import {useEffect, useId, useState} from 'react';
import {api, json} from '../api';
import {useDialogState} from '../hooks';
import type {HeartbeatAlerts, HeartbeatAutostartStatus, HeartbeatStatus, Host} from '../types';
import type {HeartbeatMonitor} from '../useHeartbeat';
import {Button, ErrorNotice, Field, Modal, StatusDot, formatDate} from '../ui';

type Props = {hosts: Host[]; selection: Set<string>; monitor: HeartbeatMonitor; canConfigureLogin: boolean};

const startupPath = '/heartbeat/autostart';

function LoginSwitch({status, disabled, scope, interval, timeout, aliases}: {
  status?: HeartbeatStatus; disabled: boolean; scope: string[]; interval: string; timeout: string;
  aliases: (ids: string[]) => string;
}) {
  const description = useId();
  const [saved, setSaved] = useState<HeartbeatAutostartStatus>();
  const [busy, setBusy] = useState(false), [error, setError] = useState<unknown>();
  useEffect(() => {
    const controller = new AbortController();
    api<HeartbeatAutostartStatus>(startupPath, {signal: controller.signal})
      .then(result => {if (!controller.signal.aborted) setSaved(result);})
      .catch(reason => {if (!controller.signal.aborted) setError(reason);});
    return () => controller.abort();
  }, []);
  const toggle = async () => {
    if (!saved?.supported || busy) return;
    const body = saved.enabled ? {enabled: false} : status?.running
      ? {enabled: true, started_at: status.started_at}
      : {enabled: true, identifiers: scope.length ? scope : null, interval: Number(interval), timeout: Number(timeout)};
    setBusy(true);
    setError(undefined);
    try {setSaved(await api<HeartbeatAutostartStatus>(startupPath, json('PUT', body)));}
    catch (reason) {setError(reason);}
    finally {setBusy(false);}
  };
  const cannotEnable = disabled || !status || status.stopping || (status.running && !status.started_at);
  return <div className="heartbeat-login">
    <div>
      <strong>Start at login</strong>
      <p id={description} className="muted" aria-live="polite">
        {busy ? 'Saving…' : !saved ? (error ? 'Unable to read startup settings.' : 'Checking startup settings…')
          : !saved.supported ? 'Unavailable on this system.'
          : saved.enabled ? <>On · Every {saved.interval}s · {saved.timeout}s timeout · up to {saved.concurrency} at once<br/>
            {saved.host_ids ? aliases(saved.host_ids) : 'All hosts, including future additions'}</>
          : 'Off · Turn on to save the settings above for your next login.'}
      </p>
      {saved?.enabled && <p className="muted">Starting or stopping now keeps these login settings.</p>}
    </div>
    <button type="button" role="switch" aria-label="Start at login" aria-describedby={description}
      aria-checked={!!saved?.enabled} disabled={busy || !saved?.supported || (!saved.enabled && cannotEnable)}
      onClick={() => void toggle()}/>
    {saved?.problem && <p role="alert">{saved.problem}</p>}
    <ErrorNotice error={error}/>
  </div>;
}

function AlertSettings({alerts, monitor, hosts}: {alerts: HeartbeatAlerts; monitor: HeartbeatMonitor; hosts: Host[]}) {
  const {settings, recent, offline_ids} = alerts;
  const [draft, setDraft] = useState<string>();
  const [busy, setBusy] = useState(false), [error, setError] = useState<unknown>();
  const threshold = draft ?? String(settings.failure_threshold);
  const count = Number(threshold);
  const valid = Number.isInteger(count) && count >= 1 && count <= 30;
  const disabled = busy || monitor.unavailable;
  const names = new Map(hosts.map(host => [host.id, host.alias]));
  const save = async (enabled: boolean, desktop: boolean) => {
    if (disabled) return;
    setBusy(true);
    setError(undefined);
    try {
      await monitor.saveAlerts({enabled, failure_threshold: valid ? count : settings.failure_threshold, desktop_enabled: desktop});
      setDraft(undefined);
    } catch (reason) {setError(reason);}
    finally {setBusy(false);}
  };
  return <div className="heartbeat-settings">
    {monitor.policies && <p className="muted">These are the inventory defaults. Individual host settings take priority.</p>}
    <div className="heartbeat-option">
      <div><strong>Offline &amp; recovery alerts</strong>
        <p className="muted">Notify once when a monitored host becomes unreachable and once when SSH succeeds again.</p>
      </div>
      <button type="button" role="switch" aria-label="Offline and recovery alerts" aria-checked={settings.enabled}
        disabled={disabled || (!settings.enabled && !valid)} onClick={() => void save(!settings.enabled, false)}/>
    </div>
    <form className="heartbeat-threshold" onSubmit={event => {
      event.preventDefault();
      if (valid) void save(settings.enabled, settings.desktop_enabled);
    }}>
      <Field label="Consecutive failures"><input type="number" min={1} max={30} step={1} required
        disabled={disabled} value={threshold} onChange={event => setDraft(event.target.value)}/></Field>
      <button className="button secondary" type="submit" disabled={disabled || !valid || count === settings.failure_threshold}>Apply</button>
    </form>
    {!valid ? <p role="alert">Enter a whole number from 1 to 30.</p>
      : <p className="muted">Set 1–30 consecutive network failures. Login and host key errors never count as outages.</p>}
    <div className="heartbeat-option">
      <div><strong>Desktop notifications</strong>
        <p className="muted">Show host aliases in system notifications while heartbeat runs, even when this window is closed.</p>
      </div>
      <button type="button" role="switch" aria-label="Desktop notifications" aria-checked={settings.desktop_enabled}
        disabled={disabled || !settings.enabled || (!settings.desktop_enabled && !valid)}
        onClick={() => void save(true, !settings.desktop_enabled)}/>
    </div>
    <ErrorNotice error={error}/>
    {busy && <p role="status">Saving…</p>}
    {settings.enabled && !monitor.status?.running && <p className="notice">Start heartbeat in Monitoring to check hosts.</p>}
    {recent[0]?.desktop_failed && <p className="notice" role="alert">Desktop delivery failed. Check your notification service and permissions. Alerts are still available here.</p>}
    {!!offline_ids.length && <p className="notice danger"><strong>Offline ({offline_ids.length})</strong> · {offline_ids.map(id => names.get(id)).filter(Boolean).join(', ')}</p>}
    <div className="heartbeat-history">
      <strong>Recent alerts</strong>
      {!recent.length ? <p className="muted">No alerts recorded.</p> :
        <ul aria-label="Recent alerts">{recent.map(event => {
          const offline = event.kind === 'offline';
          return <li key={event.id}>
            <StatusDot tone={offline ? 'danger' : 'ok'}/>
            <div><strong>{names.get(event.host_id) ?? 'Host'}</strong> · {offline ? 'Offline' : 'Back online'}
              {offline && <span className="muted"> · {event.failures} {event.failures === 1 ? 'failure' : 'failures'}</span>}
              <time className="muted" dateTime={event.occurred_at}>{formatDate(event.occurred_at)}</time>
            </div>
          </li>;
        })}</ul>}
    </div>
  </div>;
}

export default function HeartbeatControl({hosts, selection, monitor, canConfigureLogin}: Props) {
  const {status, unavailable, changed} = monitor;
  // Freeze the selection at open time so removing the last selected profile
  // never silently expands an authorized subset to the whole inventory.
  const [scope, setScope] = useDialogState<string[] | null>('heartbeat', null);
  const [showAlerts, setShowAlerts] = useState(false);
  const offline = monitor.alerts?.offline_ids.length ?? 0;
  const custom = Object.keys(monitor.policies ?? {}).length;
  const alertPanel = showAlerts && monitor.alerts;
  const [interval, setIntervalSeconds] = useState('30');
  const [timeout, setTimeoutSeconds] = useState('5');
  const [busy, setBusy] = useState(false), [error, setError] = useState<unknown>();
  const active = status?.running;
  const paused = status?.paused_ids || [];
  const intervals = new Set<number>();
  if (status?.running && status.interval && custom) {
    const included = status.host_ids ? new Set(status.host_ids) : null;
    for (const host of hosts) {
      if (!included || included.has(host.id)) intervals.add(monitor.policies?.[host.id]?.interval ?? status.interval);
    }
  }
  const cadence = !intervals.size ? status?.interval : intervals.size === 1 ? Math.min(...intervals)
    : `${Math.min(...intervals)}–${Math.max(...intervals)}`;
  const warning = unavailable || status?.error_code || offline > 0 || (active && paused.length > 0);
  const label = unavailable ? 'Unavailable' : !status ? 'Checking…' : status.stopping ? 'Stopping'
    : active ? status.error_code ? 'Check service' : `${cadence}s${paused.length ? ` · ${paused.length} paused` : ''}` : 'Off';
  const close = () => setScope(null);
  const update = async () => {
    if (busy || !status || !scope || unavailable) return;
    setBusy(true);
    setError(undefined);
    try {
      const next = active
        ? await api<HeartbeatStatus>('/heartbeat/stop', json('POST', {started_at: status.started_at}))
        : await api<HeartbeatStatus>('/heartbeat/start', json('POST', {
          identifiers: scope.length ? scope : null, interval: Number(interval), timeout: Number(timeout),
        }));
      changed(next);
    } catch (reason) {setError(reason);}
    finally {setBusy(false);}
  };
  const aliases = (ids: string[]) => {
    const included = new Set(ids);
    const names = hosts.filter(host => included.has(host.id)).map(host => host.alias);
    return names.length ? names.join(', ') : 'No remaining hosts';
  };
  return <>
    <Button onClick={() => {setError(undefined); setShowAlerts(false); setScope([...selection]);}} aria-haspopup="dialog">
      <StatusDot tone={warning ? 'warning' : active ? 'ok' : ''}/>Heartbeat · {label}
      {offline > 0 && <span className="badge">{offline} offline</span>}
    </Button>
    {scope && <Modal title="Background heartbeat" onClose={close}>
      {monitor.alerts && <div className="segmented heartbeat-tabs" role="group" aria-label="Heartbeat settings">
        <button type="button" aria-pressed={!alertPanel} onClick={() => setShowAlerts(false)}>Monitoring</button>
        <button type="button" aria-pressed={!!alertPanel} onClick={() => setShowAlerts(true)}>Alerts{offline ? ` · ${offline} offline` : ''}</button>
      </div>}
      {unavailable && <p role="alert">Cannot read the local service. Showing the last known state. Retrying…</p>}
      {alertPanel ? <AlertSettings alerts={alertPanel} monitor={monitor} hosts={hosts}/> : <div className="heartbeat-settings">
        <ErrorNotice error={error}/>
        {active ? <>
          <p><strong>{status.stopping ? 'Stopping' : custom ? `Default interval · ${status.interval}s` : `Checking every ${status.interval} seconds`}</strong> · {status.timeout}s timeout · up to {status.concurrency} at once</p>
          <p>{status.host_ids ? aliases(status.host_ids) : `All ${hosts.length} hosts, including future additions`}</p>
          <p>Last batch · {status.last_completed_at ? formatDate(status.last_completed_at) : 'In progress'}<br/>
            {status.checked} checked · {status.failed} failed · {paused.length} paused</p>
          {status.error_code && <p role="alert">A check could not finish. Review local SSH settings and run <code>hoploom doctor</code>.</p>}
          {!!paused.length && <div className="notice">Paused · {aliases(paused)}<br/>
            Verify login details and host keys, including any jump hosts. Run a successful manual check to resume.</div>}
          <p className="muted">Monitoring continues after you close Hoploom. Stopping keeps the last observations.</p>
        </> : <>
          <p><strong>{scope.length ? `Selected hosts (${scope.length})` : `All hosts (${hosts.length})`}</strong><br/>
            {scope.length ? aliases(scope) : 'New hosts will be included. To monitor a subset, select rows before opening this dialog.'}</p>
          <p>Each check signs in over SSH with saved credentials and runs <code>true</code>. Login and host key failures pause checks. The service keeps running when this window closes.</p>
          <div className="form-grid">
            <Field label="Interval (seconds)"><input type="number" min={5} max={240} value={interval} onChange={event => setIntervalSeconds(event.target.value)}/></Field>
            <Field label="Timeout (seconds)"><input type="number" min={1} max={30} value={timeout} onChange={event => setTimeoutSeconds(event.target.value)}/></Field>
          </div>
          <p className="muted">Interval 5–240 seconds. Timeout 1–30 seconds, up to the interval.</p>
        </>}
        {monitor.policies && <p className="muted">{custom > 0 && `${custom} ${custom === 1 ? 'host has' : 'hosts have'} custom settings. `}
          Select rows in Hosts and choose <strong>Heartbeat settings</strong> to set individual intervals and notifications.</p>}
        {canConfigureLogin && <LoginSwitch status={status} disabled={busy || unavailable} scope={scope}
          interval={interval} timeout={timeout} aliases={aliases}/>}
      </div>}
      <div className="modal-footer">
        <Button onClick={close}>Close</Button>
        {!alertPanel && <Button variant={active ? 'danger' : 'primary'} disabled={busy || !status || unavailable || status.stopping}
          onClick={() => void update()}>{busy ? 'Updating…' : active ? 'Stop heartbeat' : 'Start heartbeat'}</Button>}
      </div>
    </Modal>}
  </>;
}
