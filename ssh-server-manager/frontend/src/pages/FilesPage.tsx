import {lazy, Suspense, useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent, type PointerEvent as ReactPointerEvent} from 'react';
import {api, ApiError, json, segment} from '../api';
import {useDialogState, usePreference} from '../hooks';
import type {Credential, DirectoryEnrichment, DirectoryEnrichmentEntry, DirectoryEntry, DirectoryListing, FilePreviewMatch, Host, PluginResolution, PluginViewResponse, RuntimeInfo, SavedPath} from '../types';
import {enqueueDownload, enqueueUpload, filenameValid, joinRemote, onUploaded, useDownloading} from '../transfers';
import {Badge, Button, EmptyState, ErrorNotice, Icon, Modal, cycleDialogFocus, formatBytes as bytes, relativeDate} from '../ui';
import {clearConnectionIdentities, connectionIdentities, FolderCache} from './folderCache';
import './files.css';

const PluginBlockRenderer = lazy(() => import('../components/PluginBlockRenderer'));

type Props = {hosts: Host[]; credentials?: Credential[]; runtime: RuntimeInfo; initialHostId?: string; initialPath?: string};
const noCredentials: Credential[] = [];
type SortKey = 'name' | 'size' | 'modified' | 'permissions' | 'owner';
type FileTab = {
  id: string; hostId: string; path?: string; filter: string; query: string;
  history: (string | undefined)[]; refresh: number; listing?: DirectoryListing;
  loading: boolean; error?: unknown; selected?: string;
  // True while only the optional precise-metadata request is outstanding; the
  // table is already painted from the SFTP listing.
  enriching?: boolean;
  identity?: string;
};
type UploadDestination = Readonly<{hostId: string; alias: string; directory: string}>;
type PathEditor = {hostId: string; alias: string; saved?: SavedPath; label: string; path: string; notes: string; error?: unknown};
type FilePreviewState = {
  hostId: string; path: string; name: string; size: number;
  pluginKey?: string; operation?: string; offset?: number; maxBytes?: number;
  loading: boolean; response?: PluginViewResponse; matches: FilePreviewMatch[]; error?: unknown;
};

let nextTab = 0;
function newTab(hostId: string, path?: string): FileTab {
  return {id: `files-${++nextTab}`, hostId, path, filter: '', query: '', history: [], refresh: 0, loading: true};
}
const hostApi = (hostId: string) => `/hosts/${segment(hostId)}`;
const listingTimeoutMs = 45_000;
const isAbort = (error: unknown) => (error instanceof Error || error instanceof DOMException) && error.name === 'AbortError';
function modified(entry: DirectoryEntry) {
  return entry.modified_at && Number.isFinite(Date.parse(entry.modified_at))
    ? relativeDate(entry.modified_at) : entry.modified || '—';
}
function owner(entry: DirectoryEntry) {return entry.owner || (entry.uid != null ? String(entry.uid) : '—');}
function breadcrumb(path: string) {
  const absolute = path.startsWith('/');
  const parts = path.split('/').filter(Boolean);
  const crumbs = absolute ? [{label: '/', path: '/'}] : [];
  parts.forEach((label, index) => crumbs.push({label, path: `${absolute ? '/' : ''}${parts.slice(0, index + 1).join('/')}`}));
  return crumbs.length ? crumbs : [{label: 'Home', path}];
}

// Revisiting a folder paints from here before the network is asked again. It
// holds no secrets — only names, sizes and modes the server already sent — and
// it is scoped per host so a host switch never shows another server's files.
const folderCache = new FolderCache();
// Uploads also invalidate when the Files page is unmounted.
onUploaded((hostId, directory) => folderCache.invalidate(hostId, directory));
/** Drop every cached folder; used when the session ends or a test starts. */
export function clearFolderCache() {folderCache.clear(); clearConnectionIdentities();}
// Folder names outlive the component but must not outlive the session that was
// allowed to read them.
if (typeof window !== 'undefined') window.addEventListener('ssm-session-expired', clearFolderCache);
// One entry's precise metadata, applied only when it still describes the entry
// on screen. The server already refused a probe that disagreed with SFTP; this
// second check also drops an answer that arrives after the folder was replaced.
function mergeEntry(entry: DirectoryEntry, extra?: DirectoryEnrichmentEntry): DirectoryEntry {
  if (!extra) return entry;
  const next = {...entry};
  for (const key of ['uid', 'gid', 'modified_at', 'link_target', 'owner', 'group'] as const) {
    if (extra[key] != null) next[key] = extra[key] as never;
  }
  return next;
}
const enrichable = (entry: DirectoryEntry) => ({
  name: entry.name, type: entry.type, size: entry.size, uid: entry.uid ?? null, gid: entry.gid ?? null,
});

export default function FilesPage({hosts, credentials = noCredentials, runtime, initialHostId, initialPath}: Props) {
  // Set once when this UI process cannot render its managed SSH config; every
  // host action fails identically, so it is explained once instead of per folder.
  const configProblem = runtime.config_problem || undefined;
  const initialHost = hosts.find(host => host.id === initialHostId) || hosts[0];
  const [tabs, setTabs] = useState<FileTab[]>(() => initialHost ? [newTab(initialHost.id, initialPath)] : []);
  const [activeId, setActiveId] = useState(() => tabs[0]?.id || '');
  const [paths, setPaths] = useState<Record<string, SavedPath[]>>({});
  const [pathsError, setPathsError] = useState<unknown>();
  const [pathsRefresh, setPathsRefresh] = useState(0);
  const [sort, setSort] = useState<{key: SortKey; descending: boolean}>({key: 'name', descending: false});
  const [showHidden, setShowHidden] = useState(false);
  const [visibleCount, setVisibleCount] = useState(250);
  const [showSaved, setShowSaved] = useState<boolean | null>(() => window.matchMedia?.('(max-width: 1180px)').matches ? false : null);
  const [compact, setCompact] = useState(() => window.matchMedia?.('(max-width: 1180px)').matches || false);
  const [focus, setFocus] = useState(false);
  const [panels, setPanels] = useState({sidebar: true, tabs: true});
  const [switcher, setSwitcher] = useDialogState<'switch' | 'new' | null>('files-switcher', null);
  const [hostSearch, setHostSearch] = useState('');
  const [pathEdit, setPathEdit] = useState(false);
  const [pathInput, setPathInput] = useState('');
  const [editor, setEditor] = useDialogState<PathEditor | null>('files-path', null);
  const [deletePath, setDeletePath] = useDialogState<{hostId: string; alias: string; saved: SavedPath; error?: unknown} | null>('files-delete-path', null);
  const [pathBusy, setPathBusy] = useState(false);
  const [transferError, setTransferError] = useState<unknown>();
  const [message, setMessage] = useState('');
  const [preview, setPreview] = useState<FilePreviewState | null>(null);
  const [previewWidth, setPreviewWidth] = usePreference<number>('files-preview-width', 560);
  const [previewExpanded, setPreviewExpanded] = useState(false);
  const [showPreviewDetails, setShowPreviewDetails] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);
  const previewController = useRef<AbortController | null>(null);
  const previewSequence = useRef(0);
  const drawer = useRef<HTMLElement>(null);
  const previewButtons = useRef(new Map<string, HTMLButtonElement>());
  const fileInput = useRef<HTMLInputElement>(null);
  const uploadDestination = useRef<UploadDestination | null>(null);
  const downloading = useDownloading();
  const pathField = useRef<HTMLInputElement>(null);
  const mounted = useRef(true);
  const requestSequence = useRef(0);
  const listingRequest = useRef<{key: string; cancel: () => void} | null>(null);
  const tabsRef = useRef(tabs);
  tabsRef.current = tabs;
  const activeTab = tabs.find(tab => tab.id === activeId);
  const host = hosts.find(value => value.id === activeTab?.hostId);
  const identities = useMemo(() => connectionIdentities(hosts, credentials), [hosts, credentials]);
  const identity = host ? identities.get(host.id) : undefined;
  const listing = activeTab?.identity === identity ? activeTab?.listing : undefined;
  const currentPath = listing?.path || activeTab?.path || '';
  const context = `${activeId}|${activeTab?.hostId}|${identity}|${activeTab?.path}|${activeTab?.filter}|${activeTab?.refresh}`;
  const contextRef = useRef(context);
  contextRef.current = context;
  const maxBytes = runtime.capabilities.max_web_transfer_bytes;
  const transfersAvailable = Number.isFinite(maxBytes) && maxBytes > 0;
  const savedVisible = !focus && (showSaved ?? !compact);
  const selected = listing?.entries.find(entry => entry.path === activeTab?.selected);
  const updateTab = (id: string, change: Partial<FileTab>) => setTabs(previous => previous.map(tab => tab.id === id ? {...tab, ...change} : tab));

  useEffect(() => {mounted.current = true; return () => {mounted.current = false; previewController.current?.abort();};}, []);
  const closePreview = () => {
    previewSequence.current++;
    previewController.current?.abort();
    previewController.current = null;
    setPreview(null);
    setPreviewExpanded(false);
    setShowPreviewDetails(false);
  };
  useEffect(() => {
    const changed = folderCache.reconcile(identities);
    if (changed.size) setTabs(previous => previous.map(tab => changed.has(tab.hostId) ? {...tab, listing: undefined, selected: undefined, error: undefined, loading: true, enriching: false} : tab));
  }, [identities]);
  useEffect(() => {closePreview();}, [activeId, activeTab?.hostId, identity, activeTab?.path]);
  // An explicit preview should be reachable even when the list fills a phone screen.
  useEffect(() => {
    if (!preview?.path) return;
    drawer.current?.focus({preventScroll: true});
    drawer.current?.scrollIntoView?.({block: 'nearest'});
  }, [preview?.path]);
  function dismissPreview() {
    const target = preview && previewButtons.current.get(preview.path);
    closePreview();
    (target || document.getElementById('files-content'))?.focus();
  }
  function restoreSplitView() {
    setPreviewExpanded(false);
    drawer.current?.querySelector<HTMLButtonElement>('[data-expand-preview]')?.focus();
  }
  useEffect(() => {
    if (!preview) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || document.querySelector('.modal-backdrop')) return;
      if (previewExpanded && drawer.current) cycleDialogFocus(drawer.current, event);
      if (event.key !== 'Escape' || event.repeat) return;
      const target = event.target;
      if (target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement) return;
      if (target instanceof HTMLInputElement && (!drawer.current?.contains(target) || target.value)) return;
      event.preventDefault();
      if (previewExpanded) restoreSplitView();
      else dismissPreview();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [preview, previewExpanded]);

  function startResizePreview(event: ReactPointerEvent<HTMLDivElement>) {
    if (previewExpanded) return;
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = previewWidth;
    const maxWidth = Math.min(960, Math.max(460, Math.floor(window.innerWidth * 0.72)));
    const onMove = (moveEvent: PointerEvent) => {
      const next = Math.max(360, Math.min(maxWidth, Math.round(startWidth + (startX - moveEvent.clientX))));
      setPreviewWidth(next);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  function openPreview(entry: DirectoryEntry, options: {pluginKey?: string; operation?: string; offset?: number; maxBytes?: number; refresh?: boolean; keepMatches?: FilePreviewMatch[]} = {}) {
    if (!host || entry.type !== 'file') return;
    if (entry.path !== preview?.path) {
      setCopiedPath(false);
      setShowPreviewDetails(false);
    }
    const hostId = host.id;
    previewController.current?.abort();
    const controller = new AbortController();
    previewController.current = controller;
    const seq = ++previewSequence.current;
    const existingMatches = options.keepMatches || (preview?.path === entry.path ? preview.matches : []);
    setPreview({
      hostId, path: entry.path, name: entry.name, size: entry.size,
      pluginKey: options.pluginKey, operation: options.operation,
      offset: options.offset, maxBytes: options.maxBytes,
      loading: true, matches: existingMatches,
      // A refresh can reuse the hidden viewer's controls for this exact read.
      // A different file, range or plugin must mount a fresh viewer.
      response: options.refresh && preview?.path === entry.path ? preview.response : undefined,
    });
    const body: Record<string, unknown> = {path: entry.path};
    if (options.pluginKey) body.plugin_key = options.pluginKey;
    if (options.operation) body.operation = options.operation;
    if (options.offset !== undefined) body.offset = options.offset;
    if (options.maxBytes !== undefined) body.max_bytes = options.maxBytes;
    api<PluginViewResponse>(`${hostApi(hostId)}/files/preview`, {...json('POST', body), signal: controller.signal})
      .then(response => {
        if (!mounted.current || controller.signal.aborted || seq !== previewSequence.current) return;
        setPreview(previous => previous && previous.path === entry.path ? {
          ...previous,
          loading: false,
          response,
          pluginKey: response.plugin_key,
          operation: response.operation,
          offset: response.offset ?? 0,
          error: undefined,
        } : previous);
      })
      .catch(error => {
        if (!mounted.current || seq !== previewSequence.current) return;
        if (isAbort(error)) return;
        setPreview(previous => previous && previous.path === entry.path ? {...previous, loading: false, error, response: undefined} : previous);
      });
    if (!existingMatches.length) {
      api<PluginResolution>('/plugins/resolve', {...json('POST', {filename: entry.name, size_bytes: entry.size}), signal: controller.signal})
        .then(resolution => {
          if (!mounted.current || controller.signal.aborted || seq !== previewSequence.current) return;
          setPreview(previous => previous && previous.path === entry.path ? {...previous, matches: resolution.file_matches || []} : previous);
        })
        .catch(() => { /* optional plugin switcher metadata */ });
    }
  }
  // Transfers outlive this page. When an upload lands in a folder a tab shows,
  // that tab revalidates; other tabs revalidate whenever they are opened.
  useEffect(() => onUploaded((hostId, directory) => setTabs(previous => previous.map(tab => tab.hostId === hostId && (tab.listing?.path || tab.path) === directory ? {...tab, refresh: tab.refresh + 1} : tab))), []);
  useEffect(() => {
    const query = window.matchMedia?.('(max-width: 1180px)');
    if (!query) return;
    const changed = () => setCompact(query.matches);
    query.addEventListener('change', changed); return () => query.removeEventListener('change', changed);
  }, []);
  useEffect(() => {
    if (!tabs.length && hosts.length) {const tab = newTab(initialHost?.id || hosts[0].id, initialPath); setTabs([tab]); setActiveId(tab.id);}
  }, [hosts, initialHost, initialPath, tabs.length]);
  useEffect(() => {
    if (!initialHostId || !hosts.some(value => value.id === initialHostId)) return;
    const existing = tabsRef.current.find(tab => tab.hostId === initialHostId);
    if (existing) {
      setActiveId(existing.id);
      if (initialPath !== undefined && existing.path !== initialPath) updateTab(existing.id, {path: initialPath, history: [...existing.history, existing.path], listing: undefined, filter: '', query: '', error: undefined, selected: undefined});
      return;
    }
    const tab = newTab(initialHostId, initialPath); setTabs(previous => [...previous, tab]); setActiveId(tab.id);
  }, [initialHostId, initialPath, hosts.some(value => value.id === initialHostId)]);
  useEffect(() => {
    if (!activeTab || activeTab.filter === activeTab.query) return;
    const id = activeTab.id, filter = activeTab.filter;
    const timer = window.setTimeout(() => updateTab(id, {query: filter}), 300);
    return () => window.clearTimeout(timer);
  }, [activeTab?.id, activeTab?.filter, activeTab?.query]);
  useEffect(() => {
    if (!activeTab || !host || activeTab.filter !== activeTab.query) return;
    const controller = new AbortController();
    const sequence = ++requestSequence.current, key = contextRef.current, tabId = activeTab.id;
    let settled = false;
    let timer: number | undefined;
    const isCurrent = () => mounted.current && sequence === requestSequence.current && key === contextRef.current;
    const finish = () => {
      settled = true;
      window.clearTimeout(timer);
      if (listingRequest.current === request) listingRequest.current = null;
    };
    const cancel = (error: Error) => {
      if (settled || !isCurrent()) return;
      finish();
      updateTab(tabId, {error: configProblem && error instanceof ApiError && error.message === configProblem ? undefined : error, loading: false});
      controller.abort();
    };
    const request = {key, cancel: () => cancel(new Error('Folder loading canceled. Retry folder to try again.'))};
    listingRequest.current = request;
    // Bound directory browsing only; transfers keep their existing explicit lifecycle.
    timer = window.setTimeout(() => cancel(new Error('Folder loading timed out after 45 seconds. Retry folder to try again.')), listingTimeoutMs);
    const params = new URLSearchParams();
    if (activeTab.path !== undefined) params.set('path', activeTab.path);
    if (activeTab.query) params.set('name_filter', activeTab.query);
    // A revisited folder paints immediately from cache and then revalidates in
    // the background; a filtered view is a different query, so it never reuses
    // an unfiltered cache entry.
    const cached = activeTab.query ? undefined : folderCache.read(host.id, activeTab.path);
    if (cached) {
      updateTab(tabId, {listing: cached.listing, identity, loading: false, enriching: false, error: undefined, selected: undefined});
      setVisibleCount(250);
    } else {
      updateTab(tabId, {loading: true, error: undefined, selected: undefined});
    }
    const accept = (result: DirectoryListing) => {
      if (!activeTab.query) folderCache.write(host.id, activeTab.path, result);
      updateTab(tabId, {listing: result, identity, loading: false}); setVisibleCount(250);
      return result;
    };
    // The optional precise-metadata probe is a second remote round trip, so it
    // runs after the folder is already on screen. It never surfaces an error:
    // the SFTP listing stays authoritative and the probe is nullable by design.
    // It is gated on isCurrent(), not settled — the listing request has already
    // finished by the time this starts, but this tab still wants the answer.
    const enrich = (result: DirectoryListing) => {
      // The one-exec listing already carries precise metadata; asking again
      // would cost a whole round trip to learn nothing.
      if (result.enriched) return;
      const claims = result.entries.map(enrichable);
      if (!claims.length) return;
      updateTab(tabId, {enriching: true});
      api<DirectoryEnrichment>(`${hostApi(host.id)}/files/metadata`, {...json('POST', {path: result.path, entries: claims}), signal: controller.signal})
        .then(document => {
          if (controller.signal.aborted || !isCurrent()) return;
          const extras = document?.entries || {};
          setTabs(previous => previous.map(tab => {
            // Skip a stale probe: the tab must still show the folder it described.
            if (tab.id !== tabId || tab.listing !== result) return tab;
            if (!Object.keys(extras).length) return {...tab, enriching: false};
            return {...tab, enriching: false, listing: {...result, entries: result.entries.map(entry => mergeEntry(entry, extras[entry.name]))}};
          }));
        })
        .catch(() => {
          if (controller.signal.aborted || !isCurrent()) return;
          setTabs(previous => previous.map(tab => tab.id === tabId ? {...tab, enriching: false} : tab));
        });
    };
    api<DirectoryListing>(`${hostApi(host.id)}/files${params.size ? `?${params}` : ''}`, {signal: controller.signal})
      .then(result => {
        if (settled || controller.signal.aborted || !isCurrent()) return;
        finish();
        enrich(accept(result));
      }).catch(error => {
        if (settled || controller.signal.aborted || !isCurrent()) return;
        finish();
        updateTab(tabId, {error: isAbort(error) ? new Error('Folder loading was interrupted. Retry folder to try again.') : error, loading: false});
      });
    return () => {finish(); controller.abort();};
  }, [activeId, activeTab?.hostId, identity, activeTab?.path, activeTab?.query, activeTab?.filter, activeTab?.refresh, !!host]);
  useEffect(() => {
    if (!host) return;
    const controller = new AbortController(), hostId = host.id;
    setPathsError(undefined);
    api<SavedPath[]>(`${hostApi(hostId)}/paths`, {signal: controller.signal})
      .then(result => {if (mounted.current && !controller.signal.aborted) setPaths(previous => ({...previous, [hostId]: result}));})
      .catch(error => {if (mounted.current && !controller.signal.aborted && !isAbort(error)) setPathsError(error);});
    return () => controller.abort();
  }, [host?.id, pathsRefresh]);
  useEffect(() => {if (pathEdit) pathField.current?.focus();}, [pathEdit]);
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {event.preventDefault(); setHostSearch(''); setSwitcher('switch');}
      if (event.key === 'Escape' && !event.defaultPrevented) {setPathEdit(false); if (!switcher && !editor && !deletePath && !previewExpanded && !preview) setFocus(false);}
    };
    window.addEventListener('keydown', key); return () => window.removeEventListener('keydown', key);
  }, [switcher, editor, deletePath, previewExpanded, !!preview]);

  const entries = useMemo(() => {
    const values = (listing?.entries || []).filter(entry => showHidden || !entry.hidden);
    return values.sort((a, b) => {
      if ((a.type === 'directory') !== (b.type === 'directory')) return a.type === 'directory' ? -1 : 1;
      let comparison = 0;
      if (sort.key === 'size') comparison = a.size - b.size;
      else if (sort.key === 'modified') {
        const left = a.modified_at ? Date.parse(a.modified_at) : NaN, right = b.modified_at ? Date.parse(b.modified_at) : NaN;
        if (!Number.isFinite(left) || !Number.isFinite(right)) return Number.isFinite(left) ? -1 : Number.isFinite(right) ? 1 : a.name.localeCompare(b.name);
        comparison = left - right;
      } else comparison = (sort.key === 'owner' ? owner(a) : a[sort.key] || '').localeCompare(sort.key === 'owner' ? owner(b) : b[sort.key] || '', undefined, {numeric: true, sensitivity: 'base'});
      return (comparison || a.name.localeCompare(b.name)) * (sort.descending ? -1 : 1);
    });
  }, [listing, showHidden, sort]);

  const reviewFiles = useMemo(() => entries.slice(0, visibleCount).filter(e => e.type === 'file'), [entries, visibleCount]);
  function reviewFile(entry: DirectoryEntry) {
    if (!activeTab) return;
    updateTab(activeTab.id, {selected: entry.path});
    openPreview(entry);
  }

  function navigate(path?: string) {
    if (!activeTab) return;
    updateTab(activeTab.id, {path, history: [...activeTab.history, activeTab.path], filter: '', query: '', listing: undefined, selected: undefined, error: undefined});
    setPathEdit(false); setTransferError(undefined); setMessage('');
  }
  function chooseHost(hostId: string) {
    if (switcher === 'new' || !activeTab) {const tab = newTab(hostId); setTabs(previous => [...previous, tab]); setActiveId(tab.id);}
    else if (hostId !== activeTab.hostId) updateTab(activeTab.id, {...newTab(hostId), id: activeTab.id});
    setSwitcher(null); setPathEdit(false); setTransferError(undefined); setMessage('');
  }
  function closeTab(id: string) {
    const remaining = tabs.filter(tab => tab.id !== id); setTabs(remaining);
    if (id === activeId) setActiveId(remaining[Math.max(0, tabs.findIndex(tab => tab.id === id) - 1)]?.id || '');
  }
  function toggleSort(key: SortKey) {setSort(previous => ({key, descending: previous.key === key && !previous.descending}));}
  function selectUpload(file?: File) {
    if (fileInput.current) fileInput.current.value = '';
    const destination = uploadDestination.current || (host && activeTab && listing && !staleListing ? {hostId: host.id, alias: host.alias, directory: listing.path} : null);
    uploadDestination.current = null;
    if (!file || !destination) return;
    setTransferError(undefined);
    if (!filenameValid(file.name)) {setTransferError(new Error('The filename cannot contain a slash, a control character, or be . or ..')); return;}
    if (!transfersAvailable || file.size > maxBytes) {setTransferError(new Error(`Web uploads are limited to ${bytes(maxBytes)}. Use hoploom put for larger files.`)); return;}
    // The destination is fixed now; switching tabs or hosts never moves it.
    try {enqueueUpload({...destination, path: joinRemote(destination.directory, file.name), file});}
    catch (error) {setTransferError(error);}
  }
  function getFile(entry: DirectoryEntry) {
    if (!host || entry.type !== 'file' || !transfersAvailable || !Number.isFinite(entry.size) || entry.size < 0 || entry.size > maxBytes) return;
    setTransferError(undefined);
    try {enqueueDownload({hostId: host.id, alias: host.alias, path: entry.path, size: entry.size});}
    catch (error) {setTransferError(error);}
  }
  async function visitSaved(saved: SavedPath) {
    if (!host) return;
    const hostId = host.id; navigate(saved.path);
    try {
      const result = await api<SavedPath>(`${hostApi(hostId)}/paths/${segment(saved.id)}/used`, {method: 'POST'});
      if (mounted.current) setPaths(previous => ({...previous, [hostId]: (previous[hostId] || []).map(path => path.id === result.id ? result : path)}));
    } catch (error) {if (mounted.current) setTransferError(error);}
  }
  async function savePath(event: FormEvent) {
    event.preventDefault(); if (!editor || pathBusy) return;
    const operation = editor;
    if (!operation.label.trim() || !operation.path) {setEditor({...operation, error: new Error('Enter a label and a remote path.')}); return;}
    setPathBusy(true);
    try {
      const result = await api<SavedPath>(`${hostApi(operation.hostId)}/paths${operation.saved ? `/${segment(operation.saved.id)}` : ''}`, json(operation.saved ? 'PATCH' : 'POST', {label: operation.label.trim(), path: operation.path, notes: operation.notes}));
      if (!mounted.current) return;
      setPaths(previous => ({...previous, [operation.hostId]: operation.saved ? (previous[operation.hostId] || []).map(saved => saved.id === result.id ? result : saved) : [...(previous[operation.hostId] || []), result]}));
      setEditor(null); setMessage(`Saved path for ${operation.alias}`);
    } catch (error) {if (mounted.current) setEditor({...operation, error});}
    finally {if (mounted.current) setPathBusy(false);}
  }
  async function removePath() {
    if (!deletePath || pathBusy) return;
    const operation = deletePath; setPathBusy(true);
    try {
      const result = await api<SavedPath[]>(`${hostApi(operation.hostId)}/paths/${segment(operation.saved.id)}`, {method: 'DELETE'});
      if (mounted.current) {setPaths(previous => ({...previous, [operation.hostId]: result})); setDeletePath(null);}
    } catch (error) {if (mounted.current) setDeletePath({...operation, error});}
    finally {if (mounted.current) setPathBusy(false);}
  }

  const railed = !focus && (compact || !panels.sidebar);
  useEffect(() => {document.documentElement.classList.toggle('ssm-rail', railed); return () => {document.documentElement.classList.remove('ssm-rail');};}, [railed]);
  if (!hosts.length) return <EmptyState title="No hosts yet">Add a host to browse its remote files.</EmptyState>;
  const staleListing = !activeTab?.error && (activeTab?.loading || activeTab?.filter !== activeTab?.query);
  const hiddenCount = listing?.entries.filter(entry => entry.hidden).length || 0;
  return <section className={`files-page${focus ? ' files-focus' : ''}${compact ? ' files-compact' : ''}`} aria-label="Files">
    {panels.tabs && !focus && <div className="files-tabs" role="tablist" aria-label="File sessions">
      {tabs.map((tab, index) => {
        const value = hosts.find(item => item.id === tab.hostId);
        return <div className={`files-tab${tab.id === activeId ? ' active' : ''}`} key={tab.id} style={{'--tab-color': `var(--color-tag-${['rose', 'amber', 'blue', 'green'][index % 4]})`} as CSSProperties}>
          <button role="tab" id={`files-tab-${tab.id}`} aria-controls="files-content" aria-selected={tab.id === activeId} tabIndex={tab.id === activeId ? 0 : -1} onClick={() => {setActiveId(tab.id); setPathEdit(false);}} onKeyDown={event => {
            const target = event.key === 'ArrowRight' ? (index + 1) % tabs.length : event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length : event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : -1;
            if (target < 0) return;
            event.preventDefault(); setActiveId(tabs[target].id); setPathEdit(false); document.getElementById(`files-tab-${tabs[target].id}`)?.focus();
          }}><span className="files-status-dot"/><strong>{value?.alias || 'Unavailable host'}</strong><span className="mono muted">{tab.listing?.path.split('/').filter(Boolean).at(-1) || '~'}</span></button>
          {tabs.length > 1 && <button className="files-tab-close" aria-label={`Close ${value?.alias || 'host'} tab`} onClick={() => closeTab(tab.id)}><Icon name="close" size={12}/></button>}
        </div>;
      })}
      <button className="files-tab-add" aria-label="New file tab" onClick={() => {setHostSearch(''); setSwitcher('new');}}><Icon name="plus" size={14}/></button>
      {tabs.length < 2 && <span className="files-tabs-caption">Shown when 2+ sessions are open</span>}
      {compact && <span className="files-tabs-caption files-compact-hint">Panels auto-collapsed below 1180 px · <button onClick={() => setPanels({sidebar: true, tabs: true})}>Restore</button></span>}
    </div>}
    {host && activeTab ? <>
      <header className="files-header">
        <div className="files-identity">
          <div className="files-connection">Files <span aria-hidden="true">·</span> <span className="mono">{host.username}@{host.hostname}</span>{host.proxy_jumps.length > 0 && <> <span>via</span> <span className="mono">{host.proxy_jumps.join(' → ')}</span></>}</div>
          <button className="files-host-switch" aria-label="Switch file host" onClick={() => {setHostSearch(''); setSwitcher('switch');}}>
            <span className="files-host-icon"><Icon name="hosts" size={16}/></span>
            <h1>{host.alias}</h1>
            {listing && !staleListing && !activeTab.error && <span className="files-connected" title={`SFTP directory listing took ${listing.latency_ms} ms${listing.enrichment_ms != null ? `; precise metadata added ${listing.enrichment_ms} ms` : ''}`}><span className="status-dot ok"/>Connected · {listing.latency_ms} ms</span>}
            {activeTab.enriching && <span className="files-connected files-enriching" role="status"><span className="status-dot"/>{activeTab.enriching ? 'Reading precise metadata…' : ''}</span>}
            {host.tags[0] && <span className="files-env"><span className={`tag-dot ${['rose','amber','blue','green'][host.tags[0].length % 4]}`}/>{host.tags[0]}</span>}
            <Icon name="arrow" size={12}/><kbd className="key-hint">⌘K</kbd>
          </button>
        </div>
        <div className="actions files-header-actions">
          <div className="panel-toggles" role="group" aria-label="Panel visibility">
            <button aria-pressed={panels.sidebar && !compact} aria-label="Toggle navigation rail" onClick={() => setPanels({...panels, sidebar: !panels.sidebar})}><Icon name="hosts" size={15}/></button>
            <button aria-pressed={savedVisible} aria-label="Toggle saved paths panel" onClick={() => {if (focus) setFocus(false); setShowSaved(!savedVisible);}}><Icon name="files" size={15}/></button>
            <button aria-pressed={panels.tabs} aria-label="Toggle session tabs" onClick={() => setPanels({...panels, tabs: !panels.tabs})}><Icon name="folder" size={15}/></button>
            <span className="toggle-divider" aria-hidden="true"/>
            <button className="layout-button" onClick={() => {setPanels({sidebar: true, tabs: true}); setShowSaved(null);}}>Layout<Icon name="arrow" size={11}/></button>
          </div>
          <Button aria-pressed={focus} className={focus ? 'pressed' : ''} onClick={() => setFocus(previous => !previous)}><Icon name="folder" size={14}/>{focus ? 'Exit focus' : 'Focus'}</Button>
          <Button disabled={!!staleListing} onClick={() => updateTab(activeTab.id, {refresh: activeTab.refresh + 1})}><Icon name="refresh" size={14}/>Refresh</Button>
          <Button variant="primary" disabled={!!staleListing || !!activeTab.error || !listing || !transfersAvailable} onClick={() => {if (listing) uploadDestination.current = {hostId: host.id, alias: host.alias, directory: listing.path}; fileInput.current?.click();}}><Icon name="upload" size={14}/>Upload here</Button>
          <input ref={fileInput} type="file" aria-label="Upload file" className="files-file-input" onChange={event => selectUpload(event.target.files?.[0])}/>
        </div>
      </header>
      <div className="files-pathbar">
        <div className="files-navigation">
          <Button variant="ghost" aria-label="Back to previous folder" disabled={!activeTab.history.length} onClick={() => {const history = [...activeTab.history]; const path = history.pop(); updateTab(activeTab.id, {path, history, listing: undefined, filter: '', query: '', error: undefined});}}><span aria-hidden="true">‹</span></Button>
          <Button variant="ghost" aria-label="Parent folder" disabled={!listing?.parent || !!staleListing} onClick={() => navigate(listing?.parent || undefined)}><Icon name="up" size={14}/></Button>
        </div>
        {pathEdit ? <form className="files-path-entry" onSubmit={event => {event.preventDefault(); if (pathInput) navigate(pathInput);}}><input ref={pathField} aria-label="Remote directory path" value={pathInput} onChange={event => setPathInput(event.target.value)}/><Button type="submit">Go</Button></form> : <div className="files-breadcrumbs" aria-label="Remote directory" onClick={event => {if (event.target === event.currentTarget && !staleListing) {setPathInput(currentPath || '~'); setPathEdit(true);}}}>
          {breadcrumb(currentPath).map((crumb, index, all) => <span key={`${crumb.path}-${index}`}>{index > 0 && !(index === 1 && all[0]?.label === '/') && <span className="crumb-separator" aria-hidden="true">/</span>}<button className={index === all.length - 1 ? 'current' : ''} disabled={!!staleListing} onClick={() => navigate(crumb.path)}>{crumb.label}</button></span>)}
          <button type="button" className="files-edit-path" aria-label="Edit remote path" title="Edit remote path" disabled={!!staleListing} onClick={() => {setPathInput(currentPath || '~'); setPathEdit(true);}}><Icon name="edit" size={13}/></button>
        </div>}
        <label className="files-filter"><Icon name="search" size={13}/><input aria-label="Filter this folder" placeholder="Filter this folder" value={activeTab.filter} onChange={event => updateTab(activeTab.id, {filter: event.target.value})}/></label>
        <Button aria-pressed={showHidden} aria-label={`Hidden files${hiddenCount ? ` (${hiddenCount})` : ''}`} onClick={() => setShowHidden(previous => !previous)}><Icon name="globe" size={14}/>Hidden files</Button>
        <Button disabled={!listing || !!staleListing} onClick={() => setEditor({hostId: host.id, alias: host.alias, label: currentPath.split('/').filter(Boolean).at(-1) || 'Home', path: currentPath, notes: ''})}>☆ Save path</Button>
      </div>
      <div className="files-notices">{configProblem && <p role="alert" className="notice warning">{configProblem}</p>}<ErrorNotice error={transferError}/>{message && <div role="status" className="notice success">{message}</div>}</div>
      <div className="files-body" id="files-content" role="tabpanel" aria-labelledby={`files-tab-${activeId}`} tabIndex={0}>
        <aside className={`files-saved${showSaved === false || focus ? ' collapsed' : ''}${showSaved === true ? ' explicitly-open' : ''}`} aria-label="Saved paths">
          <h2 className="rail-label">Saved paths</h2><ErrorNotice error={pathsError}/>{!!pathsError && <Button onClick={() => setPathsRefresh(value => value + 1)}>Retry saved paths</Button>}
          {(paths[host.id] || []).map(saved => <div key={saved.id} className={`files-saved-row${saved.path === currentPath ? ' active' : ''}`}>
            <button className="files-saved-open" onClick={() => void visitSaved(saved)} title={saved.notes || saved.path}><strong>{saved.label}</strong><span className="mono">{saved.path}</span></button>
            <div className="files-saved-actions"><button aria-label={`Edit saved path ${saved.label}`} onClick={() => setEditor({hostId: host.id, alias: host.alias, saved, label: saved.label, path: saved.path, notes: saved.notes})}><Icon name="edit" size={12}/></button><button aria-label={`Delete saved path ${saved.label}`} onClick={() => setDeletePath({hostId: host.id, alias: host.alias, saved})}><Icon name="close" size={12}/></button></div>
          </div>)}
          {!paths[host.id]?.length && !pathsError && <p className="files-saved-empty">Save a folder to return to it quickly.</p>}
          <h2 className="rail-label rail-places">Places</h2><button className="files-place" onClick={() => navigate()}>Home <span className="mono">~</span></button><button className="files-place" onClick={() => navigate('/')}>Root <span className="mono">/</span></button>
          <p className="files-transfer-hint">Web transfers up to {bytes(maxBytes)}.<br/>Larger files: <span className="mono">hoploom get / put</span>.</p>
        </aside>
        <div className="files-list">
          {/* The managed-config warning above already names this failure; a second copy only repeats it. */}
          <ErrorNotice error={configProblem && activeTab.error instanceof ApiError && activeTab.error.message === configProblem ? undefined : activeTab.error}/>{!!activeTab.error && <div className="files-retry"><Button onClick={() => updateTab(activeTab.id, {refresh: activeTab.refresh + 1})}>Retry folder</Button></div>}
          {staleListing ? <div className="files-loading" role="status">{activeTab.filter !== activeTab.query ? 'Waiting for search…' : <>Loading folder… <Button onClick={() => {if (listingRequest.current?.key === contextRef.current) listingRequest.current.cancel();}}>Cancel loading</Button></>}</div> : !activeTab.error && listing && <>
            <div className="files-table-wrap"><table className="files-table" aria-label="Remote files">
              <thead><tr><th className="files-name-column" aria-sort={sort.key === 'name' ? sort.descending ? 'descending' : 'ascending' : 'none'}><button onClick={() => toggleSort('name')}>Name{sort.key === 'name' ? sort.descending ? ' ↓' : ' ↑' : ''}</button></th>{(['size', 'modified', 'permissions', 'owner'] as SortKey[]).map(key => <th className={`files-${key}-column`} key={key} aria-sort={sort.key === key ? sort.descending ? 'descending' : 'ascending' : 'none'}><button onClick={() => toggleSort(key)}>{key === 'permissions' ? 'Mode' : key}{sort.key === key ? sort.descending ? ' ↓' : ' ↑' : ''}</button></th>)}<th className="files-action-column"><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>{listing.parent && <tr className="files-parent-row"><td><button className="files-name" onClick={() => navigate(listing.parent || undefined)}><span className="files-entry-icon"><Icon name="up" size={16}/></span><span className="mono">..</span></button></td>{['size', 'modified', 'permissions', 'owner', 'action'].map(column => <td key={column} className={`files-${column}-column`}/>)}</tr>}{entries.slice(0, visibleCount).map(entry => {
                const knownSize = Number.isFinite(entry.size) && entry.size >= 0;
                const allowed = entry.type === 'file' && transfersAvailable && knownSize && entry.size <= maxBytes;
                const restriction = entry.type === 'symlink' ? 'Symlink target size cannot be verified. Use hoploom get.' : entry.type === 'special' ? 'Special files cannot be downloaded in the browser.' : !knownSize ? 'File size unavailable · use CLI' : entry.size > maxBytes ? `Over ${bytes(maxBytes)} · use CLI` : !transfersAvailable ? 'Web transfer limit unavailable.' : '';
                const isSelected = selected?.path === entry.path;
                return <tr key={entry.path} className={isSelected ? 'selected' : ''} onClick={() => updateTab(activeTab.id, {selected: entry.path})}>
                  <td><button className="files-name" onClick={() => entry.type === 'directory' ? navigate(entry.path) : updateTab(activeTab.id, {selected: entry.path})}><span className={`files-entry-icon ${entry.type}`}><Icon name={entry.type === 'directory' ? 'folder' : entry.type === 'symlink' ? 'link' : 'file'} size={16}/></span><strong>{entry.name}</strong>{entry.type === 'symlink' && <span className="files-link-target">→ {entry.link_target || 'target unavailable'}</span>}</button>{restriction && entry.type === 'file' && <span className="files-limit-badge">{restriction}</span>}</td>
                  <td className="files-size-column">{entry.type === 'file' ? bytes(entry.size) : '—'}</td><td className="files-modified-column" title={entry.modified_at || 'Exact timestamp unavailable'}>{modified(entry)}</td><td className="files-permissions-column mono">{entry.permissions || '—'}</td><td className="files-owner-column" title={`Group: ${entry.group || (entry.gid != null ? String(entry.gid) : '—')}`}>{owner(entry)}</td>
                  <td className="files-action-column"><span className="files-row-actions">{entry.type === 'file' && <button className="files-download files-preview-btn" ref={node => {
                    if (node) previewButtons.current.set(entry.path, node);
                    else previewButtons.current.delete(entry.path);
                  }} aria-label={`Preview ${entry.name}`} title={`Preview ${entry.name}`} onClick={event => {event.stopPropagation(); reviewFile(entry);}}><Icon name="eye" size={16}/></button>}{entry.type !== 'directory' && <button className="files-download" aria-label={`Download ${entry.name}`} disabled={!allowed || downloading(host.id, entry.path)} title={restriction || `Download ${entry.name}`} onClick={event => {event.stopPropagation(); getFile(entry);}}><Icon name="download" size={16}/></button>}</span></td>
                </tr>;
              })}</tbody>
            </table></div>
            {!entries.length && <EmptyState title={activeTab.query ? 'No matching files' : 'This folder is empty'}>{hiddenCount > 0 && 'Enable hidden files to show the hidden entries returned for this folder.'}</EmptyState>}
            {entries.length > visibleCount && <div className="files-show-more"><Button onClick={() => setVisibleCount(value => value + 250)}>Show next {Math.min(250, entries.length - visibleCount)} entries</Button></div>}
            <div className="files-counts" role="status">Showing {Math.min(visibleCount, entries.length)} of {listing.entries.length} returned · {listing.matching_total != null ? `${listing.matching_total} matches` : 'match count unavailable'} · {listing.total} parsed entries{hiddenCount > 0 && !showHidden ? ` · ${hiddenCount} returned hidden entries hidden` : ''}</div>
            {listing.truncated && <p className="files-warning">Results are truncated. Filter this folder to search all parsed names; sorting applies to the returned entries.</p>}{listing.unparsed > 0 && <p className="files-warning">{listing.unparsed} entries could not be parsed. Directory counts may be incomplete.</p>}
            {selected && <dl className="files-selection" aria-label="Selected file metadata"><div><dt>Path</dt><dd className="mono">{selected.path}</dd></div><div><dt>Type</dt><dd>{selected.type}</dd></div><div><dt>Group</dt><dd>{selected.group || (selected.gid != null ? String(selected.gid) : '—')}</dd></div>{selected.type === 'symlink' && <div><dt>Target</dt><dd className="mono">{selected.link_target || 'Unavailable'}</dd></div>}{selected.type === 'file' && <div className="files-selection-actions"><Button onClick={() => openPreview(selected)}><Icon name="eye" size={14}/>Preview</Button></div>}</dl>}
          </>}
        </div>
        {preview && (() => {
          const index = staleListing || activeTab.error ? -1 : reviewFiles.findIndex(e => e.path === preview.path);
          const previous = reviewFiles[index - 1], next = reviewFiles[index + 1];
          const previewEntry = listing?.entries.find(e => e.path === preview.path) || {name: preview.name, path: preview.path, type: 'file' as const, size: preview.size, modified: '', permissions: '', owner: '', group: '', hidden: false};
          const activeMatch = preview.matches.find(m => m.plugin_key === (preview.pluginKey || preview.response?.plugin_key));
          const ops = activeMatch?.operations || [];
          const allBlocks = preview.response?.blocks || [];
          const metadataBlock = allBlocks.find((b): b is Extract<typeof allBlocks[number], {kind: 'key_value'}> => b.kind === 'key_value' && b.title === 'File metadata');
          const totalBytes = preview.response?.total_bytes ?? (Number.isFinite(preview.size) ? preview.size : undefined);
          const sliceOffset = preview.response?.offset ?? 0;
          const readBytes = preview.response?.read_bytes ?? undefined;
          const chunkBytes = preview.maxBytes ?? 262_144;
          const hasChunkPaging = Boolean(
            preview.response
            && (preview.response.plugin_key === 'official.preview-text' || preview.response.channel === 'remote_slice' || preview.response.channel === 'sftp_stage_fallback')
            && totalBytes != null && readBytes != null
            && (sliceOffset > 0 || totalBytes > readBytes)
          );
          const contentBlocks = allBlocks.filter(b => {
            if (b === metadataBlock) return false;
            if (hasChunkPaging && b.kind === 'notice' && b.tone === 'info' && /truncated to stay within the safe preview limit/i.test(b.message)) return false;
            return true;
          });
          const sliceEnd = readBytes != null ? Math.min(totalBytes ?? sliceOffset + readBytes, sliceOffset + readBytes) : undefined;
          const canDownloadPreview = transfersAvailable && Number.isFinite(previewEntry.size) && previewEntry.size >= 0 && previewEntry.size <= maxBytes;
          const showControls = preview.matches.length > 1 || ops.length >= 2;
          const drawerStyle = previewExpanded ? undefined : ({'--preview-width': `${previewWidth}px`} as CSSProperties);
          return <>
            {previewExpanded && <div className="files-preview-scrim" onMouseDown={event => {event.preventDefault(); restoreSplitView();}} aria-hidden="true"/>}
            <aside ref={drawer} tabIndex={-1} role={previewExpanded ? 'dialog' : undefined}
              aria-modal={previewExpanded || undefined} className={`files-preview-drawer${previewExpanded ? ' expanded' : ''}`} style={drawerStyle} aria-label={`File preview ${preview.name}`}>
              {!previewExpanded && <div className="files-preview-resizer" role="separator" aria-orientation="vertical" aria-label="Resize preview panel" title="Drag to resize" onPointerDown={startResizePreview}/>}
              <header className="files-preview-head">
                <div className="files-preview-title" title={preview.path}>
                  <strong>{preview.name}</strong>
                  <small className="files-preview-sub">
                    <span>{bytes(totalBytes ?? preview.size)}</span>
                    {preview.response?.summary && <><span>·</span><span>{preview.response.summary}</span></>}
                    {preview.response && <><span>·</span><span>{preview.response.latency_ms} ms</span></>}
                    {preview.response?.truncated && <Badge tone="warning">partial</Badge>}
                  </small>
                </div>
                <div className="files-preview-actions">
                  {preview.loading && <Button variant="ghost" onClick={dismissPreview}>Cancel</Button>}
                  <Button variant="ghost" className={showPreviewDetails ? 'pressed' : ''} aria-pressed={showPreviewDetails} aria-label="File details" title="File details" onClick={() => setShowPreviewDetails(v => !v)}><Icon name="info" size={14}/></Button>
                  {canDownloadPreview && <Button variant="ghost" aria-label={`Download previewed ${preview.name}`} title="Download file" disabled={downloading(host.id, preview.path)} onClick={() => getFile(previewEntry)}><Icon name="download" size={14}/></Button>}
                  <Button variant="ghost" data-expand-preview aria-pressed={previewExpanded} aria-label={previewExpanded ? 'Restore split preview' : 'Expand preview'} title={previewExpanded ? 'Restore split view (Esc)' : 'Expand preview'} onClick={event => {event.currentTarget.focus(); setPreviewExpanded(v => !v);}}><Icon name={previewExpanded ? 'collapse' : 'expand'} size={14}/></Button>
                  <Button variant="ghost" aria-label="Refresh preview" title="Refresh preview" disabled={preview.loading} onClick={() => openPreview(previewEntry, {refresh: true, pluginKey: preview.pluginKey, operation: preview.operation, offset: preview.offset, maxBytes: preview.maxBytes, keepMatches: preview.matches})}><Icon name="refresh" size={14}/></Button>
                  <Button variant="ghost" aria-label="Close preview" title="Close preview" onClick={dismissPreview}><Icon name="close" size={14}/></Button>
                </div>
              </header>
              {index >= 0 && reviewFiles.length > 1 && <div className="files-review" role="group" aria-label="Browse visible files">
                <Button variant="ghost" aria-label="Previous file" disabled={!previous}
                  title={previous?.name} onClick={() => reviewFile(previous)}>‹ <span>{previous?.name || 'Previous'}</span></Button>
                <span aria-live="polite" aria-atomic="true"><span className="sr-only">{preview.name}, file </span>{index + 1} of {reviewFiles.length}</span>
                <Button variant="ghost" aria-label="Next file" disabled={!next}
                  title={next?.name} onClick={() => reviewFile(next)}><span>{next?.name || 'Next'}</span> ›</Button>
              </div>}
              {showPreviewDetails && <div className="files-preview-details">
                <div className="files-preview-path-row">
                  <span className="mono">{preview.path}</span>
                  <Button variant="ghost" aria-label="Copy remote path" onClick={() => {void navigator.clipboard?.writeText(preview.path).then(() => {setCopiedPath(true); window.setTimeout(() => setCopiedPath(false), 1500);}).catch(() => {});}}><Icon name="copy" size={12}/>{copiedPath ? 'Copied' : 'Copy path'}</Button>
                </div>
                <dl className="files-preview-kv">
                  {preview.response && <div><dt>Previewer</dt><dd>{preview.response.plugin_name}</dd></div>}
                  {preview.response?.channel && <div><dt>Channel</dt><dd className="mono">{preview.response.channel}</dd></div>}
                  {metadataBlock?.items.filter(item => item.key !== 'Path' && item.key !== 'Channel').map(item => <div key={item.key}>
                    <dt>{item.key}</dt>
                    <dd className={item.mono ? 'mono' : ''}>{item.key === 'Modified' ? relativeDate(item.value) : item.value}</dd>
                  </div>)}
                </dl>
              </div>}
              {showControls && <div className="files-preview-controls">
                {ops.length >= 2 && <div className="segmented" role="group" aria-label="Preview mode">
                  {ops.map(op => <button type="button" key={op.id} aria-pressed={(preview.operation || preview.response?.operation || ops[0]?.id) === op.id && (op.id !== 'preview' || !preview.offset)} disabled={preview.loading} onClick={() => openPreview(previewEntry, {pluginKey: activeMatch?.plugin_key, operation: op.id, maxBytes: preview.maxBytes, keepMatches: preview.matches})}>{op.title.replace(/^Preview\s+/i, '')}</button>)}
                </div>}
                {preview.matches.length > 1 && <label className="files-preview-select">
                  <select aria-label="Preview plugin" disabled={preview.loading} value={preview.pluginKey || preview.matches[0]?.plugin_key || ''} onChange={event => openPreview(previewEntry, {pluginKey: event.target.value, keepMatches: preview.matches})}>
                    {preview.matches.map(m => <option key={m.plugin_key} value={m.plugin_key}>{m.name} ({m.status})</option>)}
                  </select>
                </label>}
              </div>}
              <div className="files-preview-body">
                <ErrorNotice error={preview.error}/>
                {preview.loading && <div className="files-loading" role="status">Loading preview…</div>}
                {preview.response && <div className="files-preview-content" hidden={preview.loading}>
                  <Suspense fallback={<p className="muted">Rendering preview…</p>}>
                    <PluginBlockRenderer key={preview.path} blocks={contentBlocks} variant="pane"/>
                  </Suspense>
                </div>}
              </div>
              {hasChunkPaging && totalBytes != null && sliceEnd != null && <footer className="files-preview-pager" aria-label="Long file range navigation">
                <div className="files-preview-range">
                  <span>{bytes(sliceOffset)} – {bytes(sliceEnd)} of {bytes(totalBytes)}</span>
                  <span className="files-preview-bar" aria-hidden="true"><span style={{left: `${totalBytes ? (sliceOffset / totalBytes) * 100 : 0}%`, width: `${totalBytes ? Math.max(4, ((sliceEnd - sliceOffset) / totalBytes) * 100) : 100}%`}}/></span>
                </div>
                <div className="files-preview-pager-actions">
                  <Button variant="ghost" disabled={preview.loading || sliceOffset <= 0} onClick={() => openPreview(previewEntry, {pluginKey: preview.pluginKey, operation: 'preview', maxBytes: chunkBytes, keepMatches: preview.matches})}>Head</Button>
                  <Button variant="ghost" disabled={preview.loading || sliceOffset <= 0} onClick={() => openPreview(previewEntry, {pluginKey: preview.pluginKey, operation: 'preview', offset: Math.max(0, sliceOffset - chunkBytes), maxBytes: chunkBytes, keepMatches: preview.matches})}>‹ Prev</Button>
                  <Button variant="ghost" disabled={preview.loading || sliceEnd >= totalBytes} onClick={() => openPreview(previewEntry, {pluginKey: preview.pluginKey, operation: 'preview', offset: sliceEnd, maxBytes: chunkBytes, keepMatches: preview.matches})}>Next ›</Button>
                  <Button variant="ghost" disabled={preview.loading || sliceEnd >= totalBytes} onClick={() => openPreview(previewEntry, {pluginKey: preview.pluginKey, operation: 'tail', maxBytes: chunkBytes, keepMatches: preview.matches})}>Tail</Button>
                </div>
              </footer>}
            </aside>
          </>;
        })()}
      </div>
    </> : <EmptyState title="This host is unavailable"><Button onClick={() => setSwitcher('switch')}>Choose a host</Button></EmptyState>}
    {switcher && <Modal title={switcher === 'new' ? 'Open a file tab' : 'Switch file host'} onClose={() => setSwitcher(null)}><label className="field"><span>Find a host</span><input data-initial-focus="" value={hostSearch} onChange={event => setHostSearch(event.target.value)} placeholder="Alias, address or tag"/></label><div className="files-host-options">{hosts.filter(value => `${value.alias} ${value.hostname} ${value.tags.join(' ')}`.toLocaleLowerCase().includes(hostSearch.toLocaleLowerCase())).map(value => <button key={value.id} onClick={() => chooseHost(value.id)}><Icon name="hosts"/><span><strong>{value.alias}</strong><small>{value.username}@{value.hostname}{value.proxy_jumps.length ? ` via ${value.proxy_jumps.join(' → ')}` : ''}</small></span>{value.id === host?.id && <span className="badge">Current</span>}</button>)}</div></Modal>}
    {editor && <Modal title={editor.saved ? 'Edit saved path' : 'Save path'} onClose={() => {if (!pathBusy) setEditor(null);}}><form onSubmit={savePath}><div className="stack"><p className="muted">{editor.alias}</p><ErrorNotice error={editor.error}/><label className="field"><span>Label</span><input required value={editor.label} disabled={pathBusy} onChange={event => setEditor({...editor, label: event.target.value})}/></label><label className="field"><span>Remote path</span><input required className="mono" value={editor.path} disabled={pathBusy} onChange={event => setEditor({...editor, path: event.target.value})}/></label><label className="field"><span>Notes</span><textarea value={editor.notes} disabled={pathBusy} onChange={event => setEditor({...editor, notes: event.target.value})}/></label></div><div className="modal-footer"><Button disabled={pathBusy} onClick={() => setEditor(null)}>Cancel</Button><Button type="submit" variant="primary" disabled={pathBusy}>{pathBusy ? 'Saving…' : 'Save path'}</Button></div></form></Modal>}
    {deletePath && <Modal title="Delete saved path" onClose={() => {if (!pathBusy) setDeletePath(null);}}><div className="stack"><p>Remove <strong>{deletePath.saved.label}</strong> from {deletePath.alias}?</p><p className="mono">{deletePath.saved.path}</p><ErrorNotice error={deletePath.error}/></div><div className="modal-footer"><Button disabled={pathBusy} onClick={() => setDeletePath(null)}>Cancel</Button><Button variant="danger" disabled={pathBusy} onClick={() => void removePath()}>Delete saved path</Button></div></Modal>}
  </section>;
}
