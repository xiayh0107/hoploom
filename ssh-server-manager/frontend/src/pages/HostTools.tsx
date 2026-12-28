import {useState} from 'react';
import {api, json, segment} from '../api';
import {hostCount} from './hostInventory';
import {usePreference} from '../hooks';
import type {Host, TagResult} from '../types';
import {Button, ErrorNotice, Field, KeyHint, Modal} from '../ui';

export type HostAction = {id: string; label: string; key?: string; icon?: string};
export type TerminalTask = 'connect' | 'execute';

export function TaskLinks({host, disabled, open}: {host: Host; disabled: boolean; open: (mode: TerminalTask) => void}) {
  return <>
    <Button disabled={disabled} onClick={() => open('connect')}>Connect…</Button>
    <Button disabled={disabled} onClick={() => open('execute')}>Run command…</Button>
    <a href={`#/ports/${segment(host.id)}`}>Tunnels</a>
    <a href={`#/audit/${segment(host.id)}`}>Audit</a>
  </>;
}

export function HostTools({host, mode, hidden, busy, actions, pins, setPins, run, close}: {
  host: Host; mode: TerminalTask | 'menu'; hidden: boolean; busy: boolean; actions: HostAction[];
  pins: string[]; setPins: (pins: string[]) => void; run: (id: string) => void; close: () => void;
}) {
  const [task, setTask] = useState(mode);
  const [program, setProgram] = useState('uptime');
  const [copied, setCopied] = useState(''), [error, setError] = useState<unknown>();
  const command = task === 'connect' ? `hoploom connect ${host.alias}` : `hoploom exec ${host.alias} -- ${program}`;
  const copy = async () => {
    setError(undefined);
    try {await navigator.clipboard.writeText(command); setCopied(command);}
    catch {setError(new Error('Copy the command above manually. No connection was made.'));}
  };
  return <Modal title={`${task === 'menu' ? 'Actions' : task === 'connect' ? 'Connect' : 'Run command'} · ${host.alias}`} onClose={close}>
    {task === 'menu' ? <div className="stack">
      <div className="identity-actions"><TaskLinks host={host} disabled={hidden} open={setTask}/></div>
      <p className="muted">Checks and diagnosis sign in over SSH. Pin up to three actions to every row.</p>
      {actions.map(action => <div className="task-choice" key={action.id}>
        <Button disabled={busy || (hidden && action.id === 'copy')} onClick={() => run(action.id)}>{action.label}<KeyHint>{action.key}</KeyHint></Button>
        <label><input type="checkbox" checked={pins.includes(action.id)} disabled={pins.length >= 3 && !pins.includes(action.id)}
          onChange={event => setPins(event.target.checked ? [...pins, action.id] : pins.filter(id => id !== action.id))}/>
          Pin <span className="sr-only">{action.label}</span></label>
      </div>)}
      <Button variant="danger" disabled={busy} onClick={() => run('remove')}>Remove host…</Button>
    </div> : hidden ? <p>Show details to review this connection.</p> : <div className="stack">
      <strong>{host.username}@{host.hostname} · port {host.port}</strong>
      <span>{host.proxy_jumps.length ? 'Via ' + host.proxy_jumps.join(' → ') : 'Direct'} · {host.credential_label || 'Default SSH identity'}</span>
      {task === 'execute' && <Field label="Remote command"><select value={program} onChange={event => {setProgram(event.target.value); setCopied(''); setError(undefined);}}>
        <option value="uptime">uptime · system load</option><option value="whoami">whoami · current account</option><option value="true">true · POSIX exit check</option>
      </select></Field>}
      <code className="notice">{command}</code>
      <p>Review the alias and route before running this in your terminal. Only run on an authorized host. Copying does not contact it.</p>
      <p className="muted">Hoploom records {task === 'connect' ? 'the connection request' : 'command arguments and the exit status when available'} in the local audit log. Keep secrets out of commands. After an interruption, check the outcome before retrying.</p>
      <ErrorNotice error={error}/>
      {copied === command && <p role="status">Copied. Ready to paste in your terminal.</p>}
      <div className="modal-footer"><Button onClick={close}>Close</Button><Button variant="primary" onClick={() => void copy()}>Copy command</Button></div>
    </div>}
  </Modal>;
}

type Filter = {tag: string; status: string; group: string};
export function SavedFilters({current, apply, labels, recent}: {
  current: Filter; apply: (filter: Filter) => void; labels: Record<string, string>; recent: Host[];
}) {
  const [saved, save] = usePreference<Filter[]>('host-filters', []);
  const filters = Array.isArray(saved) ? saved.filter(f => f && typeof f.tag === 'string' && Object.hasOwn(labels, f.status) && ['none', 'route', 'tag'].includes(f.group)) : [];
  const name = (f: Filter) => [f.tag === '\u0000untagged' ? 'Untagged' : f.tag || 'All tags', labels[f.status], f.group].join(' · ');
  const exists = filters.some(f => f.tag === current.tag && f.status === current.status && f.group === current.group);
  return <details className="saved-filters"><summary>Saved filters & recent hosts</summary>
    <div className="stack">
      <p className="muted">Save tag, status and grouping in this browser. Search text stays private. Press / to search, F for tags, then use arrows and Enter to open a host.</p>
      <div className="task-choice"><span>{name(current)}</span>
        <Button disabled={exists || filters.length >= 10} onClick={() => save([...filters, current])}>{exists ? 'Saved' : 'Save filter'}</Button>
      </div>
      {filters.map((f, i) => <div key={i} className="task-choice"><Button onClick={() => apply(f)}>{name(f)}</Button>
        <Button aria-label={`Forget ${name(f)}`} onClick={() => save(filters.filter((_, j) => i !== j))}>Forget</Button></div>)}
      {!!recent.length && <div className="identity-actions">Recently viewed {recent.map(host => <a key={host.id} href={`#/hosts/${segment(host.alias)}`}>{host.alias}</a>)}</div>}
    </div>
  </details>;
}

export function BulkTags({hosts, onClose, onSaved}: {hosts: Host[]; onClose: () => void; onSaved: () => Promise<void>}) {
  const [text, setText] = useState(hosts.length === 1 ? hosts[0].tags.join(', ') : '');
  const [error, setError] = useState<unknown>(), [busy, setBusy] = useState(false), [result, setResult] = useState<TagResult>();
  const tags = [...new Set(text.split(',').map(t => t.trim()).filter(Boolean))];
  const save = async () => {
    setBusy(true);
    setError(undefined);
    try {
      if (!result) setResult(await api<TagResult>('/hosts/tags', json('PUT', {hosts: hosts.map(({id, alias, tags}) => ({id, alias, tags})), tags})));
      await onSaved();
    } catch (reason) {setError(reason);}
    finally {setBusy(false);}
  };
  return <Modal title={`Replace tags · ${hostCount(hosts.length)}`} onClose={busy ? () => {} : onClose}>
    <div className="stack">
      {result ? <p role="status">Saved locally. {result.changed} changed, {hosts.length - result.changed} unchanged. Tags · {result.tags.join(', ') || 'None'}</p> : <>
        <p>Replace all tags on these local profiles together. Empty input clears their tags. No SSH connection will be made.</p>
        <Field label="Tags · comma separated"><input disabled={busy} value={text} onChange={event => setText(event.target.value)}/></Field>
        <ul>{hosts.map(host => <li key={host.id}><strong>{host.alias}</strong> · {host.tags.join(', ') || 'None'} → {tags.join(', ') || 'None'}</li>)}</ul>
      </>}
      <ErrorNotice error={error}/>
      <div className="modal-footer"><Button disabled={busy} onClick={onClose}>{result ? 'Done' : 'Cancel'}</Button>
        {(!result || !!error) && <Button variant="primary" disabled={busy} onClick={() => void save()}>{busy ? 'Saving…' : result ? 'Refresh list' : tags.length ? 'Replace tags' : 'Clear tags'}</Button>}
      </div>
    </div>
  </Modal>;
}
