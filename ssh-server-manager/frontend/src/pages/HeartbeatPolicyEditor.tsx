import {useState} from 'react';
import type {HeartbeatPolicy, Host} from '../types';
import type {HeartbeatMonitor} from '../useHeartbeat';
import {Button, ErrorNotice, Field, Modal} from '../ui';

type Props = {
  monitor: HeartbeatMonitor;
  hosts: Host[];
  ids: string[];
  onClose: () => void;
  onSaved: () => void;
};

const fields = ['interval', 'failure_threshold', 'enabled', 'desktop_enabled'] as const;
type Setting = typeof fields[number];
type Modes = Record<Setting, string>;

export function describeHeartbeat(monitor: HeartbeatMonitor, policy: HeartbeatPolicy = {}) {
  const defaults = monitor.alerts?.settings;
  const interval = policy.interval ?? monitor.status?.interval;
  const threshold = policy.failure_threshold ?? defaults?.failure_threshold;
  const enabled = policy.enabled ?? defaults?.enabled;
  const desktop = policy.desktop_enabled ?? defaults?.desktop_enabled;
  return [
    interval ? `Every ${interval}s` : 'Service interval',
    `${threshold} ${threshold === 1 ? 'failure' : 'failures'}`,
    enabled ? desktop ? 'Web + desktop' : 'Web alerts' : 'Alerts off',
  ].join(' · ');
}

/** Unchanged, inherited, and explicit values are distinct operations in a bulk edit. */
export default function HeartbeatPolicyEditor({monitor, hosts, ids, onClose, onSaved}: Props) {
  const bulk = ids.length > 1;
  const [cursor] = useState(monitor.policyCursor);
  const [original] = useState(monitor.policies ?? {});
  const defaults = monitor.alerts!.settings;
  const names = new Map(hosts.map(host => [host.id, host.alias]));
  const missing = ids.some(id => !names.has(id));
  const stale = !cursor || cursor !== monitor.policyCursor;
  const first = original[ids[0]] ?? {};
  const [modes, setModes] = useState<Modes>(() => {
    const mode = (key: Setting) => bulk ? 'keep' : first[key] == null ? 'inherit'
      : typeof first[key] === 'number' ? 'custom' : first[key] ? 'on' : 'off';
    return {interval: mode('interval'), failure_threshold: mode('failure_threshold'),
      enabled: mode('enabled'), desktop_enabled: mode('desktop_enabled')};
  });
  const [interval, setIntervalSeconds] = useState(String((!bulk && first.interval) || monitor.status?.interval || 30));
  const [threshold, setThreshold] = useState(String((!bulk && first.failure_threshold) || defaults.failure_threshold));
  const [busy, setBusy] = useState(false), [error, setError] = useState<unknown>();
  const changes: HeartbeatPolicy = {};
  for (const key of fields) {
    if (modes[key] === 'keep') continue;
    if (modes[key] === 'inherit') changes[key] = null;
    else if (key === 'interval') changes.interval = Number(interval);
    else if (key === 'failure_threshold') changes.failure_threshold = Number(threshold);
    else changes[key] = modes[key] === 'on';
    if (!bulk && changes[key] === (first[key] ?? null)) delete changes[key];
  }
  const valid = (value: number | null | undefined, min: number, max: number) =>
    value == null || (Number.isInteger(value) && value >= min && value <= max);
  const invalid = !valid(changes.interval, 5, 240) || !valid(changes.failure_threshold, 1, 30);
  const disabled = busy || missing || stale || monitor.unavailable || invalid || !Object.keys(changes).length;
  const save = async () => {
    if (disabled || !cursor) return;
    setBusy(true);
    setError(undefined);
    try {await monitor.savePolicies(ids, changes, cursor); onSaved();}
    catch (reason) {setError(reason);}
    finally {setBusy(false);}
  };
  const choice = (key: Setting, label: string, fallback: string) => <Field label={label}>
    <select value={modes[key]} disabled={busy} onChange={event => setModes({...modes, [key]: event.target.value})}>
      {bulk && <option value="keep">Keep current</option>}
      <option value="inherit">Default · {fallback}</option>
      {key === 'interval' || key === 'failure_threshold' ? <option value="custom">Custom</option>
        : <><option value="on">On</option><option value="off">Off</option></>}
    </select>
  </Field>;
  return <Modal title="Heartbeat settings" subtitle={bulk ? `${ids.length} selected hosts` : names.get(ids[0])}
    onClose={() => {if (!busy) onClose();}}>
    <form onSubmit={event => {event.preventDefault(); void save();}}>
      <div className="heartbeat-settings">
        <ErrorNotice error={error}/>
        {(missing || stale || monitor.unavailable) && <p className="notice danger" role="alert">{missing
          ? 'A selected host was removed. Close and select the hosts again.'
          : stale ? 'Heartbeat settings changed. Close and reopen to review the latest values.'
          : 'Heartbeat settings are unavailable. Retrying…'}</p>}
        <p className="muted">{bulk && 'Keep current leaves each host’s value unchanged. '}Default follows the service and alert settings. Saving won’t start monitoring or change its scope.</p>
        <div className="form-grid">
          <div className="policy-value">
            {choice('interval', 'Heartbeat interval', monitor.status?.interval ? `${monitor.status.interval}s` : 'Service')}
            {modes.interval === 'custom' && <Field label="Interval (seconds)"><input type="number" min={5} max={240} required
              disabled={busy} value={interval} onChange={event => setIntervalSeconds(event.target.value)}/></Field>}
          </div>
          <div className="policy-value">
            {choice('failure_threshold', 'Failure threshold', String(defaults.failure_threshold))}
            {modes.failure_threshold === 'custom' && <Field label="Consecutive failures"><input type="number" min={1} max={30} required
              disabled={busy} value={threshold} onChange={event => setThreshold(event.target.value)}/></Field>}
          </div>
          {choice('enabled', 'Offline and recovery alerts', defaults.enabled ? 'On' : 'Off')}
          {choice('desktop_enabled', 'Desktop notifications', defaults.desktop_enabled ? 'On' : 'Off')}
        </div>
        <p className="muted">Desktop notifications require alerts and show host aliases on this computer.</p>
        {invalid ? <p role="alert">Use whole numbers from 5 to 240 seconds and 1 to 30 failures.</p>
          : <div className="heartbeat-history">
            <strong>After saving</strong>
            <ul aria-label="Heartbeat settings preview">{ids.map(id => <li key={id}>
              <div><strong>{names.get(id) ?? 'Removed host'}</strong><p className="muted">{describeHeartbeat(monitor, {...original[id], ...changes})}</p></div>
            </li>)}</ul>
          </div>}
      </div>
      <div className="modal-footer">
        <Button variant="ghost" disabled={busy} onClick={() => setModes({
          interval: 'inherit', failure_threshold: 'inherit', enabled: 'inherit', desktop_enabled: 'inherit',
        })}>Reset to defaults</Button>
        <Button disabled={busy} onClick={onClose}>Cancel</Button>
        <button type="submit" className="button primary" disabled={disabled}>{busy ? 'Saving…'
          : bulk ? `Apply to ${ids.length} hosts` : 'Save changes'}</button>
      </div>
    </form>
  </Modal>;
}
