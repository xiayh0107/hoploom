import {useState, type FormEvent} from 'react';
import {api, json, segment} from '../api';
import {useDialogState, useHash, useResource} from '../hooks';
import type {Host, OfficialPluginCatalogItem, PluginDepsReport, PluginDetail, PluginDiscovery, PluginSummary, PluginVerification} from '../types';
import {Badge, Button, EmptyState, ErrorNotice, Icon, Modal, PageHeader, formatDate} from '../ui';

const ORIGINS = ['all', 'builtin', 'official', 'workspace', 'draft'] as const;

export default function PluginsPage({hosts}: {hosts: Host[]}) {
  const {data: plugins, error: loadError, loading, reload} = useResource<PluginSummary[]>('/plugins');
  const hash = useHash(), selectedKey = decode(hash.split('?')[0].split('/')[2]);
  const [query, setQuery] = useState('');
  const [originFilter, setOriginFilter] = useState<(typeof ORIGINS)[number]>('all');
  const [discovery, setDiscovery] = useDialogState<PluginDiscovery | undefined>('plugin-discovery', undefined);
  const [catalog, setCatalog] = useDialogState<OfficialPluginCatalogItem[] | undefined>('plugin-catalog', undefined);
  const [error, setError] = useState<unknown>();
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);

  const filtered = plugins?.filter(plugin =>
    (originFilter === 'all' || plugin.origin === originFilter) &&
    `${plugin.plugin_key} ${plugin.name} ${plugin.description} ${plugin.capabilities.join(' ')} ${(plugin.servers || []).map(h => h.alias).join(' ')}`.toLocaleLowerCase().includes(query.toLocaleLowerCase())
  );
  const selected = filtered?.find(plugin => plugin.plugin_key === selectedKey || plugin.id === selectedKey)
    || plugins?.find(plugin => plugin.plugin_key === selectedKey || plugin.id === selectedKey)
    || filtered?.[0];

  const perform = async (task: () => Promise<void>, refresh = true) => {
    if (busy) return;
    setBusy(true); setError(undefined); setNotice('');
    try {await task(); if (refresh) reload();}
    catch (reason) {setError(reason);}
    finally {setBusy(false);}
  };

  const discover = () => perform(async () => {
    const result = await api<PluginDiscovery>('/plugins/discover', json('POST', {}));
    setDiscovery(result);
  });
  const openCatalog = () => perform(async () => {
    setCatalog(await api<OfficialPluginCatalogItem[]>('/plugins/catalog'));
  }, false);
  const pruneDrafts = () => perform(async () => {
    const result = await api<{pruned_count: number}>('/plugins/prune-drafts', json('POST', {}));
    setNotice(result.pruned_count ? `Pruned ${result.pruned_count} expired draft(s).` : 'No expired drafts to prune.');
  });

  const draftCount = plugins?.filter(p => p.origin === 'draft').length || 0;
  const pendingApproval = plugins?.filter(p => p.needs_approval).length || 0;

  return <div className="page plugins-page">
    <PageHeader
      eyebrow="Modular capabilities"
      title="Plugins"
      description="Manage zero-dependency declarative plugins, install official heavy previewers in isolated environments, and review Tier B script SHA-256 approvals."
    >
      {draftCount > 0 && <Button disabled={busy} onClick={() => void pruneDrafts()}>Prune expired drafts</Button>}
      <Button disabled={busy} onClick={() => void discover()}><Icon name="refresh"/>Discover local</Button>
      <Button variant="primary" disabled={busy} onClick={() => void openCatalog()}><Icon name="plus"/>Official catalog</Button>
    </PageHeader>
    {pendingApproval > 0 && <div role="status" className="notice warning">{pendingApproval} script plugin{pendingApproval === 1 ? '' : 's'} awaiting human SHA-256 approval before execution.</div>}
    <ErrorNotice error={error || loadError}/>
    {notice && <div role="status" className="notice success">{notice}</div>}
    <div className="master-detail">
      <aside className="master-list">
        <div className="master-toolbar">
          <label className="search-box"><Icon name="search"/><input aria-label="Search plugins" placeholder="Search key, capability, or host" value={query} onChange={event => setQuery(event.target.value)}/></label>
          <div className="segmented" role="group" aria-label="Filter plugins by origin">
            {ORIGINS.map(origin => <button type="button" key={origin} aria-pressed={originFilter === origin} onClick={() => setOriginFilter(origin)}>{origin === 'all' ? 'All' : origin}</button>)}
          </div>
        </div>
        {filtered?.map(plugin => <a
          key={plugin.id}
          href={`#/plugins/${segment(plugin.plugin_key)}`}
          className={`master-item plugin-item ${selected?.id === plugin.id ? 'active' : ''}`}
          aria-current={selected?.id === plugin.id ? 'true' : undefined}
        >
          <span className="skill-lines">
            <strong>{plugin.name}</strong>
            <small className="mono">{plugin.plugin_key}</small>
            <small>{plugin.origin} · {plugin.tier === 'declarative' ? 'Tier A' : 'Tier B'} · {plugin.capabilities.join(', ')}</small>
          </span>
          <Badge tone={statusTone(plugin.status)}>{statusLabel(plugin.status)}</Badge>
        </a>)}
        {!filtered?.length && <p className="master-empty">{loading ? 'Loading plugins…' : query ? 'No matching plugins' : 'No plugins found'}</p>}
      </aside>
      <section className="detail-panel">
        {selected ? <PluginDetailPanel
          key={`${selected.id}:${selected.updated_at}:${selected.approved_sha256 || ''}:${(selected.servers || []).map(h => h.id).sort().join(',')}`}
          summary={selected}
          hosts={hosts}
          pageBusy={busy}
          onChanged={message => {if (message) setNotice(message); reload();}}
        /> : <EmptyState title={loading ? 'Loading plugins…' : 'Select a plugin'}><p>Inspect capabilities, approve Tier B script digests, prepare isolated environments, or assign host services.</p></EmptyState>}
      </section>
    </div>

    {catalog && <Modal title="Official plugin catalog" subtitle="On-demand previewers installed into your local private plugin directory." onClose={() => setCatalog(undefined)}>
      <div className="stack">
        {catalog.map(item => <div key={item.plugin_key} className="panel">
          <div className="plugin-block-head">
            <div><strong>{item.name}</strong> <span className="mono muted">{item.plugin_key}</span></div>
            <Badge tone={item.installed ? 'ok' : ''}>{item.installed ? 'Installed' : `v${item.version}`}</Badge>
          </div>
          <p className="muted">{item.description}</p>
          {(item.python_dependencies?.length || 0) > 0 && <p className="mono muted">Deps: {(item.python_dependencies || []).join(', ')}</p>}
          <div className="actions">
            <Button variant={item.installed ? 'secondary' : 'primary'} disabled={busy} onClick={() => void perform(async () => {
              const installed = await api<PluginDetail>('/plugins/install', json('POST', {plugin_key: item.plugin_key}));
              setCatalog(await api<OfficialPluginCatalogItem[]>('/plugins/catalog'));
              setNotice(`Installed ${installed.plugin_key}. Review and approve its SHA-256 digest before running.`);
              location.hash = `#/plugins/${segment(installed.plugin_key)}`;
            })}>{item.installed ? 'Reinstall' : 'Install plugin'}</Button>
          </div>
        </div>)}
        {!catalog.length && <p className="muted">No bundled optional plugins found.</p>}
      </div>
    </Modal>}

    {discovery && <Modal title="Local plugin discovery" onClose={() => setDiscovery(undefined)}>
      <div className="stack">
        {!discovery.candidates.length && <p className="muted">No local workspace, installed, or draft plugins found.</p>}
        {discovery.candidates.map(candidate => <div key={candidate.path} className="panel">
          <strong>{candidate.plugin_key || 'Invalid plugin'}</strong> <Badge tone={candidate.status === 'registered' ? 'ok' : 'warning'}>{candidate.status}</Badge>
          <p className="mono muted">{candidate.path}</p>
          {candidate.error && <p className="notice warning">{candidate.error}</p>}
        </div>)}
        {discovery.conflicts.map((conflict, index) => <p key={index} className="notice warning">Conflict ({conflict.type}): {conflict.plugin_key || (conflict.paths || []).join(', ')}</p>)}
      </div>
    </Modal>}
  </div>;
}

function PluginDetailPanel({summary, hosts, pageBusy, onChanged}: {summary: PluginSummary; hosts: Host[]; pageBusy: boolean; onChanged: (message?: string) => void}) {
  const {data: detail, reload} = useResource<PluginDetail>(`/plugins/${segment(summary.plugin_key)}`);
  const originalIds = new Set((summary.servers || []).map(host => host.id));
  const [ids, setIds] = useState(originalIds);
  const [hostQuery, setHostQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [verification, setVerification] = useState<PluginVerification | null>(null);
  const [depsReport, setDepsReport] = useState<PluginDepsReport | null>(null);

  const plugin = detail || summary;
  const changes = hosts.filter(host => ids.has(host.id) !== originalIds.has(host.id));
  const dirty = changes.length > 0;
  const disabled = busy || pageBusy;
  const filteredHosts = hosts.filter(host => `${host.alias} ${host.username}@${host.hostname} ${host.tags.join(' ')}`.toLocaleLowerCase().includes(hostQuery.toLocaleLowerCase()));

  const runAction = async (task: () => Promise<string | void>) => {
    if (disabled) return;
    setBusy(true); setError(undefined);
    try {
      const msg = await task();
      reload();
      onChanged(msg || undefined);
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  };

  const saveHosts = async (event: FormEvent) => {
    event.preventDefault();
    if (disabled || !dirty) return;
    await runAction(async () => {
      await api(`/plugins/${segment(plugin.plugin_key)}/servers`, json('PUT', {server_ids: [...ids]}));
      return `Updated host bindings for ${plugin.plugin_key}.`;
    });
  };

  return <>
    <header className="detail-panel-header">
      <div>
        <span className="eyebrow">{plugin.origin} · {plugin.tier === 'declarative' ? 'Tier A declarative' : 'Tier B python script'}</span>
        <h2>{plugin.name}</h2>
        <p>{plugin.description}</p>
      </div>
      <div className="actions">
        <Button disabled={disabled} onClick={() => void runAction(async () => {
          const result = await api<PluginVerification>(`/plugins/${segment(plugin.plugin_key)}/verify`, json('POST', {}));
          setVerification(result);
        })}>Verify</Button>
        {plugin.tier === 'python_script' && plugin.needs_approval && <Button variant="primary" disabled={disabled} onClick={() => void runAction(async () => {
          await api<PluginDetail>(`/plugins/${segment(plugin.plugin_key)}/approve`, json('POST', {expected_sha256: plugin.content_sha256 || null}));
          return `Approved ${plugin.plugin_key} (${(plugin.content_sha256 || '').slice(0, 12)}).`;
        })}><Icon name="shield"/>Approve SHA-256</Button>}
        {plugin.origin === 'draft' && <Button variant="primary" disabled={disabled} onClick={() => void runAction(async () => {
          await api<PluginDetail>(`/plugins/${segment(plugin.plugin_key)}/promote`, json('POST', {}));
          return `Promoted ${plugin.plugin_key} to workspace.`;
        })}>Promote to workspace</Button>}
        <Button disabled={disabled} onClick={() => void runAction(async () => {
          const next = plugin.lifecycle === 'disabled';
          await api<PluginDetail>(`/plugins/${segment(plugin.plugin_key)}/state`, json('PUT', {enabled: next}));
          return `${next ? 'Enabled' : 'Disabled'} ${plugin.plugin_key}.`;
        })}>{plugin.lifecycle === 'disabled' ? 'Enable' : 'Disable'}</Button>
      </div>
    </header>

    <div className="panel-section">
      <ErrorNotice error={error}/>
      {plugin.status_message && <p className={`notice ${plugin.needs_approval || plugin.status === 'needs_attention' ? 'warning' : ''}`}>{plugin.status_message}</p>}
      <dl className="metadata">
        <dt>Plugin key</dt><dd className="mono">{plugin.plugin_key} · v{plugin.version}</dd>
        <dt>Status</dt><dd><Badge tone={statusTone(plugin.status)}>{statusLabel(plugin.status)}</Badge></dd>
        <dt>Capabilities</dt><dd>{plugin.capabilities.join(', ')}</dd>
        {plugin.root_path && <><dt>Local directory</dt><dd className="mono">{plugin.root_path}</dd></>}
        {plugin.content_sha256 && <><dt>Current SHA-256</dt><dd className="mono">{plugin.content_sha256}</dd></>}
        {plugin.tier === 'python_script' && <><dt>Approved SHA-256</dt><dd className="mono">{plugin.approved_sha256 || 'Not yet approved'}</dd></>}
        {plugin.expires_at && <><dt>Draft expires</dt><dd>{formatDate(plugin.expires_at)}</dd></>}
        <dt>Last used</dt><dd>{formatDate(plugin.last_used_at)}</dd>
      </dl>
    </div>

    {(plugin.python_dependencies?.length || 0) > 0 && <div className="panel-section">
      <div className="plugin-block-head">
        <h3>Isolated Python environment</h3>
        <Button variant={plugin.env_status === 'ready' ? 'secondary' : 'primary'} disabled={disabled} onClick={() => void runAction(async () => {
          const report = await api<PluginDepsReport>(`/plugins/${segment(plugin.plugin_key)}/deps/install`, json('POST', {}));
          setDepsReport(report);
          return report.ready ? `Prepared isolated environment for ${plugin.plugin_key}.` : (report.message || 'Environment requires attention.');
        })}>{plugin.env_status === 'ready' ? 'Re-verify env' : 'Install isolated deps'}</Button>
      </div>
      <p className="muted">Packages are installed into a dedicated plugin virtualenv (never Hoploom&apos;s core environment): <code className="mono">{(plugin.python_dependencies || []).join(', ')}</code></p>
      {depsReport && <div className={`notice ${depsReport.ready ? 'success' : 'warning'}`}>{depsReport.message || `Environment status: ${depsReport.status}`}</div>}
    </div>}

    {verification && <div className="panel-section">
      <h3>Verification checks</h3>
      <div className="stack">{verification.checks.map(check => <div key={check.id}><Badge tone={check.status === 'ok' ? 'ok' : check.status === 'failed' ? 'failed' : 'warning'}>{check.status}</Badge> <strong>{check.id}</strong> — <span className="muted">{check.message}</span></div>)}</div>
    </div>}

    <div className="panel-section">
      <h3>Declared operations</h3>
      <div className="plugin-ops-list">
        {plugin.operations.map(op => <div key={op.id} className="plugin-op-row">
          <div>
            <strong>{op.title}</strong> <code className="mono">{op.id}</code>
            {op.description && <small className="muted">{op.description}</small>}
          </div>
          <div className="actions">
            <Badge>{op.data_source_kind}</Badge>
            <Badge tone={op.mutating ? 'warning' : 'ok'}>{op.mutating ? 'mutating' : 'read-only'}</Badge>
          </div>
        </div>)}
      </div>
    </div>

    {!plugin.capabilities.every(c => c === 'file.previewer') && <form onSubmit={event => void saveHosts(event)}>
      <div className="panel-section">
        <h3>Assigned hosts</h3>
        <p className="muted">Attached host plugins appear in the host details Services card without triggering remote calls until invoked. {ids.size} selected.</p>
        <div className="toolbar"><label className="search-box"><Icon name="search"/><input aria-label="Filter plugin hosts" placeholder="Filter hosts" value={hostQuery} onChange={event => setHostQuery(event.target.value)}/></label></div>
        <div className="host-tiles">{filteredHosts.map(host => <label key={host.id} className={`host-tile${ids.has(host.id) ? ' selected' : ''}${ids.has(host.id) !== originalIds.has(host.id) ? (ids.has(host.id) ? ' adding' : ' removing') : ''}`}><input type="checkbox" aria-label={`Assign ${host.alias}`} disabled={disabled} checked={ids.has(host.id)} onChange={event => setIds(previous => {const next = new Set(previous); event.target.checked ? next.add(host.id) : next.delete(host.id); return next;})}/><span className="host-tile-text"><strong>{host.alias}</strong><small className="mono">{host.username}@{host.hostname}</small></span></label>)}</div>
      </div>
      <footer className="panel-actions">
        <span className="save-status">{dirty ? <><span className="status-dot warning"/>{changes.length} unsaved {changes.length === 1 ? 'change' : 'changes'}</> : <><span className="status-dot ok"/>All bindings saved</>}</span>
        <Button disabled={disabled || !dirty} onClick={() => {setIds(originalIds); setError(undefined);}}>Discard</Button>
        <Button type="submit" variant="primary" disabled={disabled || !dirty}>{busy ? 'Saving…' : 'Save bindings'}</Button>
      </footer>
    </form>}
  </>;
}

function statusTone(status: string) {
  if (status === 'ready') return 'ok';
  if (status === 'missing' || status === 'invalid' || status === 'hash_mismatch') return 'failed';
  if (status === 'approval_required' || status === 'needs_attention' || status === 'expired') return 'warning';
  return '';
}

function statusLabel(status: string) {
  if (status === 'ready') return 'Ready';
  if (status === 'approval_required') return 'Needs approval';
  if (status === 'hash_mismatch') return 'Hash changed';
  if (status === 'needs_attention') return 'Needs env';
  if (status === 'disabled') return 'Disabled';
  if (status === 'expired') return 'Expired';
  return status;
}

function decode(value?: string) {try {return value ? decodeURIComponent(value) : undefined;} catch {return undefined;}}
