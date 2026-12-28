import {useEffect, useRef, useState} from 'react';
import {api, ApiError, json, segment} from '../api';
import type {ImportPreview, ImportResult} from '../types';
import {Button, EmptyState, ErrorNotice, Field, Icon, Modal} from '../ui';

export function FirstHost({onImport, onAdd}: {onImport: () => void; onAdd: () => void}) {
  return <EmptyState title="Your servers, in one place">
    <p>Start with a saved SSH alias or add a host. Review its login before running your first check.</p>
    <div className="first-host">
      <Button onClick={onImport}><Icon name="hosts"/><span><strong>Import personal hosts</strong>
        <small>Preview aliases in your OpenSSH config.</small></span></Button>
      <Button onClick={onAdd}><Icon name="cpu"/><span><strong>Add a GPU node</strong>
        <small>Give the node an alias and a cluster tag.</small></span></Button>
      <Button onClick={onAdd}><Icon name="route"/><span><strong>Connect through a bastion</strong>
        <small>Add the bastion first. Use its alias under Jump hosts on the target.</small></span></Button>
    </div>
  </EmptyState>;
}

export function checkGuidance(code?: string | null) {
  switch (code) {
    case 'host-key-untrusted': return 'Stop and verify the host key fingerprint with the administrator over a trusted channel. Update known_hosts only after verification. Never bypass the check.';
    case 'authentication-failed': return 'Check the user and credential in Edit. Verify the saved identity under Credentials before another login.';
    case 'dns-failed': return 'Verify the hostname, VPN and DNS settings on the connecting device.';
    case 'timeout': case 'connection-refused': case 'network-unreachable':
      return 'Check the route, VPN and SSH port. Verify each jump host before the destination.';
    case 'ssh-not-found': return 'Run hoploom doctor on this device to review missing SSH tools.';
    default: return 'Review the endpoint and jump hosts. Run a full diagnosis when authorized.';
  }
}

function ImportSummary({result, onClose}: {result: ImportResult; onClose: () => void}) {
  const available = [...result.added, ...result.updated, ...result.unchanged];
  const [alias, setAlias] = useState(available[0] ?? '');
  return <Modal title="Import results" onClose={onClose}>
    <div className="stack">
      <p role="status">{result.added.length} added · {result.updated.length} updated · {result.unchanged.length} unchanged · {result.skipped.length} skipped · {result.errors.length} errors</p>
      {!!result.skipped.length && <p className="notice warning">Kept the saved profiles for {result.skipped.join(', ')}. Rename conflicting aliases or preview again to review replacements.</p>}
      {result.errors.map((item, i) => <p className="notice danger" role="alert" key={i}>{item.alias} · {item.message}</p>)}
      {!!alias && <>
        <Field label="Continue with"><select value={alias} onChange={event => setAlias(event.target.value)}>
          {available.map(name => <option key={name}>{name}</option>)}
        </select></Field>
        <p>Review the SSH identity, or choose a saved credential in Edit. Select Run check only when you are ready to sign in.</p>
      </>}
    </div>
    <div className="modal-footer">
      <Button onClick={onClose}>Done</Button>
      {alias && <a className="button primary" href={`#/hosts/${segment(alias)}`}>Review host</a>}
    </div>
  </Modal>;
}

export function ImportDialog({onClose, onSaved}: {onClose: () => void; onSaved: () => Promise<void>}) {
  const [config, setConfig] = useState(''), [preview, setPreview] = useState<ImportPreview>();
  const [overwrite, setOverwrite] = useState(false), [result, setResult] = useState<ImportResult>();
  const [error, setError] = useState<unknown>(), [busy, setBusy] = useState(false);
  const sequence = useRef(0);
  useEffect(() => () => {sequence.current++;}, []);
  const clearPreview = () => {setPreview(undefined); setOverwrite(false);};
  const run = async (apply: boolean) => {
    if (busy || (apply && !preview && !result)) return;
    const current = ++sequence.current;
    setBusy(true);
    setError(undefined);
    try {
      const source = config ? {config} : {};
      if (result) {await onSaved(); return;}
      if (apply && preview) {
        const saved = await api<ImportResult>('/import/apply', json('POST', {
          ...source, overwrite, expected_revision: preview.revision,
        }));
        // A failed refresh must never invite a second apply of a committed import.
        clearPreview();
        if (current === sequence.current) setResult(saved);
        await onSaved();
      } else {
        clearPreview();
        const plan = await api<ImportPreview>('/import/preview', json('POST', source));
        if (current === sequence.current) setPreview(plan);
      }
    } catch (reason) {
      if (current === sequence.current) {
        if (reason instanceof ApiError && reason.status === 409) clearPreview();
        setError(reason);
      }
    } finally {setBusy(false);}
  };
  if (result && (busy || error)) return <Modal title="Import saved" onClose={onClose}>
    <p role="status">{busy ? 'Refreshing the host list…' : 'Your profiles were saved. Refresh the list to continue.'}</p>
    <ErrorNotice error={error}/><Button disabled={busy} onClick={() => void run(false)}>Refresh list</Button>
  </Modal>;
  if (result) return <ImportSummary result={result} onClose={onClose}/>;
  const conflicts = preview?.items.filter(item => item.action === 'conflict') ?? [];
  const count = preview?.items.filter(item => overwrite || item.action !== 'conflict').length ?? 0;
  return <Modal title="Import OpenSSH configuration" onClose={() => {if (!busy) onClose();}}>
    <div className="stack">
      <p>Preview resolves aliases with local OpenSSH. Use a trusted config only. Apply saves profiles locally and leaves your SSH config unchanged. No login is attempted.</p>
      <Field label="Config path · leave blank for default"><input placeholder="~/.ssh/config" value={config}
        disabled={busy} onChange={event => {sequence.current++; setConfig(event.target.value); clearPreview();}}/></Field>
      <ErrorNotice error={error}/>
      {preview && <>
        <p>{preview.items.length} hosts found · {count} selected for import</p>
        {!preview.items.length && <p className="notice warning">No literal host aliases found. Check the path and Host entries, or use Add host to enter one manually.</p>}
        <div className="checklist">
          {preview.items.map(({server, action}) => <div key={server.alias}>
            <strong>{server.alias}</strong> · {action === 'conflict' ? overwrite ? 'replace' : 'skip conflict' : action}
            <div className="mono">{server.username}@{server.hostname}:{server.port}</div>
            {!!server.proxy_jumps?.length && <small>Via {server.proxy_jumps.join(' → ')}</small>}
          </div>)}
          {preview.warnings?.map(item => <div className="notice warning" key={item.alias + item.code}>
            <p>{item.alias}: {item.message}</p>
            <p>Source config: <code>{item.source_config}</code></p>
            {item.fallback_config && <p>Authentication fallback: <code>{item.fallback_config}</code></p>}
            {item.identity_files.length > 0 && <p>Configured IdentityFile paths: {item.identity_files.map(path => <code key={path}>{path} </code>)}</p>}
          </div>)}
        </div>
        {preview.errors.map((item, i) => <p className="notice warning" key={i}>{item.alias}: {item.message}</p>)}
        {!!preview.skipped_patterns.length && <p className="muted">Skipped patterns: {preview.skipped_patterns.join(', ')}</p>}
        {!!conflicts.length && <div className="notice warning">
          <p>Conflicts are skipped by default. Rename aliases to keep both profiles. Replacing updates endpoints and jumps while retaining saved credentials.</p>
          <label><input type="checkbox" checked={overwrite} disabled={busy} onChange={event => setOverwrite(event.target.checked)}/>
            Replace {conflicts.length} conflicting {conflicts.length === 1 ? 'profile' : 'profiles'} · {conflicts.map(item => item.server.alias).join(', ')}</label>
        </div>}
      </>}
    </div>
    <div className="modal-footer"><Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button disabled={busy} onClick={() => void run(false)}>Preview</Button>
      <Button variant="primary" disabled={busy || !count} onClick={() => void run(true)}>Import hosts</Button>
    </div>
  </Modal>;
}
