import {Fragment, lazy, Suspense, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode} from 'react';
import {ProbeProgress, SnapshotStatus, type ActiveProbe} from '../TaskStatus';
import {api, json, segment} from '../api';
import {useDialogState, usePreference, useResource} from '../hooks';
import type {Credential, Diagnosis, Host, HostRoute, PluginSummary, PluginViewResponse, RuntimeInfo, SavedPath, Skill, TestResult, Workspace} from '../types';
import {CredentialEditor} from './CredentialsPage';
import {usePreviewObservation} from './usePreviewObservation';
import {availabilityLabels, hostCount, hostRows, hostStatus, hostTone, indexHosts} from './hostInventory';
import {useHostWindow} from './useHostWindow';
import type {HeartbeatMonitor} from '../useHeartbeat';
import HeartbeatControl from './HeartbeatControl';
import {BulkTags, HostTools, SavedFilters, TaskLinks, type HostAction, type TerminalTask} from './HostTools';
import {FirstHost, ImportDialog} from './HostOnboarding';
import {CheckFailure} from './CheckFailure';
import HeartbeatPolicyEditor, {describeHeartbeat} from './HeartbeatPolicyEditor';
export {visibleHostText} from './hostInventory';
import {Badge, Button, EmptyState, ErrorNotice, Field, Icon, KeyHint, Modal, PageHeader, formatDate, relativeTime} from '../ui';

const PluginBlockRenderer = lazy(() => import('../components/PluginBlockRenderer'));

type Props = {hosts: Host[]; credentials: Credential[]; runtime: RuntimeInfo; onRefresh: (hostIds?: string[]) => Promise<void>; hash: string; onCreateCredential: (done: (credential: Credential) => void) => void; monitor?: HeartbeatMonitor};
export function statusLabel(host: Host) {
  const status = hostStatus(host);
  const label = availabilityLabels[status];
  if (host.availability === 'online' && host.last_test_latency_ms != null) return `${label} · ${host.last_test_latency_ms} ms`;
  if (status === 'failed') return host.last_test_error_code?.replaceAll('-', ' ') || label;
  return label;
}
const systemMarks: Record<string,string> = {linux:'LX',ubuntu:'Ub',debian:'Db',fedora:'Fd',centos:'Ce',almalinux:'Al',rocky:'Rk',arch:'Ar',macos:'Mc',darwin:'Mc',windows:'Wi',freebsd:'FB'};
const statusFilters: Record<string,string> = {any:'Any', ...availabilityLabels, blocked:'Blocked', default:'Default host', lastFailed:'Last check failed', viewed:'Recently viewed'};
function hostHash(host: Host) {return `#/hosts/${segment(host.alias)}`;}

export default function HostsPage({hosts, credentials, runtime, onRefresh, hash, onCreateCredential, monitor}: Props) {
  const [query, setQuery] = useState(''), [status, setStatus] = useState('any'), [tag, setTag] = useState(''), [group, setGroup] = usePreference('host-group', 'route'), [details, setDetails] = usePreference('host-details', true);
  const [selection, setSelection] = useState<Set<string>>(new Set()), [editing, setEditing] = useDialogState<Host | 'new' | null>('host-edit',null), [duplicate, setDuplicate] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState<unknown>(), [notice, setNotice] = useState('');
  const [confirmDelete, setConfirmDelete] = useDialogState<Host | null>('host-delete',null), [diagnosis, setDiagnosis] = useDialogState<Diagnosis | null>('host-diagnosis',null), [results, setResults] = useDialogState<TestResult[] | null>('host-results',null), [importing, setImporting] = useDialogState('host-import',false), [tagging, setTagging] = useDialogState<Host[] | null>('host-tags',null);
  const [observationResults, setObservationResults] = useDialogState<TestResult[] | null>('host-observation-results',null), [bulkAction, setBulkAction] = useState<'test' | 'observe' | null>(null);
  const [policyIds, setPolicyIds] = useDialogState<string[] | null>('heartbeat-policies', null);
  const canConfigure = monitor?.policies && monitor.alerts && monitor.policyCursor;
  const [failedCheck, setFailedCheck] = useState<{id: string; result: TestResult; priorCheck?: string | null}>();
  const monitored = useMemo(() => {
    const ids = monitor?.status?.host_ids;
    return ids ? new Set(ids) : null;
  }, [monitor?.status?.host_ids]);
  const [tools, setTools] = useDialogState<{id: string; mode: TerminalTask | 'menu'} | null>('host-actions', null);
  const [recentIds, setRecentIds] = useState<string[]>([]);
  const [pins, setPins] = usePreference<string[]>('host-pins', ['files', 'check', 'copy']);
  const [cursorId, setCursorId] = useState<string | null>(null);
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const [preview, setPreview] = useState<{id: string; anchor: DOMRect; observe: boolean}>();
  const previewTimer = useRef<number | undefined>(undefined), hideTimer = useRef<number | undefined>(undefined);
  const clearPreviewTimers = () => {if (previewTimer.current !== undefined) {window.clearTimeout(previewTimer.current); previewTimer.current = undefined;} if (hideTimer.current !== undefined) {window.clearTimeout(hideTimer.current); hideTimer.current = undefined;}};
  const hidePreview = () => {clearPreviewTimers(); setPreview(undefined);};
  const scheduleHide = () => {clearPreviewTimers(); hideTimer.current = window.setTimeout(() => {hideTimer.current = undefined; setPreview(undefined);}, 140);};
  const showPreview = (host: Host, anchor: HTMLElement, immediate = false) => {
    if (!details) return;
    if (typeof window.matchMedia === 'function' && !window.matchMedia('(hover: hover)').matches) return;
    clearPreviewTimers();
    const display = () => {
      setPreview({id: host.id, anchor: anchor.getBoundingClientRect(), observe: !immediate});
      previewTimer.current = undefined;
    };
    if (immediate) display(); else previewTimer.current = window.setTimeout(display, 260);
  };
  const routeAlias = (() => {try {return decodeURIComponent(hash.split('?')[0].split('/')[2] || '');} catch {return '';}})();
  const inventory = useMemo(() => indexHosts(hosts, details), [hosts, details]);
  useEffect(() => {
    if (!failedCheck) return;
    const current = inventory.byId.get(failedCheck.id);
    // A newer heartbeat supersedes a login failure. A failed facts probe can
    // still be useful after a successful login.
    if (!current || current.alias !== failedCheck.result.alias ||
        (failedCheck.priorCheck !== undefined && current.last_test_at !== failedCheck.priorCheck &&
          current.last_test_error_code !== failedCheck.result.error_code)) setFailedCheck(undefined);
  }, [failedCheck, inventory]);
  const selectedHost = inventory.byAlias.get(routeAlias) || inventory.byId.get(routeAlias);
  const target = tools && inventory.byId.get(tools.id);
  const recent = recentIds.map(id => inventory.byId.get(id)).filter((h): h is Host => !!h);
  useEffect(() => {
    const id = selectedHost?.id;
    if (id) setRecentIds(previous => [id, ...previous.filter(item => item !== id)].slice(0, 8));
  }, [selectedHost?.id]);
  const legacyCredential = hash.startsWith('#/servers/') && hash.split('?')[0].endsWith('/credential');
  useEffect(() => {setSelection(previous => new Set([...previous].filter(id => inventory.byId.has(id))));}, [inventory]);
  const {blocked, scopes, untagged, summary} = inventory;
  const deferredQuery = useDeferredValue(query.toLocaleLowerCase());
  const filtered = useMemo(() => hosts.filter(host => {
    if (!inventory.text.get(host.id)!.includes(deferredQuery)) return false;
    if (tag && (tag === '\u0000untagged' ? host.tags.length : !host.tags.includes(tag))) return false;
    if (status === 'lastFailed') return host.last_test_status === 'failed';
    if (status === 'viewed') return recentIds.includes(host.id);
    if (status === 'default') return host.is_default;
    return status === 'any' || (inventory.blocked.has(host.id) ? 'blocked' : hostStatus(host)) === status;
  }), [hosts, inventory, deferredQuery, tag, status, recentIds]);
  const rows = useMemo(() => hostRows(filtered, group), [filtered, group]);
  const windowed = hosts.length > 200;
  const hostWindow = useHostWindow(rows, cursorId, focusedId, windowed);
  const cursor = rows.findIndex(row => row.host.id === cursorId);
  const previewHost = details && !selectedHost ? filtered.find(host => host.id === preview?.id) : undefined;
  const observation = usePreviewObservation(preview?.observe ? previewHost : undefined, onRefresh, busy);
  const action = async (task: () => Promise<void>) => {if (busy) return; setBusy(true); setMessageTarget(undefined); setError(undefined); setNotice(''); setFailedCheck(undefined); try {await task();} catch (reason) {setError(reason);} finally {setBusy(false);}};
  const [active, setActive] = useState<ActiveProbe>();
  const [messageTarget, setMessageTarget] = useState<string>();
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const probe = <T,>(label: string, path: string, body: unknown, finish: (result: T) => Promise<void>) => action(async () => {
    const controller = new AbortController();
    request.current = controller;
    setMessageTarget(selectedHost?.id);
    setActive({label, controller});
    let result: T;
    try {
      result = await api<T>(path, {...json('POST', body), signal: controller.signal});
    } catch (reason) {
      if (!controller.signal.aborted) throw reason;
      setNotice(`${label} · Canceled locally. A remote check may have finished. Review the last check before retrying.`);
      return;
    } finally {
      request.current = null;
      setActive(undefined);
    }
    await finish(result);
  });
  const failureNotice = failedCheck && <CheckFailure alias={selectedHost ? undefined : failedCheck.result.alias}
    code={failedCheck.result.error_code} log={details ? failedCheck.result.message : null}>
    <HostPicker hosts={hosts} exclude={failedCheck.id}/>
  </CheckFailure>;
  const progress = active && <ProbeProgress probe={active} counts={runtime.capabilities.operation_counts}/>;
  const check = (host: Host) => probe<TestResult>(`Checking ${host.alias}`, `/hosts/${segment(host.id)}/test`, {timeout: 8}, async result => {
    if (!result.ok) setFailedCheck({id: host.id, result, priorCheck: host.last_test_at});
    else setNotice(`${host.alias} · ${details ? result.message : 'Connection succeeded'}`);
    await onRefresh([host.id]);
  });
  const toggleDefault = (host: Host) => action(async () => {
    await api<Host>(`/hosts/${segment(host.id)}/default`, json('PUT', {enabled: !host.is_default}));
    await onRefresh();
    if (!selectedHost) setNotice(host.is_default ? 'Default execution host cleared.' : `${host.alias} is now the default execution host.`);
  });
  const observe = (host: Host) => {
    hidePreview();
    return probe<TestResult>(`Observing ${host.alias}`, `/hosts/${segment(host.id)}/observe`, {timeout: 8}, async result => {
      await onRefresh([host.id]);
      if (!result.ok) setFailedCheck({id: host.id, result});
      else setNotice(`${host.alias} · Host info collected`);
    });
  };
  const batch = async (kind: 'test' | 'observe', identifiers: string[] = [...selection]) => {
    if (busy) return;
    setBulkAction(kind);
    try {
      await probe<{results: TestResult[]}>(`${kind === 'test' ? 'Checking' : 'Observing'} ${hostCount(identifiers.length)}`, `/hosts/${kind}`,
        {identifiers, timeout: 8, concurrency: runtime.capabilities.max_check_concurrency}, async response => {
          if (kind === 'observe') setObservationResults(response.results); else setResults(response.results);
          await onRefresh(identifiers);
        });
    } finally {setBulkAction(null);}
  };
  const diagnose = (host: Host) => probe<Diagnosis>(`Diagnosing ${host.alias}`, `/hosts/${segment(host.id)}/diagnose`, {timeout: 8}, async result => {
    setDiagnosis(result);
    await onRefresh([host.id]);
  });
  const copy = (host: Host) => {if (details) return action(async () => {await navigator.clipboard.writeText(`hoploom connect ${host.alias}`); setNotice(`Copied connection command for ${host.alias}`);});};
  const files = (host: Host) => {location.hash = `#/files/${segment(host.id)}`;};
  const toggle = (id: string) => setSelection(previous => {const next = new Set(previous); next.has(id) ? next.delete(id) : next.add(id); return next;});
  const edit = (host: Host, copy = false) => {setDuplicate(copy); setEditing(host);};
  const pinned = pins.filter(pin => ROW_ACTIONS.some(action => action.id === pin)).slice(0, 3);
  const run = (host: Host, id: string) => {
    if (id === 'files') {files(host); return;}
    if (tools) setTools(null);
    switch (id) {
      case 'check': void check(host); break;
      case 'copy': void copy(host); break;
      case 'diagnose': void diagnose(host); break;
      case 'edit': edit(host); break;
      case 'duplicate': edit(host, true); break;
      case 'tags': setTagging([host]); break;
      case 'remove': setConfirmDelete(host); break;
    }
  };
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.metaKey || event.ctrlKey || event.altKey) return;
      if (document.querySelector('[role="dialog"]')) return;
      if (event.key === 'Escape') {setCursorId(null); hidePreview(); return;}
      const target = event.target;
      if (target instanceof HTMLElement && target.closest('button,a[href],input,textarea,select,summary,[contenteditable]:not([contenteditable="false"]),[role="button"],[role="link"]')) return;
      if (event.key.toLowerCase() === 'h' && event.shiftKey) {event.preventDefault(); setDetails(!details); return;}
      if (event.key.toLowerCase() === 'f') {
        event.preventDefault();
        const current = document.querySelector<HTMLButtonElement>('.scope-chips button[aria-pressed=true]');
        (current ?? document.querySelector<HTMLButtonElement>('.scope-chips button'))?.focus();
        return;
      }
      if (event.key === '/') {event.preventDefault(); document.querySelector<HTMLInputElement>('input[aria-label="Search hosts"]')?.focus(); return;}
      if (!rows.length) return;
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {event.preventDefault(); const next = Math.min(rows.length - 1, Math.max(0, cursor < 0 ? (event.key === 'ArrowDown' ? 0 : rows.length - 1) : cursor + (event.key === 'ArrowDown' ? 1 : -1))); setCursorId(rows[next].host.id); return;}
      const host = rows[cursor]?.host;
      if (!host) return;
      if (event.key === 'Enter') {event.preventDefault(); location.hash = hostHash(host);}
      else {
        const shortcut = ROW_ACTIONS.find(item => item.key === event.key.toUpperCase());
        if (shortcut && !busy && !event.repeat) {event.preventDefault(); run(host, shortcut.id);}
      }
    };
    document.addEventListener('keydown', key);
    return () => document.removeEventListener('keydown', key);
  });
  useEffect(() => {if (selectedHost) hidePreview();}, [selectedHost]);
  useEffect(() => {if (!details) hidePreview();}, [details]);
  useEffect(() => {const hide = () => hidePreview(); document.addEventListener('scroll', hide, true); window.addEventListener('resize', hide); return () => {document.removeEventListener('scroll', hide, true); window.removeEventListener('resize', hide);};}, []);
  useEffect(() => () => clearPreviewTimers(), []);
  const focusRow = (id: string) => setCursorId(id);
  return <div className="page hosts-page">
    <PageHeader title="Hosts" description={summary}>
      {monitor && <HeartbeatControl hosts={hosts} selection={selection} monitor={monitor}
        canConfigureLogin={runtime.capabilities.heartbeat_autostart}/>}
      <Button onClick={() => setDetails(!details)} className={details ? '' : 'pressed'} aria-pressed={!details}><Icon name={details ? 'eye' : 'eye-off'} size={15}/>{details ? 'Hide details' : 'Details hidden'}<KeyHint>⇧H</KeyHint></Button>
      <Button onClick={() => setImporting(true)}>Import SSH config</Button>
      <Button variant="primary" onClick={() => {setDuplicate(false); setEditing('new');}}><Icon name="plus"/>Add host</Button>
    </PageHeader>
    {!details && <div className="privacy-notice" role="status"><Icon name="shield" size={14}/><p>Addresses, users, locations, credential names and notes are masked, and copying them is disabled. Search only matches what is visible.</p><button className="privacy-reveal" aria-label="Show details" onClick={() => setDetails(true)}>Show details · ⇧H</button></div>}
    {!selectedHost && progress}
    {!selectedHost && !confirmDelete && <ErrorNotice error={error}/>}
    {!selectedHost && notice && <div role="status" className="notice">{notice}</div>}
    {!selectedHost && failureNotice}
    <div className="hosts-toolbar">
      <label className="search-box search-field"><Icon name="search"/><input aria-label="Search hosts" onKeyDown={event => {
        if (event.key === 'Escape') event.currentTarget.blur();
        if ((event.key === 'ArrowDown' || event.key === 'Enter') && rows.length && !event.nativeEvent.isComposing && query.toLocaleLowerCase() === deferredQuery) {
          event.preventDefault(); event.currentTarget.blur(); setCursorId(rows[0].host.id);
          if (event.key === 'Enter') location.hash = hostHash(rows[0].host);
        }
      }} placeholder={details ? 'Search alias, hostname, user, notes' : 'Search alias and tags'} value={query} onChange={event => setQuery(event.target.value)}/><KeyHint>/</KeyHint></label>
      <div className="scope-chips" role="group" aria-label="Filter by tag" onKeyDown={event => {
        if (event.key === 'Escape') (event.target as HTMLElement).blur();
        if (event.key === 'ArrowDown' && rows.length) {event.preventDefault(); (event.target as HTMLElement).blur(); setCursorId(rows[0].host.id);}
      }}>
        <button className={`scope-chip${tag === '' ? ' selected' : ''}`} aria-pressed={tag === ''} onClick={() => setTag('')}>All <span className="count">{hosts.length}</span></button>
        {scopes.map(scope => <button key={scope.name} className={`scope-chip${tag === scope.name ? ' selected' : ''}`} aria-pressed={tag === scope.name} onClick={() => setTag(scope.name)}><span className={`tag-dot ${tagTone(scope.name)}`}/>{scope.name} <span className="count">{scope.count}</span></button>)}
        {!!untagged && <button className={`scope-chip${tag === '\u0000untagged' ? ' selected' : ''}`} aria-pressed={tag === '\u0000untagged'} onClick={() => setTag('\u0000untagged')}>Untagged <span className="count">{untagged}</span></button>}
      </div>
      <label className="status-filter">Status<span className="status-filter-value" aria-hidden="true">{statusFilters[status]}<Icon name="arrow" size={10}/></span><select aria-label="Filter by status" value={status} onChange={event => setStatus(event.target.value)}>{Object.entries(statusFilters).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
      <div className="group-filter"><span className="muted">Group</span><div className="segmented" aria-label="Group hosts">{['none','route','tag'].map(value => <button key={value} aria-pressed={group === value} onClick={() => setGroup(value)}>{value === 'route' && <Icon name="route" size={12}/>}{value[0].toUpperCase() + value.slice(1)}</button>)}</div></div>
    </div>
    {!!selection.size && <div className="toolbar selection-bar"><strong>{selection.size} selected</strong><Button disabled={busy || selection.size > runtime.capabilities.max_bulk_hosts} onClick={() => void batch('test')}>{bulkAction === 'test' ? 'Checking…' : 'Run checks'}</Button><Button disabled={busy || selection.size > runtime.capabilities.max_bulk_hosts} onClick={() => void batch('observe')}>{bulkAction === 'observe' ? 'Collecting…' : 'Collect host info'}</Button><Button disabled={busy || selection.size > runtime.capabilities.max_bulk_hosts} onClick={() => setTagging(hosts.filter(host => selection.has(host.id)))}>Edit tags</Button>
      {canConfigure && <Button disabled={busy || selection.size > runtime.capabilities.max_bulk_hosts}
        onClick={() => setPolicyIds([...selection])} aria-haspopup="dialog">Heartbeat settings</Button>}
      <Button variant="ghost" onClick={() => setSelection(new Set())}>Clear selection</Button>{selection.size > runtime.capabilities.max_bulk_hosts && <span>Select at most {runtime.capabilities.max_bulk_hosts} hosts.</span>}</div>}
    {!!hosts.length && <SavedFilters current={{tag, status, group}} labels={statusFilters} recent={recent} apply={f => {
      setQuery(''); setTag(f.tag); setStatus(f.status); setGroup(f.group); setCursorId(null);
    }}/>}
    {!hosts.length ? <FirstHost onImport={() => setImporting(true)} onAdd={() => {setDuplicate(false); setEditing('new');}}/>
      : !filtered.length ? <EmptyState title="No matching hosts"><p>Try another search or filter.</p></EmptyState> : <div className="hosts-card">
      <div className="host-table-region" ref={hostWindow.region} onScroll={hostWindow.onScroll} role="table" aria-label="Hosts" aria-rowcount={hostWindow.rowCount} aria-colcount={7} onFocusCapture={event => setFocusedId((event.target as HTMLElement).closest<HTMLElement>('[data-host-id]')?.dataset.hostId || null)} onBlurCapture={event => setFocusedId((event.relatedTarget as HTMLElement | null)?.closest?.<HTMLElement>('[data-host-id]')?.dataset.hostId || null)}>
        <div className="lane head" role="row" aria-rowindex={1}>
          <div className="cell-check" role="columnheader"><input type="checkbox" aria-label="Select all visible hosts" checked={filtered.length > 0 && filtered.every(host => selection.has(host.id))} onChange={event => setSelection(event.target.checked ? new Set(filtered.map(host => host.id)) : new Set())}/></div>
          <div className="cell-host" role="columnheader">Host<Icon name="up" size={9}/></div>
          <div className="cell-status" role="columnheader" title="Last successful SSH check or session. Status expires after 5 minutes.">Heartbeat</div>
          <div className="cell-endpoint" role="columnheader">Endpoint</div>
          <div className="cell-tags" role="columnheader">Tags</div>
          <div className="cell-credential" role="columnheader">Credential</div>
          <div className="cell-actions" role="columnheader" aria-label="Actions"/>
        </div>
        <div role="rowgroup" className={windowed ? 'host-window-body' : undefined} style={windowed ? {height: hostWindow.height} : undefined}>
        {hostWindow.visible.map(({host, label, child, parent, last, groupStart, groupSize, index, offset, ariaIndex}) => {
          const down = blocked.get(host.id), isCursor = index === cursor;
          return <div key={host.id} role="presentation" className={windowed ? 'host-window-row' : undefined} style={windowed ? {top: offset} : undefined}>{groupStart && <div className={`lane group-row${index === 0 ? ' first' : ''}`} role="row" aria-rowindex={ariaIndex - 1}><span role="cell" aria-colspan={7}>{label} <span className="muted">· {groupSize}</span></span></div>}
            <div className={`lane host-row${isCursor ? ' cursor' : ''}${down ? ' blocked' : ''}${child ? ' route-child' : ''}${parent ? ' route-parent' : ''}${last ? ' route-last' : ''}`} role="row" aria-rowindex={ariaIndex} data-host={host.alias} data-host-id={host.id} onMouseDown={() => focusRow(host.id)}>
              <div className="cell-check" role="cell"><input type="checkbox" aria-label={`Select ${host.alias}`} checked={selection.has(host.id)} onChange={() => toggle(host.id)}/></div>
              <div className="cell-host" role="cell">
                <OsTile logo={host.facts?.os_logo}/>
                <div className="host-lines">
                  <div className="host-name-line"><button className="host-name" aria-label={host.alias} aria-describedby={details && preview?.id === host.id ? 'host-preview' : undefined} onMouseEnter={event => showPreview(host, event.currentTarget.closest<HTMLElement>('.host-row') ?? event.currentTarget)} onMouseLeave={scheduleHide} onFocus={event => showPreview(host, event.currentTarget.closest<HTMLElement>('.host-row') ?? event.currentTarget, true)} onBlur={scheduleHide} onClick={() => {hidePreview(); location.hash = hostHash(host);}}>{host.alias}</button>{host.jump_for_count > 0 && <span className="jump-chip"><Icon name="route" size={10}/>Jump for {host.jump_for_count}</span>}</div>
                  <small>{host.is_default && <strong className="default-host">Default · </strong>}{host.facts?.os_pretty || 'OS unknown'}{details ? host.notes && <> · {host.notes}</> : <> · <MaskedValue/></>}</small>
                </div>
              </div>
              <div className="cell-status" role="cell"><StatusCell host={host} reason={down} live={monitor?.status?.running && (!monitored || monitored.has(host.id))}/></div>
              <div className="cell-endpoint" role="cell"><EndpointCell host={host} details={details}/></div>
              <div className="cell-tags" role="cell"><TagCell tags={host.tags} onAdd={() => setTagging([host])}/></div>
              <div className="cell-credential" role="cell"><span className="credential-name">{details ? host.credential_label || 'Default SSH identity' : host.credential_id ? <MaskedValue label="Credential hidden"/> : 'None'}</span><small>{credentialKind(host.credential_kind)}</small></div>
              <div className="cell-actions row-actions" role="cell"><div className="pinned-group">
                {pinned.map(pin => {
                  const item = ROW_ACTIONS.find(action => action.id === pin)!;
                  return <Button key={pin} variant="ghost" className="action-slot" disabled={busy || (!details && pin === 'copy')} aria-label={`${item.label} ${host.alias}`} title={item.label} onClick={() => run(host, pin)}><Icon name={item.icon || 'file'} size={15}/></Button>;
                })}
                <Button variant="ghost" className="action-slot" aria-haspopup="dialog" aria-label={`More actions for ${host.alias}`} onClick={() => {hidePreview(); setTools({id: host.id, mode: 'menu'});}}><Icon name="more" size={15}/></Button>
              </div></div>
            </div>
          </div>;
        })}
        </div>
      </div>
    </div>}
    {!!filtered.length && <div className="hosts-footer"><span>Showing {filtered.length === hosts.length ? hostCount(hosts.length) : `${filtered.length} of ${hostCount(hosts.length)}`}. Select rows to run checks, edit tags or configure heartbeat in bulk.</span><span className="footer-hints"><span><KeyHint>↑↓</KeyHint>move</span><span><KeyHint>↵</KeyHint>open details</span></span></div>}
    {previewHost && preview && <HostPreview host={observation.host || previewHost} anchor={preview.anchor} loading={observation.loading} failed={observation.failed}/>}
    {selectedHost && !legacyCredential && <HostDetails failure={failedCheck?.id === selectedHost.id && failureNotice} progress={progress || (messageTarget === selectedHost.id && notice && <div role="status" className="notice">{notice}</div>)} links={<TaskLinks host={selectedHost} disabled={!details} open={mode => setTools({id: selectedHost.id, mode})}/>} key={selectedHost.id} host={selectedHost} hosts={hosts} credentials={credentials} onClose={() => {location.hash = '#/hosts';}} onRefresh={onRefresh} onEdit={() => edit(selectedHost)} onCheck={() => void check(selectedHost)} onObserve={() => void observe(selectedHost)} onDiagnose={() => void diagnose(selectedHost)} onFiles={() => files(selectedHost)} onCopy={() => void copy(selectedHost)} onTags={() => setTagging([selectedHost])} onDefault={() => void toggleDefault(selectedHost)}
      heartbeat={canConfigure && monitor ? <><dt><Icon name="pulse" size={14}/>Monitoring</dt>
        <dd><button className="link-button" aria-haspopup="dialog" onClick={() => setPolicyIds([selectedHost.id])}>Heartbeat settings</button>
          <small>{describeHeartbeat(monitor, monitor.policies?.[selectedHost.id])}</small></dd></> : undefined} onRemove={() => setConfirmDelete(selectedHost)} actionError={error} busy={busy}/>}
    {legacyCredential && selectedHost && <LegacyCredential key={selectedHost.id} host={selectedHost} credential={credentials.find(c=>c.id===selectedHost.credential_id)} runtime={runtime} onRefresh={onRefresh}/>}
    {editing && <HostEditor host={editing === 'new' ? undefined : editing} duplicate={duplicate} credentials={credentials} hosts={hosts} onCreateCredential={onCreateCredential} onClose={() => {setEditing(null); if (legacyCredential) location.hash = '#/hosts';}} onSaved={async () => {await onRefresh(); setEditing(null); if (legacyCredential) location.hash = '#/hosts';}}/>}
    {confirmDelete && <Modal title={`Remove ${confirmDelete.alias}?`} onClose={() => setConfirmDelete(null)}><ErrorNotice error={error}/><p>This removes the saved host, directories, bindings and tunnel profiles. Open forwards for this host will close. Credentials and the remote server stay unchanged.</p><p>Any conversation using this host will need a new selection.{confirmDelete.is_default && ' The default execution host will be cleared.'}</p><div className="modal-footer"><Button onClick={() => setConfirmDelete(null)}>Cancel</Button><Button variant="danger" disabled={busy} onClick={() => void action(async () => {await api(`/hosts/${segment(confirmDelete.id)}`, json('DELETE')); setConfirmDelete(null); await onRefresh(); location.hash = '#/hosts';})}>Remove host</Button></div></Modal>}
    {diagnosis && <Modal title={`Diagnosis · ${diagnosis.alias}`} onClose={() => setDiagnosis(null)}>
      <div className="stack">{diagnosis.checks.map(check => check.status === 'failed'
        ? <CheckFailure key={check.id} alias={check.label} code={check.error_code} log={details ? check.message : null}/>
        : <div key={check.id}><Badge tone={check.status}>{check.status}</Badge> <strong>{check.label}</strong>
            <p className="muted">{check.message}</p></div>)}</div>
    </Modal>}
    {results && <BatchResults showDetails={details} title="Batch check results" results={results} onClose={() => setResults(null)}/>}
    {observationResults && <BatchResults showDetails={details} title="Host info results" results={observationResults} onClose={() => setObservationResults(null)}/>}
    {importing && <ImportDialog onClose={() => setImporting(false)} onSaved={onRefresh}/>}
    {policyIds && canConfigure && monitor && <HeartbeatPolicyEditor hosts={hosts} ids={policyIds} monitor={monitor}
      onClose={() => setPolicyIds(null)} onSaved={() => {
        setPolicyIds(null);
        if (!selectedHost) {
          setFailedCheck(undefined);
          setNotice(`Heartbeat settings saved for ${policyIds.length} ${policyIds.length === 1 ? 'host' : 'hosts'}.`);
        }
      }}/>}
    {tools && target && <HostTools key={target.id} host={target} mode={tools.mode} hidden={!details} busy={busy}
      actions={ROW_ACTIONS} pins={pinned} setPins={setPins} run={id => run(target, id)} close={() => setTools(null)}/>}
    {tagging && <BulkTags hosts={tagging} onClose={() => setTagging(null)} onSaved={onRefresh}/>}
  </div>;
}

function BatchResults({title, results, onClose, showDetails}: {showDetails: boolean; title: string; results: TestResult[]; onClose: () => void}) {
  return <Modal title={title} onClose={onClose}><div className="stack">{results.map(result => result.ok
    ? <div key={result.alias}><Badge tone="ok">OK</Badge> <strong>{result.alias}</strong><p className="muted">{result.message}</p></div>
    : <CheckFailure key={result.alias} alias={result.alias} code={result.error_code} log={showDetails ? result.message : null}/>
  )}</div></Modal>;
}

const ROW_ACTIONS: HostAction[] = [
  {id: 'files', label: 'Browse files', key: 'B', icon: 'folder'},
  {id: 'check', label: 'Run check', key: 'T', icon: 'check'},
  {id: 'copy', label: 'Copy SSH command', key: 'C', icon: 'copy'},
  {id: 'diagnose', label: 'Run full diagnosis', key: 'D', icon: 'check'},
  {id: 'edit', label: 'Edit host', key: 'E', icon: 'edit'},
  {id: 'tags', label: 'Edit tags', key: 'L', icon: 'tags'},
  {id: 'duplicate', label: 'Duplicate host', icon: 'copy'},
];

const OS_MARKS: Record<string, {color: string; path: ReactNode}> = {
  ubuntu: {color: '#E95420', path: <path fill="currentColor" d="M17.61.455a3.41 3.41 0 0 0-3.41 3.41 3.41 3.41 0 0 0 3.41 3.41 3.41 3.41 0 0 0 3.41-3.41 3.41 3.41 0 0 0-3.41-3.41zM12.92.8C8.923.777 5.137 2.941 3.148 6.451a4.5 4.5 0 0 1 .26-.007 4.920 4.920 0 0 1 2.585.737A8.316 8.316 0 0 1 12.688 3.6 4.944 4.944 0 0 1 13.723.834 11.008 11.008 0 0 0 12.92.8zm9.226 4.994a4.915 4.915 0 0 1-1.918 2.246 8.36 8.36 0 0 1-.273 8.303 4.89 4.89 0 0 1 1.632 2.54 11.156 11.156 0 0 0 .559-13.089zM3.41 7.932A3.41 3.41 0 0 0 0 11.342a3.41 3.41 0 0 0 3.41 3.409 3.41 3.41 0 0 0 3.41-3.41 3.410 3.410 0 0 0-3.41-3.41zm2.027 7.866a4.908 4.908 0 0 1-2.915.358 11.1 11.1 0 0 0 7.991 6.698 11.234 11.234 0 0 0 2.422.249 4.879 4.879 0 0 1-.999-2.85 8.484 8.484 0 0 1-.836-.136 8.304 8.304 0 0 1-5.663-4.32zm11.405.928a3.41 3.41 0 0 0-3.41 3.41 3.41 3.41 0 0 0 3.41 3.41 3.41 3.41 0 0 0 3.410-3.41 3.41 3.41 0 0 0-3.410-3.41z"/>},
  debian: {color: '#A81D33', path: <path fill="currentColor" d="M13.88 12.685c-.4 0 .08.2.601.28.14-.1.27-.22.39-.33a3.001 3.001 0 01-.99.05m2.14-.53c.23-.33.4-.69.47-1.06-.06.27-.2.5-.33.73-.75.47-.07-.27 0-.56-.8 1.010-.11.6-.14.89m.781-2.05c.05-.721-.14-.501-.2-.221.07.04.13.5.2.22M12.38.31c.2.04.45.07.42.12.23-.05.28-.1-.43-.12m.43.12l-.15.03.14-.01V.43m6.633 9.944c.02.64-.2.95-.38 1.5l-.35.181c-.28.54.03.35-.17.78-.44.39-1.34 1.22-1.62 1.301-.201 0 .14-.25.19-.34-.591.4-.481.6-1.371.85l-.03-.06c-2.221 1.04-5.303-1.02-5.253-3.842-.03.17-.07.13-.12.2a3.551 3.552 0 012.001-3.501 3.361 3.362 0 013.732.48 3.341 3.342 0 00-2.721-1.3c-1.18.01-2.281.76-2.651 1.57-.6.38-.67 1.47-.93 1.661-.361 2.601.66 3.722 2.38 5.042.27.19.08.21.12.35a4.702 4.702 0 01-1.53-1.16c.23.33.47.66.8.91-.55-.18-1.27-1.3-1.48-1.35.93 1.66 3.78 2.921 5.261 2.3a6.203 6.203 0 01-2.33-.28c-.33-.16-.77-.51-.7-.57a5.802 5.803 0 005.902-.84c.44-.35.93-.94 1.07-.95-.2.32.04.16-.12.44.44-.72-.2-.3.46-1.24l.24.33c-.09-.6.74-1.321.66-2.262.19-.3.2.3 0 .97.29-.74.08-.85.15-1.46.08.2.18.42.23.63-.18-.7.2-1.2.28-1.6-.09-.05-.28.3-.32-.53 0-.37.1-.2.14-.28-.08-.05-.26-.32-.38-.861.08-.13.22.33.34.34-.08-.42-.2-.75-.2-1.08-.34-.68-.12.1-.4-.3-.34-1.091.3-.25.34-.74.54.77.84 1.96.981 2.46-.1-.6-.28-1.2-.49-1.76.16.07-.26-1.241.21-.37A7.823 7.824 0 0017.702 1.6c.18.17.42.39.33.42-.75-.45-.62-.48-.73-.67-.61-.25-.65.02-1.06 0C15.082.73 14.862.8 13.8.4l.05.23c-.77-.25-.9.1-1.73 0-.05-.04.27-.14.53-.18-.741.1-.701-.14-1.431.03.17-.13.36-.21.55-.32-.6.04-1.44.35-1.18.07C9.6.68 7.847 1.3 6.867 2.22L6.838 2c-.45.54-1.96 1.611-2.08 2.311l-.131.03c-.23.4-.38.85-.57 1.261-.3.52-.45.2-.4.28-.6 1.22-.9 2.251-1.16 3.102.18.27 0 1.65.07 2.76-.3 5.463 3.84 10.776 8.363 12.006.67.23 1.65.23 2.49.25-.99-.28-1.120-.15-2.080-.49-.7-.32-.85-.7-1.34-1.13l.2.35c-.971-.34-.57-.42-1.361-.67l.21-.27c-.31-.03-.83-.53-.97-.81l-.34.01c-.41-.501-.63-.871-.61-1.161l-.111.2c-.13-.21-1.52-1.901-.8-1.511-.13-.12-.31-.2-.5-.55l.14-.17c-.35-.44-.64-1.02-.62-1.2.2.24.32.3.45.33-.88-2.172-.93-.12-1.601-2.202l.15-.02c-.1-.16-.18-.34-.26-.51l.06-.6c-.63-.74-.18-3.102-.09-4.402.07-.54.53-1.1.88-1.981l-.21-.04c.4-.71 2.341-2.872 3.241-2.761.43-.55-.09 0-.18-.14.96-.991 1.26-.7 1.901-.88.7-.401-.6.16-.27-.151 1.2-.3.85-.7 2.421-.85.16.1-.39.14-.52.26 1-.49 3.151-.37 4.562.27 1.63.77 3.461 3.011 3.531 5.132l.08.02c-.04.85.13 1.821-.17 2.711l.2-.42M9.54 13.236l-.05.28c.26.35.47.73.8 1.01-.24-.47-.42-.66-.75-1.3m.62-.02c-.14-.15-.22-.34-.31-.52.08.32.26.6.43.88l-.12-.36m10.945-2.382l-.07.15c-.1.76-.34 1.511-.69 2.212.4-.73.65-1.541.75-2.362M12.45.12c.27-.1.66-.05.95-.12-.37.03-.74.05-1.1.1l.15.02M3.006 5.142c.07.57-.43.8.11.42.3-.66-.11-.18-.1-.42m-.64 2.661c.12-.39.15-.62.2-.84-.35.44-.17.53-.2.83"/>},
  rocky: {color: '#10B981', path: <path fill="currentColor" d="M23.332 15.957c.433-1.239.668-2.57.668-3.957 0-6.627-5.373-12-12-12S0 5.373 0 12c0 3.28 1.315 6.251 3.447 8.417L15.62 8.245l3.005 3.005zm-2.192 3.819-5.52-5.52L6.975 22.9c1.528.706 3.23 1.1 5.025 1.1 3.661 0 6.94-1.64 9.14-4.224z"/>},
  alpine: {color: '#0D597F', path: <path fill="currentColor" d="M5.998 1.607L0 12l5.998 10.393h12.004L24 12 18.002 1.607H5.998zM9.965 7.12L12.66 9.9l1.598 1.595.002-.002 2.41 2.363c-.2.14-.386.252-.563.344a3.756 3.756 0 01-.496.217 2.702 2.702 0 01-.425.111c-.131.023-.25.034-.358.034-.13 0-.242-.014-.338-.034a1.317 1.317 0 01-.24-.072.95.95 0 01-.2-.113l-1.062-1.092-3.039-3.041-1.1 1.053-3.07 3.072a.974.974 0 01-.2.111 1.274 1.274 0 01-.237.073c-.096.02-.209.033-.338.033-.108 0-.227-.009-.358-.031a2.7 2.7 0 01-.425-.114 3.748 3.748 0 01-.496-.217 5.228 5.228 0 01-.563-.343l6.803-6.727zm4.72.785 4.579 4.598 1.382 1.353a5.24 5.24 0 01-.564.344 3.73 3.73 0 01-.494.217 2.697 2.697 0 01-.426.111c-.13.023-.251.034-.36.034-.129 0-.241-.014-.337-.034a1.285 1.285 0 01-.385-.146c-.033-.02-.05-.036-.053-.04l-1.232-1.218-2.111-2.111-.334.334L12.79 9.8l1.896-1.897zm-5.966 4.12v2.529a2.128 2.128 0 01-.356-.035 2.765 2.765 0 01-.422-.116 3.708 3.708 0 01-.488-.214 5.217 5.217 0 01-.555-.34l1.82-1.825Z"/>},
};

function OsTile({logo, size = 28}: {logo?: string | null; size?: number}) {
  const mark = logo ? OS_MARKS[logo] : undefined;
  const glyph = Math.round(size * 0.61);
  if (!mark) return <span className="os-tile unknown" style={{width: size, height: size}}><Icon name="hosts" size={glyph - 2}/></span>;
  return <span className="os-tile" style={{color: mark.color, width: size, height: size}}><svg width={glyph} height={glyph} viewBox="0 0 24 24" fill="none" aria-hidden="true">{mark.path}</svg></span>;
}

function HostPicker({hosts, exclude}: {hosts: Host[]; exclude: string}) {
  const options = hosts.filter(host => host.id !== exclude);
  if (!options.length) return null;
  return <label className="host-picker">Choose another host
    <select value="" onChange={event => {
      const choice = options.find(host => host.id === event.target.value);
      if (choice) location.hash = hostHash(choice);
    }}>
      <option value="" disabled>Open host details…</option>
      {options.map(host => <option key={host.id} value={host.id}>{host.alias} · {availabilityLabels[hostStatus(host)]}{host.is_default ? ' · Default' : ''}</option>)}
    </select>
  </label>;
}

const heartbeatTime = new Intl.DateTimeFormat(undefined, {hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'});
function StatusCell({host, reason, live}: {host: Host; reason?: string; live?: boolean}) {
  const tone = reason ? '' : hostTone(host);
  const heartbeat = host.last_heartbeat_at;
  const stamp = Date.parse(heartbeat || '');
  const recent = live && stamp <= Date.now() && Date.now() - stamp < 300_000;
  const label = reason ? `Blocked via ${reason}` : statusLabel(host);
  return <div className="status-cell" title={`${label} · Last heartbeat: ${heartbeat ? formatDate(heartbeat) : 'Never'} · Last success: ${formatDate(host.last_success_at)} · Last check: ${formatDate(host.last_test_at)} · ${host.last_test_error_code || label}`}>
    <span className="status-line"><span className={`status-dot ${tone || 'idle-ring'}`}/><span className={`status-text ${tone || 'muted'}`}>{label}</span></span>
    <small>{host.availability === 'unreachable' && host.last_test_error_code ? host.last_test_error_code.replaceAll('-', ' ') + ' · ' : ''}{heartbeat ? <time dateTime={heartbeat}>{recent ? heartbeatTime.format(stamp) : relativeTime(heartbeat)}</time> : 'Never'}</small>
  </div>;
}

function MaskedValue({label = 'Details hidden', long = false}: {label?: string; long?: boolean}) {
  return <span className="host-mask" aria-label={label}>{long ? '••••••••••••••' : '••••••••'}</span>;
}

function EndpointCell({host, details = true}: {host: Host; details?: boolean}) {
  const publicAddress = host.address_scope === 'public';
  const flag = host.geo?.country_code ? [...host.geo.country_code.toUpperCase()].map(letter => String.fromCodePoint(127397 + letter.charCodeAt(0))).join('') : '';
  return <div className="endpoint-cell"><span className="address"><span className="address-icon">{details && publicAddress && flag ? flag : <Icon name={host.address_scope === 'lan' ? 'network' : host.address_scope === 'loopback' ? 'home' : publicAddress ? 'globe' : 'cloud'} size={12}/>}</span>{details ? <span className="mono">{host.username}@{host.hostname}:{host.port}</span> : <MaskedValue label="Endpoint hidden" long/>}</span><small>{[details && host.geo ? [host.geo.city, host.geo.country_code].filter(Boolean).join(', ') : scopeLabel(host.address_scope), host.proxy_jumps.length ? `via ${host.proxy_jumps.join(', ')}` : 'direct'].join(' · ')}</small></div>;
}

function TagCell({tags, onAdd}: {tags: string[]; onAdd: () => void}) {
  if (!tags.length) return <button className="tag-chip empty" onClick={onAdd}>Add tag</button>;
  return <span className="tag-cell">{tags.slice(0, 2).map(name => <span className="tag-chip" key={name}><span className={`tag-dot ${tagTone(name)}`}/>{name}</span>)}{tags.length > 2 && <span className="tag-chip more">+{tags.length - 2}</span>}</span>;
}


function toGiB(value: string, unit: string) {
  const number = Number(value);
  const scale = /^K/i.test(unit) ? 1 / 1024 / 1024 : /^M/i.test(unit) ? 1 / 1024 : /^G/i.test(unit) ? 1 : /^T/i.test(unit) ? 1024 : /^P/i.test(unit) ? 1024 * 1024 : NaN;
  return Number.isFinite(number) && Number.isFinite(scale) ? number * scale : undefined;
}
function parseMemory(value?: string | null): {label: string; percent: number; total: string} | undefined {
  const match = /Mem:\s*([\d.]+)\s*([KMGT]i?)\s+([\d.]+)\s*([KMGT]i?)/i.exec(value || '');
  if (!match) return undefined;
  const total = toGiB(match[1], match[2]), used = toGiB(match[3], match[4]);
  if (total === undefined || used === undefined || total <= 0) return undefined;
  const format = (number: number) => Number.isInteger(number) ? String(number) : number.toFixed(1);
  return {label: `${format(used)} / ${format(total)} GiB`, percent: Math.max(0, Math.min(100, Math.round(used / total * 100))), total: `${format(total)} GiB`};
}
function parseDisk(value?: string | null): {label: string; percent: number; total: string} | undefined {
  const match = /\s([\d.]+)\s*([KMGTP]i?B?)\s+([\d.]+)\s*([KMGTP]i?B?)\s+[\d.]+[KMGTP]i?B?\s+(\d{1,3})%\s+/.exec(value || '');
  if (!match) return undefined;
  const unit = `${match[2].replace(/B$/i, '')}B`;
  return {label: `${match[3]} / ${match[1]} ${unit}`, percent: Math.max(0, Math.min(100, Number(match[5]))), total: `${match[1]} ${unit}`};
}
function tagTone(name: string) {const TONES = ['rose', 'amber', 'blue', 'green'];let hash = 0;for (const character of name) hash = (hash * 31 + character.charCodeAt(0)) % 997;return TONES[hash % TONES.length];}
function credentialKind(kind?: string | null) {return kind === 'key' ? 'Key' : kind === 'password' ? 'Password' : kind === 'agent' ? 'SSH agent' : 'OpenSSH defaults';}
function scopeLabel(scope?: string) {return scope === 'public' ? 'Public' : scope === 'private' ? 'Private VPC' : scope === 'lan' ? 'LAN' : scope === 'loopback' ? 'This machine' : 'Unresolved';}
function LegacyCredential({host,credential,runtime,onRefresh}:{host:Host;credential?:Credential;runtime:RuntimeInfo;onRefresh:()=>Promise<void>}) {
  const [saved,setSaved]=useState<Credential>(),[error,setError]=useState<unknown>(),[busy,setBusy]=useState(false);
  const alive=useRef(true);useEffect(()=>()=>{alive.current=false;},[]);
  const close=()=>{location.hash='#/hosts';};
  const bind=async(value:Credential)=>{setBusy(true);setError(undefined);try{await api(`/hosts/${segment(host.id)}`,json('PATCH',{credential_id:value.id}));await onRefresh();if(alive.current)close();}catch(reason){setError(reason);}finally{setBusy(false);}};
  if(saved)return <Modal title={`Use ${saved.label} for ${host.alias}`} onClose={close}><p>The credential was saved. Confirm its binding to this host.</p><ErrorNotice error={error}/><div className="modal-footer"><Button onClick={close}>Close</Button><Button variant="primary" disabled={busy} onClick={()=>void bind(saved)}>{busy?'Binding…':'Retry binding'}</Button></div></Modal>;
  return <CredentialEditor credential={credential} runtime={runtime} initialKind="password" initialLabel={host.alias} saveLabel="Save and use" focusSecret onClose={close} onSaved={async value=>{setSaved(value);await bind(value);}}/>;
}

function HostEditor({host, duplicate, hosts, credentials, onClose, onSaved, onCreateCredential}: {host?: Host; duplicate: boolean; hosts: Host[]; credentials: Credential[]; onClose: () => void; onSaved: () => Promise<void>; onCreateCredential: Props['onCreateCredential']}) {
  const [alias,setAlias] = useState(duplicate ? `${host?.alias}-copy` : host?.alias || ''), [hostname,setHostname] = useState(host?.hostname || ''), [username,setUsername] = useState(host?.username || ''), [port,setPort] = useState(host?.port || 22), [credential,setCredential] = useState(host?.credential_id || ''), [jumps,setJumps] = useState(host?.proxy_jumps.join(', ') || ''), [tags,setTags] = useState(host?.tags.join(', ') || ''), [notes,setNotes] = useState(host?.notes || ''), [country,setCountry] = useState(host?.geo?.country_code || ''), [city,setCity] = useState(host?.geo?.city || ''), [error,setError] = useState<unknown>(), [busy,setBusy] = useState(false);
  const save = async (event: React.FormEvent) => {event.preventDefault();setBusy(true);setError(undefined);try {
    const payload: Record<string, unknown> = {alias, hostname, username, port, credential_id: credential || null, proxy_jumps: jumps.split(',').map(x => x.trim()).filter(Boolean), tags: tags.split(',').map(x => x.trim()).filter(Boolean), notes, geo: country ? {country_code: country.toUpperCase(),city: city || null} : null};
    if (host && !duplicate) {const original = {...host, geo: host.geo ? {country_code:host.geo.country_code,city:host.geo.city || null} : null};Object.keys(payload).forEach(key => {if (JSON.stringify(payload[key]) === JSON.stringify(original[key as keyof typeof original])) delete payload[key];});}
    await api(host && !duplicate ? `/hosts/${segment(host.id)}` : '/hosts', json(host && !duplicate ? 'PATCH' : 'POST',payload)); await onSaved();
  } catch(reason){setError(reason);}finally{setBusy(false);}};
  return <Modal title={host && !duplicate ? `Edit ${host.alias}` : duplicate ? 'Duplicate host' : 'Add host'} onClose={onClose}><form aria-describedby={error ? 'host-save-error' : undefined} onSubmit={event => void save(event)}><div id="host-save-error"><ErrorNotice error={error}/></div><div className="form-grid"><Field label="Alias"><input data-initial-focus required value={alias} onChange={e => setAlias(e.target.value)}/></Field><Field label="Hostname / IP"><input required value={hostname} onChange={e => setHostname(e.target.value)}/></Field><Field label="User"><input required value={username} onChange={e => setUsername(e.target.value)}/></Field><Field label="Port"><input required type="number" min={1} max={65535} value={port} onChange={e => setPort(Number(e.target.value))}/></Field><div className="wide"><Field label="Credential"><select value={credential} onChange={e => setCredential(e.target.value)}><option value="">Default SSH identity</option>{credentials.map(c => <option key={c.id} value={c.id}>{c.label} · {c.kind}</option>)}</select></Field>
    {!credentials.length && <p className="muted">No saved credentials yet. Keep the default SSH identity or add a key, password or agent. Save the host to bind it, then open its details and select Run check.</p>}
    <Button variant="ghost" onClick={() => onCreateCredential(c => setCredential(c.id))}><Icon name="plus"/>New credential</Button></div><div className="wide"><Field label="Jump hosts · comma separated"><input list="jump-aliases" value={jumps} onChange={e => setJumps(e.target.value)}/><datalist id="jump-aliases">{hosts.filter(h => h.id !== host?.id).map(h => <option key={h.id} value={h.alias}/>)}</datalist></Field><small>Managed hosts or aliases from your OpenSSH configuration.</small></div><div className="wide"><Field label="Tags · comma separated"><input value={tags} onChange={e => setTags(e.target.value)}/></Field></div><Field label="Country · two-letter code"><input maxLength={2} value={country} onChange={e => setCountry(e.target.value)}/></Field><Field label="City · optional"><input maxLength={120} value={city} onChange={e => setCity(e.target.value)} disabled={!country}/></Field><div className="wide"><Field label="Notes"><textarea value={notes} onChange={e => setNotes(e.target.value)}/></Field></div></div><div className="modal-footer"><Button onClick={onClose}>Cancel</Button><Button variant="primary" type="submit" disabled={busy}>{busy ? 'Saving…' : 'Save host'}</Button></div></form></Modal>;
}

function HostPreview({host, anchor, loading = false, failed = false}: {host: Host; anchor: DOMRect; loading?: boolean; failed?: boolean}) {
  const ref = useRef<HTMLDivElement>(null);
  const width = Math.min(360, window.innerWidth - 32);
  const left = Math.max(16, Math.min(anchor.left + 16, window.innerWidth - width - 16));
  // Measure the rendered card instead of guessing: a fixed estimate flips tall
  // previews hundreds of pixels away from their row.
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const height = element.offsetHeight, below = anchor.bottom + 8, above = anchor.top - height - 8;
    element.style.top = `${below + height <= window.innerHeight - 16 ? below : above >= 16 ? above : Math.max(16, window.innerHeight - height - 16)}px`;
  }, [anchor, host.facts, loading, failed]);
  const facts = host.facts, memory = parseMemory(facts?.memory), disk = parseDisk(facts?.disk);
  const load = Number((facts?.load || '').trim().split(/\s+/)[0]), cores = Number(facts?.cpu_cores);
  const loadPercent = facts?.load?.trim() && Number.isFinite(load) && Number.isFinite(cores) && cores > 0 ? Math.max(0, Math.min(100, Math.round(load / cores * 100))) : undefined;
  const tone = hostTone(host), status = statusLabel(host);
  const route = host.proxy_jumps.length ? `${host.proxy_jumps.length + 1} hops` : 'Direct';
  return <div ref={ref} className="host-preview" id="host-preview" role="tooltip" style={{left, top: anchor.bottom + 8}}>
    <header className="host-preview-head"><OsTile logo={facts?.os_logo} size={30}/><div className="host-preview-title"><strong>{host.alias}</strong><small className="mono">{host.username}@{host.hostname}:{host.port}</small></div><span className={`status-dot ${tone}`}/><span className="host-preview-state">{status}</span></header>
    <section className="preview-section"><h4 className="preview-section-title">Runtime</h4>
      <div className="preview-row"><span className="preview-label"><Icon name="clock" size={14}/>Last check</span><span className="preview-value">{relativeTime(host.last_test_at)}</span></div>
      <div className="preview-row"><span className="preview-label"><Icon name="arrow" size={14}/>Route</span><span className="preview-value">{route}</span></div>
      {(loading || loadPercent !== undefined) && <PreviewMeter label="CPU load" icon="cpu" loading={loading} value={loadPercent === undefined ? undefined : `${load.toFixed(2)} · ${loadPercent}%`} percent={loadPercent} note={`${loadPercent}% of ${cores} vCPU`}/>}
      {(loading || memory) && <PreviewMeter label="Memory" icon="memory" loading={loading} value={memory?.label} percent={memory?.percent} note={`${memory?.percent}% used`}/>}
      {(loading || disk) && <PreviewMeter label="Disk" icon="disk" loading={loading} value={disk?.label} percent={disk?.percent} note={`${disk?.percent}% used`}/>}
      {!loading && loadPercent === undefined && !memory && !disk && <div className="preview-row"><span className="preview-label"><Icon name="pulse" size={14}/>Telemetry</span><span className="preview-value muted">{failed ? 'Unavailable' : 'Not observed yet'}</span></div>}
    </section>
    <section className="preview-section"><h4 className="preview-section-title">Specs</h4>
      <div className="preview-row"><span className="preview-label"><Icon name="terminal" size={14}/>OS</span><PreviewValue label="OS" value={facts?.os_pretty} loading={loading}/></div>
      <div className="preview-row"><span className="preview-label"><Icon name="cpu" size={14}/>Arch</span><PreviewValue label="Arch" value={facts?.arch} loading={loading}/></div>
      <div className="preview-row"><span className="preview-label"><Icon name="cpu" size={14}/>CPU</span><PreviewValue label="CPU" value={facts?.cpu_cores ? `${facts.cpu_cores} vCPU` : undefined} loading={loading}/></div>
      <div className="preview-row"><span className="preview-label"><Icon name="memory" size={14}/>Memory</span><PreviewValue label="Memory capacity" value={memory?.total} loading={loading}/></div>
      <div className="preview-row"><span className="preview-label"><Icon name="globe" size={14}/>Hostname</span><span className="preview-value mono">{facts?.hostname || host.hostname}</span></div>
      <div className="preview-row"><span className="preview-label"><Icon name="key" size={14}/>Credential</span><span className="preview-value">{host.credential_label || 'Default SSH identity'}</span></div>
    </section>
    <footer className="host-preview-foot"><span className="preview-feedback" role="status">{loading ? <><span className="preview-spinner" aria-hidden="true"/>Refreshing</> : failed ? 'Refresh unavailable' : 'Quick preview'}</span><span>Click the host name for details</span></footer>
  </div>;
}

function PreviewValue({label, value, loading}: {label: string; value?: string | null; loading: boolean}) {
  return <span className="preview-value">{value || (loading ? <span className="preview-skeleton" aria-label={`Loading ${label}`}/> : '—')}</span>;
}
function PreviewMeter({label, icon, loading, value, percent, note}: {label: string; icon: string; loading: boolean; value?: string; percent?: number; note: string}) {
  const pending = loading && percent === undefined;
  return <div className="preview-row has-meter"><div className="preview-row-main"><span className="preview-label"><Icon name={icon} size={14}/>{label}</span><PreviewValue label={label} value={value} loading={loading}/></div><span className={`preview-meter${pending ? ' preview-skeleton' : ''}`}><span style={{width: `${percent || 0}%`}}/></span><span className="preview-meter-note">{pending ? <span className="preview-skeleton short" aria-hidden="true"/> : note}</span></div>;
}

function HostDetails({progress, failure, links, host, hosts, heartbeat, onClose, onRefresh, onEdit, onCheck, onObserve, onDiagnose, onFiles, onCopy, onTags, onDefault, onRemove, actionError, busy}: {progress: ReactNode; failure?: ReactNode; links: ReactNode; host: Host; hosts: Host[]; heartbeat?: ReactNode; credentials: Credential[]; onClose: () => void; onRefresh: () => Promise<void>; onEdit: () => void; onCheck: () => void; onObserve: () => void; onDiagnose: () => void; onFiles: () => void; onCopy: () => void; onTags: () => void; onDefault: () => void; onRemove: () => void; actionError?: unknown; busy: boolean}) {
  const {data: workspace,error: workspaceError,reload} = useResource<Workspace>(`/hosts/${segment(host.id)}/workspace`), {data: route,error: routeError,reload:reloadRoute} = useResource<HostRoute>(`/hosts/${segment(host.id)}/route`);
  const [notes,setNotes] = useState(host.notes), [error,setError] = useState<unknown>(), [saving,setSaving] = useState(false), [binding,setBinding] = useDialogState('host-skills',false), [bindingPlugins,setBindingPlugins] = useDialogState('host-plugins',false), [addingPath,setAddingPath] = useState(false), [pathLabel,setPathLabel] = useState(''), [pathValue,setPathValue] = useState('');
  const [serviceRun,setServiceRun] = useState<{pluginKey: string; operation: string; loading: boolean; response?: PluginViewResponse; error?: unknown} | null>(null);
  const serviceController = useRef<AbortController | null>(null);
  useEffect(() => () => {serviceController.current?.abort();}, []);
  const invokeService = (plugin: PluginSummary, operationId: string) => {
    serviceController.current?.abort();
    const controller = new AbortController();
    serviceController.current = controller;
    setServiceRun({pluginKey: plugin.plugin_key, operation: operationId, loading: true});
    api<PluginViewResponse>(`/hosts/${segment(host.id)}/plugins/${segment(plugin.plugin_key)}/invoke`, {...json('POST', {operation: operationId, params: {}}), signal: controller.signal})
      .then(response => {if (!controller.signal.aborted) setServiceRun({pluginKey: plugin.plugin_key, operation: operationId, loading: false, response});})
      .catch(reason => {if (!controller.signal.aborted) setServiceRun({pluginKey: plugin.plugin_key, operation: operationId, loading: false, error: reason});});
  };
  const servicePlugins = (workspace?.plugins || []).filter(plugin => !plugin.capabilities.every(c => c === 'file.previewer'));
  const ref = useRef<HTMLElement>(null), close = useRef(onClose); close.current = onClose;
  useEffect(() => {const previous = document.activeElement as HTMLElement | null;ref.current?.focus();const key = (e: KeyboardEvent) => {if (e.key === 'Escape' && !document.querySelector('.modal-backdrop')) close.current(); if (e.key === 'Tab' && !document.querySelector('.modal-backdrop')) {const nodes = [...ref.current!.querySelectorAll<HTMLElement>('button:not([disabled]),a[href],input,textarea,select')];const first=nodes[0],last=nodes.at(-1);if(e.shiftKey&&(document.activeElement===first||document.activeElement===ref.current)){e.preventDefault();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}}};document.addEventListener('keydown',key);return () => {document.removeEventListener('keydown',key);previous?.isConnected&&previous.focus();};}, []);
  const observedRevision=useRef(host.updated_at);
  useEffect(() => {if(observedRevision.current!==host.updated_at){observedRevision.current=host.updated_at;setNotes(host.notes);reload();reloadRoute();}}, [host.updated_at,reload,reloadRoute,host.notes]);
  const perform = async (task: () => Promise<unknown>) => {setSaving(true);setError(undefined);try {await task();reload();await onRefresh();}catch(reason){setError(reason);}finally{setSaving(false);}};
  const index = hosts.findIndex(value => value.id === host.id), jump = host.proxy_jumps[host.proxy_jumps.length - 1];
  const step = (delta: number) => {if (hosts.length < 2) return;const next = hosts[(index + delta + hosts.length) % hosts.length];location.hash = `#/hosts/${segment(next.alias)}`;};
  const hops = route?.hops || [];
  const routeLabels = useMemo(() => new Map(hosts.map(item => [item.alias, availabilityLabels[hostStatus(item)]])), [hosts]);
  const memory = parseMemory(host.facts?.memory), disk = parseDisk(host.facts?.disk);
  const systemRows: {label: string; value: string; icon: string; mono?: boolean; meter?: {percent: number; note: string}}[] = [
    {label: 'Kernel', value: host.facts?.kernel || '—', icon: 'terminal', mono: true},
    {label: 'CPU', value: [host.facts?.cpu_cores ? `${host.facts.cpu_cores} vCPU` : '', host.facts?.cpu_model || ''].filter(Boolean).join(' · ') || '—', icon: 'cpu'},
    {label: 'Memory', value: memory?.label || host.facts?.memory || '—', icon: 'memory', meter: memory ? {percent: memory.percent, note: `${memory.percent}% used`} : undefined},
    {label: 'Disk', value: disk?.label || host.facts?.disk || '—', icon: 'disk', meter: disk ? {percent: disk.percent, note: `${disk.percent}% used`} : undefined},
    {label: 'Uptime', value: host.facts?.uptime || '—', icon: 'clock'},
    {label: 'Load', value: host.facts?.load || '—', icon: 'pulse', mono: true},
  ];
  return <><div className="drawer-scrim" onMouseDown={onClose} aria-hidden="true"/><aside className="host-drawer" role="dialog" aria-modal="true" aria-label={`Host details ${host.alias}`} ref={ref} tabIndex={-1}>
    <header className="drawer-topbar">
      <nav className="breadcrumb" aria-label="Breadcrumb"><a href="#/hosts">Hosts</a><span aria-hidden="true">/</span>{jump && <><a href={`#/hosts/${segment(jump)}`}>{jump}</a><span aria-hidden="true">/</span></>}<span className="current">{host.alias}</span></nav>
      <span className="drawer-count">{index + 1} of {hosts.length}</span>
      <Button variant="ghost" aria-label="Previous host" disabled={hosts.length < 2} onClick={() => step(-1)}><Icon name="prev"/></Button>
      <Button variant="ghost" aria-label="Next host" disabled={hosts.length < 2} onClick={() => step(1)}><Icon name="arrow"/></Button>
      <span className="drawer-divider" aria-hidden="true"/>
      <Button variant="ghost" aria-label="Close host details" onClick={onClose}><Icon name="close"/></Button>
    </header>
    <div className="drawer-body">
      {progress}
      <ErrorNotice error={error || actionError || workspaceError || routeError}/>
      <section className="identity drawer-card drawer-hero">
        <div className="identity-head"><OsTile logo={host.facts?.os_logo} size={44}/><div><h2>{host.alias}</h2><p className="identity-status"><span className={`status-dot ${hostTone(host)}`}/><strong>{statusLabel(host)}</strong>{host.last_test_at && <span className="muted"> · checked {relativeTime(host.last_test_at)}</span>}</p></div></div>
        {!host.last_test_at && <div className="notice">
          {host.credential_id ? 'Identity selected. ' : <>Use the default SSH identity or <button className="link-button" onClick={onEdit}>choose a credential</button> in Edit. </>}
          Run check signs in to {host.alias} over SSH. Only continue if authorized.
        </div>}
        {failure || (host.last_test_status === 'failed' && <CheckFailure code={host.last_test_error_code}>
          <HostPicker hosts={hosts} exclude={host.id}/>
        </CheckFailure>)}
        <p className="muted">Last success · {host.last_success_at ? formatDate(host.last_success_at) : 'Never'}. Checks sign in over SSH. The local audit log records the alias and result. Credentials stay in the local vault.</p>
        <div className="identity-chips">{host.tags.map(name => <span className="tag-chip" key={name}><span className={`tag-dot ${tagTone(name)}`}/>{name}</span>)}{host.facts?.os_pretty && <span className="info-chip">{host.facts.os_pretty}{host.facts.arch ? ` · ${host.facts.arch}` : ''}</span>}<span className="info-chip">{scopeLabel(host.address_scope)}</span><button className="tag-chip empty" onClick={onTags}>+ Tag</button></div>
        {typeof host.is_default === 'boolean' && <div className="execution-default">
          <span>{host.is_default ? 'Default execution host' : `Default host · ${hosts.find(item => item.is_default)?.alias || 'None'}`}</span>
          <button className="link-button" disabled={busy} onClick={onDefault}>{host.is_default ? 'Clear default' : 'Set as default'}</button>
        </div>}
        <div className="identity-actions"><Button variant="primary" onClick={onFiles}><Icon name="folder"/>Browse files</Button><Button onClick={onCheck} disabled={busy}><Icon name="check"/>Run check</Button><Button onClick={onCopy}><Icon name="terminal"/>Copy SSH</Button>{links}<Button onClick={onEdit}><Icon name="edit"/>Edit</Button><Button variant="ghost" onClick={onRemove} disabled={busy}>Remove host…</Button></div>
      </section>
      <section className="drawer-card"><h3 className="section-heading"><Icon name="arrow" size={14}/>Route</h3>
        <div className="route-box">
          <div className="route-flow">
            <span className="route-node"><Icon name="terminal" size={16}/><span><strong>This device</strong><small>OpenSSH client</small></span></span>
            <span className="route-line" aria-hidden="true"/>
            {hops.length ? hops.map((hop, position) => <Fragment key={`${hop.alias}-${position}`}><span className={`route-node${position === hops.length - 1 ? ' current' : ''}`}>{position < hops.length - 1 ? <span className="route-logo"><Icon name="hosts" size={14}/></span> : <Icon name="hosts" size={14}/>}<span><strong>{hop.alias}</strong><small>{hop.external ? 'external alias' : routeLabels.get(hop.alias) || 'Unknown'}</small></span></span>{position < hops.length - 1 && <span className="route-line" aria-hidden="true"/>}</Fragment>) : <span className="route-node current"><Icon name="hosts" size={14}/><span><strong>{host.alias}</strong><small>{statusLabel(host)}</small></span></span>}
          </div>
          <p className="route-hint">{hops.length > 1 ? `${hops.length - 1} jump${hops.length > 2 ? 's' : ''} via ProxyJump.` : 'Direct connection. No ProxyJump hops are configured.'}</p>
          <button className="route-action" onClick={onEdit}>Edit jump hosts</button>
        </div>
      </section>
      <section className="drawer-card"><h3 className="section-heading"><Icon name="terminal" size={14}/>Connection</h3>
        <dl className="detail-rows">
          <dt><Icon name="globe" size={14}/>Endpoint</dt><dd><span className="mono">{host.username}@{host.hostname}:{host.port}</span><span className="info-chip">{scopeLabel(host.address_scope)}</span></dd>
          <dt><Icon name="arrow" size={14}/>Jump via</dt><dd>{host.proxy_jumps.length ? host.proxy_jumps.join(' → ') : <span className="muted">Direct</span>}</dd>
          <dt><Icon name="key" size={14}/>Credential</dt><dd>{host.credential_id ? <a href={`#/credentials/${segment(host.credential_id)}`}>{host.credential_label || 'Saved credential'}</a> : 'Default SSH identity'}<small>{credentialKind(host.credential_kind)}</small></dd>
          <dt><Icon name="lock" size={14}/>Host key</dt><dd>{host.host_key?.state || 'unknown'}{host.host_key?.fingerprint && <small className="mono">{host.host_key.fingerprint}</small>}</dd>
          <dt><Icon name="clock" size={14}/>Last heartbeat</dt>
          <dd>{host.last_heartbeat_at ? <time dateTime={host.last_heartbeat_at}>{formatDate(host.last_heartbeat_at)}</time> : 'Never'}
            <small>Last successful connection. Status expires after 5 minutes. Run a check to refresh.</small>
          </dd>
          {heartbeat}
        </dl>
        <div className="terminal-bar"><code>$ hoploom connect {host.alias}</code><Button variant="ghost" aria-label="Copy connect command" onClick={onCopy}><Icon name="copy" size={14}/></Button></div>
      </section>
      <section className="drawer-card"><div className="section-head"><h3 className="section-heading"><Icon name="cpu" size={14}/>System</h3><span className="section-note"><SnapshotStatus at={host.facts?.observed_at}/> · {host.facts && <><button className="link-button" onClick={onObserve} disabled={busy}>Collect host info</button> · </>}<button className="link-button" onClick={onDiagnose} disabled={busy}>Diagnose again</button></span></div>
        {host.facts ? <div className="system-list">{systemRows.map(row => <div className={`system-row${row.meter ? ' has-meter' : ''}`} key={row.label}><div className="system-row-main"><span className="system-label"><Icon name={row.icon} size={14}/>{row.label}</span><span className={`system-value${row.mono ? ' mono' : ''}`}>{row.value}</span></div>{row.meter && <><span className="segmented-meter" aria-hidden="true"><span style={{width: `${row.meter.percent}%`}}/></span><span className="system-meter-note">{row.meter.note}</span></>}</div>)}</div> : <div className="system-empty"><p>Collect host info to save OS, kernel, CPU, memory, disk and uptime. Connection checks do not collect system info.</p><Button onClick={onObserve} disabled={busy}>Collect host info</Button></div>}
      </section>
      <section className="drawer-card"><div className="section-head"><h3 className="section-heading"><Icon name="folder" size={14}/>Saved directories{workspace?.paths.length ? ` · ${workspace.paths.length}` : ''}</h3><Button variant="ghost" onClick={() => setAddingPath(!addingPath)}><Icon name="plus" size={13}/>Add</Button></div>
        <div className="dir-list">{workspace?.paths.map(path => <div className="dir-row" key={path.id}><div><strong>{path.label}</strong><small className="mono">{path.path}</small></div><div className="dir-actions"><a href={`#/files/${segment(host.id)}?path=${segment(path.path)}`}>Open</a><Button variant="ghost" aria-label={`Delete saved directory ${path.label}`} disabled={saving} onClick={() => void perform(() => api(`/hosts/${segment(host.id)}/paths/${segment(path.id)}`,json('DELETE')))}><Icon name="close" size={13}/></Button></div></div>)}{!workspace?.paths.length && <p className="muted">No saved directories yet.</p>}</div>
        {addingPath && <div className="dir-form"><Field label="Directory label"><input value={pathLabel} onChange={e=>setPathLabel(e.target.value)}/></Field><Field label="Remote path"><input value={pathValue} onChange={e=>setPathValue(e.target.value)}/></Field><Button disabled={saving||!pathLabel||!pathValue} onClick={()=>void perform(async()=>{await api(`/hosts/${segment(host.id)}/paths`,json('POST',{label:pathLabel,path:pathValue}));setAddingPath(false);setPathLabel('');setPathValue('');})}>Save directory</Button></div>}
      </section>
      <section className="drawer-card host-services-card"><div className="section-head"><h3 className="section-heading"><Icon name="plugins" size={14}/>Services{servicePlugins.length ? ` · ${servicePlugins.length}` : ''}</h3><Button variant="ghost" onClick={() => setBindingPlugins(true)}>Manage</Button></div>
        {servicePlugins.length ? <div className="host-services-list">{servicePlugins.map(plugin => <div className="host-service-row" key={plugin.id}>
          <div className="host-service-info"><strong>{plugin.name}</strong><small className="mono muted">{plugin.plugin_key}</small></div>
          <div className="actions">{plugin.operations.map(op => <Button key={op.id} disabled={saving || serviceRun?.loading || plugin.status !== 'ready'} onClick={() => invokeService(plugin, op.id)}>{op.title}</Button>)}</div>
        </div>)}</div> : <p className="muted">No service plugins attached. Attach GPU, Docker, Slurm, systemd, or Web UI tunnel plugins to run explicit checks here.</p>}
        {serviceRun && <div className="host-service-output">
          <div className="plugin-block-head">
            <span className="mono muted">{serviceRun.pluginKey} · {serviceRun.operation}</span>
            <div className="actions">
              {serviceRun.loading ? <Button variant="ghost" onClick={() => {serviceController.current?.abort(); setServiceRun(null);}}>Cancel</Button> : <Button variant="ghost" onClick={() => setServiceRun(null)}>Dismiss</Button>}
            </div>
          </div>
          <ErrorNotice error={serviceRun.error}/>
          {serviceRun.loading && <p className="muted" role="status">Running service operation…</p>}
          {!serviceRun.loading && serviceRun.response && <Suspense fallback={<p className="muted">Rendering output…</p>}><PluginBlockRenderer blocks={serviceRun.response.blocks}/></Suspense>}
        </div>}
      </section>
      <div className="notes-skills">
        <section className="notes-column drawer-card"><h3 className="section-heading"><Icon name="edit" size={14}/>Notes</h3><Field label="Host notes"><textarea value={notes} onChange={e=>setNotes(e.target.value)}/></Field><div className="notes-actions"><Button disabled={saving||notes===host.notes} onClick={()=>void perform(()=>api(`/hosts/${segment(host.id)}/notes`,json('PUT',{mode:'set',text:notes})))}>Save notes</Button><Button disabled={saving||!host.notes} onClick={()=>void perform(async()=>{await api(`/hosts/${segment(host.id)}/notes`,json('PUT',{mode:'clear',text:''}));setNotes('');})}>Clear</Button></div></section>
        <section className="skills-column drawer-card"><div className="section-head"><h3 className="section-heading"><Icon name="skills" size={14}/>Skills{workspace?.skills.length ? ` · ${workspace.skills.length}` : ''}</h3><Button variant="ghost" onClick={()=>setBinding(true)}>Attach</Button></div><div className="skill-badges">{workspace?.skills.map(skill=><span className="skill-badge" key={skill.id}><span className="status-dot ok"/>{skill.name}</span>)}{!workspace?.skills.length && <p className="muted">No skills attached.</p>}</div></section>
      </div>
    </div>
    {binding&&<SkillPicker host={host} current={workspace?.skills || []} onClose={()=>setBinding(false)} onSaved={async()=>{reload();setBinding(false);}}/>}
    {bindingPlugins&&<PluginPicker host={host} current={workspace?.plugins || []} onClose={()=>setBindingPlugins(false)} onSaved={async()=>{reload();setBindingPlugins(false);}}/>}
  </aside></>;
}

function PluginPicker({host,current,onClose,onSaved}:{host:Host;current:PluginSummary[];onClose:()=>void;onSaved:()=>Promise<void>}) {
  const {data:plugins,error:loadError}=useResource<PluginSummary[]>('/plugins');
  const eligible=(plugins||[]).filter(plugin=>!plugin.capabilities.every(c=>c==='file.previewer'));
  const [ids,setIds]=useState(new Set(current.map(p=>p.id))),[error,setError]=useState<unknown>(),[busy,setBusy]=useState(false);
  return <Modal title={`Services for ${host.alias}`} onClose={onClose}><ErrorNotice error={error||loadError}/><div className="checklist">{eligible.map(plugin=><label key={plugin.id}><input type="checkbox" checked={ids.has(plugin.id)} onChange={e=>setIds(previous=>{const next=new Set(previous);e.target.checked?next.add(plugin.id):next.delete(plugin.id);return next;})}/><span><strong>{plugin.name}</strong> <span className="mono muted">{plugin.plugin_key}</span></span></label>)}</div><p className="muted">Attaching a service plugin adds its buttons to this host without contacting the server.</p><div className="modal-footer"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={busy} onClick={()=>{setBusy(true);void api(`/hosts/${segment(host.id)}/plugins`,json('PUT',{plugin_ids:[...ids]})).then(onSaved).catch(setError).finally(()=>setBusy(false));}}>Save bindings</Button></div></Modal>;
}

function SkillPicker({host,current,onClose,onSaved}:{host:Host;current:Skill[];onClose:()=>void;onSaved:()=>Promise<void>}) {
  const {data:skills,error:loadError}=useResource<Skill[]>('/skills');const [ids,setIds]=useState(new Set(current.map(s=>s.id))),[error,setError]=useState<unknown>(),[busy,setBusy]=useState(false);
  return <Modal title={`Skills for ${host.alias}`} onClose={onClose}><ErrorNotice error={error||loadError}/><div className="checklist">{skills?.map(skill=><label key={skill.id}><input type="checkbox" checked={ids.has(skill.id)} onChange={e=>setIds(previous=>{const next=new Set(previous);e.target.checked?next.add(skill.id):next.delete(skill.id);return next;})}/>{skill.name} <span className="muted">{skill.status}</span></label>)}</div><p className="muted">Bindings route agent metadata. They do not install or run anything.</p><div className="modal-footer"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={busy} onClick={()=>{setBusy(true);void api(`/hosts/${segment(host.id)}/skills`,json('PUT',{skill_ids:[...ids]})).then(onSaved).catch(setError).finally(()=>setBusy(false));}}>Save bindings</Button></div></Modal>;
}
