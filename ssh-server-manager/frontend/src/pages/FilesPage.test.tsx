import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {api, ApiError, download, upload} from '../api';
import TransferPanel from '../TransferPanel';
import {resetTransfers} from '../transfers';
import type {DirectoryEnrichment, DirectoryEntry, DirectoryListing, Host, RuntimeInfo, SavedPath} from '../types';
import FilesPage, {clearFolderCache} from './FilesPage';

vi.mock('../api', async importOriginal => ({...await importOriginal<typeof import('../api')>(), api: vi.fn(), download: vi.fn(), upload: vi.fn()}));
const apiMock = vi.mocked(api), downloadMock = vi.mocked(download), uploadMock = vi.mocked(upload);
const hosts: Host[] = ['alpha', 'beta'].map((alias, index) => ({
  id: index === 0 ? 'a/#' : 'b', alias, hostname: `${alias}.invalid`, username: 'deploy', port: 22,
  credential_id: null, credential_kind: null, credential_label: null, proxy_jumps: index ? ['bastion'] : [],
  tags: [], notes: '', source: 'manual', last_test_at: null, last_test_status: null, last_test_error_code: null,
  last_test_latency_ms: null, last_test_message: null, created_at: '', updated_at: '', address_scope: 'unresolved', is_default: false, availability: 'unknown', jump_for_count: 0,
}));
const runtime: RuntimeInfo = {api_version: '1', version: '0.9.0', ui: 'modern', shell: 'web', csrf: '', server_time: '2026-10-15T12:00:00Z',
  session: {expires_at: '2026-10-15T20:00:00Z'}, vault: {name: 'Fixture vault', status: 'ready'},
  auth: {master_password_enrolled: false, passkeys: 0, webauthn_available: false},
  capabilities: {heartbeat: false, heartbeat_autostart: false, operation_counts: false, bulk_checks: true, credentials: true, file_conflicts: true, files: true, host_routes: true, hosts: true,
    skills: true, credential_detach_delete: true, credential_probe: true, credential_test_history: true, local_key_browser: true,
    private_key_validation: true, ssh_agent_identities: true, plugins: true, file_preview: true, native_dialogs: false, native_window: false,
    max_bulk_hosts: 64, max_check_concurrency: 4, max_web_transfer_bytes: 100 * 1024 * 1024},
};
function entry(name: string, changes: Partial<DirectoryEntry> = {}): DirectoryEntry {
  return {name, path: `/srv/app/${name}`, type: 'file', size: 3, modified: 'Oct 14 12:00', permissions: '-rw-r--r--',
    owner: 'deploy', group: 'deploy', hidden: false, modified_at: null, uid: 1001, gid: 1001, link_target: null, ...changes};
}
function listing(changes: Partial<DirectoryListing> = {}): DirectoryListing {
  const entries = [entry('readme.txt')];
  return {alias: 'alpha', path: '/srv/app', parent: '/srv', entries, total: entries.length, matching_total: entries.length,
    truncated: false, unparsed: 0, latency_ms: 20, connection_checked_at: '2026-10-15T12:00:00Z',
    // Fixtures describe the SFTP fallback unless a test opts into the one-exec listing.
    enriched: false, ...changes};
}
function saved(changes: Partial<SavedPath> = {}): SavedPath {
  return {id: 'saved/#', server: 'alpha', label: 'App logs', path: '/var/log/a #&?中', notes: 'Logs', created_at: '', updated_at: '', last_used_at: null, ...changes};
}
function mockBackend(files = listing(), paths: SavedPath[] = [], enrichment: DirectoryEnrichment = {path: files.path, entries: {}}) {
  apiMock.mockImplementation(async (path, options) => {
    if (path.endsWith('/files/metadata')) return enrichment;
    if (path.includes('/files')) return files;
    if (path.endsWith('/paths') && !options?.method) return paths;
    if (path.endsWith('/upload')) return {bytes: 3};
    throw new Error(`Unexpected request: ${options?.method || 'GET'} ${path}`);
  });
}
function deferred<T>() {let resolve!: (value: T) => void, reject!: (error: unknown) => void; const promise = new Promise<T>((yes, no) => {resolve = yes; reject = no;}); return {promise, resolve, reject};}
// Transfers belong to the app, so their dock renders beside the page as in App.
function show(props: Partial<React.ComponentProps<typeof FilesPage>> = {}) {
  return render(<><FilesPage hosts={hosts} runtime={runtime} {...props}/><TransferPanel/></>);
}
async function ready(files = listing(), paths: SavedPath[] = [], props: Partial<React.ComponentProps<typeof FilesPage>> = {}) {
  mockBackend(files, paths); show(props); return await screen.findByRole('table', {name: 'Remote files'});
}
const dock = () => screen.getByRole('region', {name: 'Transfers'});
async function switchToBeta() {
  fireEvent.click(screen.getByRole('button', {name: 'Switch file host'}));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: /beta/}));
  await screen.findByRole('heading', {name: 'beta'});
  await waitFor(() => expect(location.hash).not.toContain('files-switcher'));
}
const uploadCalls = () => uploadMock.mock.calls;
const uploadForm = (index: number) => uploadCalls()[index][1];
// The precise-metadata probe shares the /files prefix; only the plain listing
// request counts as a folder load.
const listingCalls = () => apiMock.mock.calls.filter(([path]) => path.includes('/files') && !path.endsWith('/files/metadata'));
// The folder cache is module state; a shared cache would leak a previous test's
// listing into the next one and hide the very loading states these tests assert.
beforeEach(() => {
  history.replaceState(null, '', '#/files'); clearFolderCache(); resetTransfers();
  apiMock.mockReset(); downloadMock.mockReset(); uploadMock.mockReset(); uploadMock.mockResolvedValue({bytes: 3});
});
afterEach(() => {vi.useRealTimers(); vi.unstubAllGlobals();});

describe('Files page', () => {
  it('opens a linked directory and navigates another link on the same host', async () => {
    mockBackend();
    const view = render(<FilesPage hosts={hosts} runtime={runtime} initialHostId={hosts[0].id} initialPath="/linked #&?中"/>);
    await screen.findByRole('table', {name: 'Remote files'});
    const request = listingCalls()[0]![0];
    expect(new URL(`http://local${request}`).searchParams.get('path')).toBe('/linked #&?中');
    expect(listingCalls()).toHaveLength(1);
    view.rerender(<FilesPage hosts={hosts} runtime={runtime} initialHostId={hosts[0].id} initialPath="/another folder"/>);
    await waitFor(() => expect(listingCalls()).toHaveLength(2));
    const next = listingCalls().at(-1)![0];
    expect(new URL(`http://local${next}`).searchParams.get('path')).toBe('/another folder');
    expect(screen.getAllByRole('tab')).toHaveLength(1);
  });

  it('debounces server filtering for 300 ms and encodes the host, directory and query', async () => {
    vi.useFakeTimers(); mockBackend(); render(<FilesPage hosts={hosts} runtime={runtime}/>);
    await act(async () => {});
    expect(apiMock).toHaveBeenCalledWith('/hosts/a%2F%23/files', expect.objectContaining({signal: expect.any(AbortSignal)}));
    fireEvent.click(screen.getByRole('button', {name: 'Edit remote path'}));
    fireEvent.change(screen.getByRole('textbox', {name: 'Remote directory path'}), {target: {value: '/space dir/#&?中'}});
    fireEvent.click(screen.getByRole('button', {name: 'Go'})); await act(async () => {});
    const navigation = listingCalls().at(-1)![0];
    expect(new URL(`http://local${navigation}`).searchParams.get('path')).toBe('/space dir/#&?中');
    const before = listingCalls().length;
    fireEvent.change(screen.getByRole('textbox', {name: 'Filter this folder'}), {target: {value: 'file #&?中'}});
    await act(async () => {vi.advanceTimersByTime(299);});
    expect(listingCalls()).toHaveLength(before);
    await act(async () => {vi.advanceTimersByTime(1);});
    const search = listingCalls().at(-1)![0];
    expect(new URL(`http://local${search}`).searchParams.get('name_filter')).toBe('file #&?中');
    expect(new URL(`http://local${search}`).searchParams.get('path')).toBe('/space dir/#&?中');
  });

  it('ignores an old host response even when the transport ignores abort', async () => {
    const old = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : path.startsWith('/hosts/b/') ? listing({alias: 'beta', entries: [entry('beta-file')]}) : old.promise);
    render(<FilesPage hosts={hosts} runtime={runtime}/>); await switchToBeta();
    expect(await screen.findByRole('button', {name: 'beta-file'})).toBeVisible();
    await act(async () => {old.resolve(listing({entries: [entry('stale-alpha-file')]}));});
    expect(screen.queryByRole('button', {name: 'stale-alpha-file'})).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name: 'beta-file'})).toBeVisible();
  });

  it('keeps separate tab folders and closes a browser tab without terminating SSH', async () => {
    await ready(); fireEvent.click(screen.getByRole('button', {name: 'New file tab'}));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: /beta/}));
    await screen.findByRole('heading', {name: 'beta'});
    expect(screen.getAllByRole('tab')).toHaveLength(2);
    fireEvent.click(screen.getByRole('tab', {name: /alpha/}));
    await screen.findByRole('heading', {name: 'alpha'});
    expect(screen.getByRole('tab', {name: /alpha/})).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(screen.getByRole('tab', {name: /alpha/}), {key: 'ArrowRight'});
    await screen.findByRole('heading', {name: 'beta'});
    expect(screen.getByRole('tab', {name: /beta/})).toHaveFocus();
    fireEvent.keyDown(screen.getByRole('tab', {name: /beta/}), {key: 'Home'});
    await screen.findByRole('heading', {name: 'alpha'});
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', screen.getByRole('tab', {name: /alpha/}).id);
    fireEvent.click(screen.getByRole('button', {name: 'Close beta tab'}));
    expect(screen.getAllByRole('tab')).toHaveLength(1);
    expect(apiMock.mock.calls.every(([path, options]) => path.includes('/files') || path.endsWith('/paths') && !options?.method)).toBe(true);
  });

  it('shows returned, matched and parsed counts and explains truncated and unparsed results', async () => {
    await ready(listing({entries: [entry('visible'), entry('.hidden', {hidden: true})], total: 8000, matching_total: 5200, truncated: true, unparsed: 2}));
    expect(screen.getByText(/Showing 1 of 2 returned · 5200 matches · 8000 parsed entries/)).toBeVisible();
    expect(screen.getByText(/Results are truncated/)).toBeVisible();
    expect(screen.getByText(/2 entries could not be parsed/)).toBeVisible();
    expect(screen.queryByRole('button', {name: '.hidden'})).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', {name: 'Hidden files (1)'}));
    expect(screen.getByRole('button', {name: '.hidden'})).toBeVisible();
    expect(screen.getByText(/Showing 2 of 2 returned/)).toBeVisible();
  });

  it('uses metadata fallbacks without inventing exact timestamps or match counts', async () => {
    const table = await ready(listing({matching_total: null, entries: [entry('metadata', {owner: '', group: '', modified: 'Oct 14 12:00', modified_at: null, permissions: '', uid: 42, gid: 43})]}));
    expect(within(table).getByText('42')).toBeVisible();
    expect(within(table).getByText('Oct 14 12:00')).toHaveAttribute('title', 'Exact timestamp unavailable');
    expect(screen.getByText(/match count unavailable/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'metadata'}));
    expect(screen.getByText('/srv/app/metadata')).toBeVisible();
    expect(screen.getByText('43')).toBeVisible();
  });

  it('sorts known exact modification dates and keeps unknown dates last', async () => {
    const table = await ready(listing({entries: [entry('unknown'), entry('new', {modified_at: '2026-10-15T00:00:00Z'}), entry('old', {modified_at: '2025-01-01T00:00:00Z'})]}));
    fireEvent.click(within(table).getByRole('button', {name: 'modified'}));
    let rows = within(table).getAllByRole('row').slice(2);
    expect(rows.map(row => within(row).getByRole('button', {name: /^(unknown|new|old)$/}).textContent)).toEqual(['old', 'new', 'unknown']);
    fireEvent.click(within(table).getByRole('button', {name: 'modified ↑'}));
    rows = within(table).getAllByRole('row').slice(2);
    expect(rows.map(row => within(row).getByRole('button', {name: /^(unknown|new|old)$/}).textContent)).toEqual(['new', 'old', 'unknown']);
  });

  it('renders large directories in batches and keeps the complete returned count', async () => {
    await ready(listing({entries: Array.from({length: 600}, (_, index) => entry(`file-${index.toString().padStart(3, '0')}`)), total: 600, matching_total: 600}));
    expect(screen.getByText(/Showing 250 of 600 returned/)).toBeVisible();
    expect(screen.queryByRole('button', {name: 'file-499'})).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', {name: 'Show next 250 entries'}));
    expect(screen.getByRole('button', {name: 'file-499'})).toBeVisible();
    expect(screen.getByText(/Showing 500 of 600 returned/)).toBeVisible();
  }, 10_000);

  it('does not retry a failed listing until the user requests it', async () => {
    apiMock.mockImplementation(async path => {if (path.endsWith('/paths')) return []; throw new ApiError(502, 'auth_failed', 'Authentication failed');});
    render(<FilesPage hosts={hosts} runtime={runtime}/>);
    expect(await screen.findByRole('alert')).toHaveTextContent('Authentication failed');
    expect(screen.queryByText('Loading folder…')).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name: 'Refresh'})).toBeEnabled();
    expect(screen.queryByRole('table', {name: 'Remote files'})).not.toBeInTheDocument();
    expect(listingCalls()).toHaveLength(1);
    mockBackend(); fireEvent.click(screen.getByRole('button', {name: 'Retry folder'}));
    expect(await screen.findByRole('table', {name: 'Remote files'})).toBeVisible();
    expect(listingCalls()).toHaveLength(2);
  });

  it('shows a transport AbortError when this page did not cancel the request', async () => {
    apiMock.mockImplementation(async path => {
      if (path.endsWith('/paths')) return [];
      throw new DOMException('The operation was aborted.', 'AbortError');
    });
    render(<FilesPage hosts={hosts} runtime={runtime}/>);
    expect(await screen.findByRole('alert')).toHaveTextContent('Folder loading was interrupted');
    const signal = listingCalls()[0]![1]!.signal!;
    expect(signal.aborted).toBe(false);
    expect(screen.queryByText('Loading folder…')).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name: 'Refresh'})).toBeEnabled();
    expect(listingCalls()).toHaveLength(1);
    mockBackend(); fireEvent.click(screen.getByRole('button', {name: 'Retry folder'}));
    expect(await screen.findByRole('table', {name: 'Remote files'})).toBeVisible();
  });

  it('keeps a terminal error ahead of cached files and debounce waiting until a new request starts', async () => {
    vi.useFakeTimers(); mockBackend(); render(<FilesPage hosts={hosts} runtime={runtime}/>); await act(async () => {});
    apiMock.mockImplementation(async path => {
      if (path.endsWith('/paths')) return [];
      throw new ApiError(502, 'unreachable', 'Connection closed');
    });
    fireEvent.click(screen.getByRole('button', {name: 'Refresh'})); await act(async () => {});
    expect(screen.getByRole('alert')).toHaveTextContent('Connection closed');
    expect(screen.queryByRole('table', {name: 'Remote files'})).not.toBeInTheDocument();
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    fireEvent.change(screen.getByRole('textbox', {name: 'Filter this folder'}), {target: {value: 'new'}});
    expect(screen.getByRole('alert')).toHaveTextContent('Connection closed');
    expect(screen.queryByText('Waiting for search…')).not.toBeInTheDocument();
    await act(async () => {vi.advanceTimersByTime(300);});
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('Loading folder…')).toBeVisible();
    await act(async () => {pending.resolve(listing({entries: [entry('new-file')]}));});
    expect(screen.getByRole('button', {name: 'new-file'})).toBeVisible();
  });

  it('bounds a pending folder request even when the transport ignores abort, without retrying it', async () => {
    vi.useFakeTimers();
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    render(<FilesPage hosts={hosts} runtime={runtime}/>); await act(async () => {});
    const signal = listingCalls()[0]![1]!.signal!;
    await act(async () => {vi.advanceTimersByTime(44_999);});
    expect(screen.getByText('Loading folder…')).toBeVisible();
    expect(signal.aborted).toBe(false);
    await act(async () => {vi.advanceTimersByTime(1);});
    expect(screen.getByRole('alert')).toHaveTextContent('Folder loading timed out after 45 seconds');
    expect(screen.queryByText('Loading folder…')).not.toBeInTheDocument();
    expect(signal.aborted).toBe(true);
    expect(screen.getByRole('button', {name: 'Refresh'})).toBeEnabled();
    await act(async () => {pending.resolve(listing({entries: [entry('late-file')]})); vi.advanceTimersByTime(90_000);});
    expect(screen.getByRole('alert')).toHaveTextContent('timed out');
    expect(screen.queryByRole('button', {name: 'late-file'})).not.toBeInTheDocument();
    expect(listingCalls()).toHaveLength(1);
    mockBackend(); fireEvent.click(screen.getByRole('button', {name: 'Retry folder'})); await act(async () => {});
    expect(screen.getByRole('table', {name: 'Remote files'})).toBeVisible();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(listingCalls()).toHaveLength(2);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('lets the user cancel folder loading and ignores its late response until a manual retry', async () => {
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    render(<FilesPage hosts={hosts} runtime={runtime}/>);
    fireEvent.click(screen.getByRole('button', {name: 'Cancel loading'}));
    expect(screen.getByRole('alert')).toHaveTextContent('Folder loading canceled');
    const signal = listingCalls()[0]![1]!.signal!;
    expect(signal.aborted).toBe(true);
    expect(screen.queryByText('Loading folder…')).not.toBeInTheDocument();
    expect(listingCalls()).toHaveLength(1);
    mockBackend(); fireEvent.click(screen.getByRole('button', {name: 'Retry folder'}));
    expect(await screen.findByRole('table', {name: 'Remote files'})).toBeVisible();
    await act(async () => {pending.resolve(listing({entries: [entry('canceled-file')]}));});
    expect(screen.queryByRole('button', {name: 'canceled-file'})).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name: 'readme.txt'})).toBeVisible();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('gives a new host its own deadline and clears pending timers on success and unmount', async () => {
    vi.useFakeTimers();
    const alpha = deferred<DirectoryListing>(), beta = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : path.startsWith('/hosts/b/') ? beta.promise : alpha.promise);
    const view = render(<FilesPage hosts={hosts} runtime={runtime} initialHostId={hosts[0].id}/>);
    await act(async () => {});
    const alphaSignal = listingCalls()[0]![1]!.signal!;
    await act(async () => {vi.advanceTimersByTime(20_000);});
    view.rerender(<FilesPage hosts={hosts} runtime={runtime} initialHostId={hosts[1].id}/>); await act(async () => {});
    const betaSignal = apiMock.mock.calls.find(([path]) => path.startsWith('/hosts/b/files'))![1]!.signal!;
    expect(alphaSignal.aborted).toBe(true);
    await act(async () => {vi.advanceTimersByTime(25_000); alpha.reject(new Error('Old host failed'));});
    expect(betaSignal.aborted).toBe(false);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('Loading folder…')).toBeVisible();
    await act(async () => {beta.resolve(listing({alias: 'beta', entries: [entry('beta-file')]}));});
    expect(screen.getByRole('button', {name: 'beta-file'})).toBeVisible();
    expect(vi.getTimerCount()).toBe(0);
    const next = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : next.promise);
    fireEvent.click(screen.getByRole('button', {name: 'Refresh'})); await act(async () => {});
    const refreshSignal = listingCalls().at(-1)![1]!.signal!;
    view.unmount();
    expect(refreshSignal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    await act(async () => {next.resolve(listing()); vi.advanceTimersByTime(90_000);});
    expect(listingCalls()).toHaveLength(3);
  });

  it('keeps an upload running past the folder deadline, never replays it and refreshes its folder', async () => {
    vi.useFakeTimers(); mockBackend(); show(); await act(async () => {});
    const pending = deferred<unknown>(); uploadMock.mockReturnValue(pending.promise as never);
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [new File(['data'], 'slow.txt')]}});
    await act(async () => {vi.advanceTimersByTime(90_000);});
    expect(uploadCalls()).toHaveLength(1);
    expect(uploadCalls()[0][2]?.signal?.aborted).toBe(false);
    // Transfers no longer lock the page: another upload can be queued at once.
    expect(screen.getByRole('button', {name: 'Upload here'})).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    const lists = listingCalls().length;
    await act(async () => {pending.resolve({bytes: 4});});
    expect(uploadCalls()).toHaveLength(1);
    expect(within(dock()).getByText('Uploaded · 4 B')).toBeVisible();
    expect(listingCalls()).toHaveLength(lists + 1);
    expect(screen.getByRole('table', {name: 'Remote files'})).toBeVisible();
  });

  it('keeps a transfer running after the Files page closes', async () => {
    mockBackend(); const page = render(<FilesPage hosts={hosts} runtime={runtime}/>); render(<TransferPanel/>);
    await screen.findByRole('table', {name: 'Remote files'});
    const pending = deferred<unknown>(); uploadMock.mockReturnValue(pending.promise as never);
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [new File(['data'], 'away.txt')]}});
    page.unmount();
    expect(within(dock()).getByText('away.txt')).toBeVisible();
    await act(async () => {pending.resolve({bytes: 4});});
    expect(within(dock()).getByText('Uploaded · 4 B')).toBeVisible();
    expect(uploadCalls()[0][2]?.signal?.aborted).toBe(false);
  });

  it('keeps conflict retries bound to the original file, host and path after switching hosts', async () => {
    await ready(); const pending = deferred<unknown>(); uploadMock.mockReturnValueOnce(pending.promise as never);
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : listing({alias: path.startsWith('/hosts/b/') ? 'beta' : 'alpha'}));
    const file = new File(['data'], 'report #&?.txt');
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [file]}});
    expect(uploadCalls()).toHaveLength(1);
    expect(uploadForm(0).get('overwrite')).toBe('false'); expect(uploadForm(0).get('path')).toBe('/srv/app/report #&?.txt');
    await switchToBeta();
    await act(async () => {pending.reject(new ApiError(409, 'exists', 'Already exists', {type: 'file', size: 9}));});
    expect(await within(dock()).findByText('Already exists')).toBeVisible();
    expect(within(dock()).getByText('alpha:/srv/app')).toBeVisible();
    expect(within(dock()).getByText('file · 9 B')).toBeVisible();
    expect(uploadCalls()).toHaveLength(1);
    const betaLists = apiMock.mock.calls.filter(([path]) => path.startsWith('/hosts/b/files')).length;
    fireEvent.click(within(dock()).getByRole('button', {name: 'Overwrite this file'}));
    await waitFor(() => expect(within(dock()).getByText('Uploaded · 4 B')).toBeVisible());
    expect(uploadCalls()[1][0]).toMatch(/^\/hosts\/a%2F%23\/upload\?transfer_id=\w+$/); expect(uploadForm(1).get('file')).toBe(file);
    expect(uploadForm(1).get('path')).toBe('/srv/app/report #&?.txt'); expect(uploadForm(1).get('overwrite')).toBe('true');
    expect(apiMock.mock.calls.filter(([path]) => path.startsWith('/hosts/b/files'))).toHaveLength(betaLists);
  });

  it('captures the upload destination before opening the native file chooser', async () => {
    await ready();
    fireEvent.click(screen.getByRole('button', {name: 'Upload here'}));
    await switchToBeta();
    const file = new File(['data'], 'picked.txt');
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [file]}});
    await waitFor(() => expect(uploadCalls()).toHaveLength(1));
    expect(uploadCalls()[0][0]).toMatch(/^\/hosts\/a%2F%23\/upload\?transfer_id=\w+$/);
    expect(uploadForm(0).get('path')).toBe('/srv/app/picked.txt');
  });

  it('offers cancel and safe rename after a conflict, without automatic overwrites or history entries', async () => {
    await ready();
    uploadMock.mockRejectedValue(new ApiError(409, 'exists', 'Already exists'));
    const file = new File(['data'], 'report.txt'); fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [file]}});
    await within(dock()).findByText('Already exists');
    fireEvent.change(within(dock()).getByRole('textbox', {name: 'New filename'}), {target: {value: '../escape'}});
    expect(within(dock()).getByRole('button', {name: 'Upload with new name'})).toBeDisabled();
    fireEvent.click(within(dock()).getByRole('button', {name: 'Cancel upload report.txt'}));
    expect(within(dock()).getByText('Canceled')).toBeVisible(); expect(uploadCalls()).toHaveLength(1);
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [file]}});
    await within(dock()).findByText('Already exists');
    fireEvent.change(within(dock()).getByRole('textbox', {name: 'New filename'}), {target: {value: 'report (2).txt'}});
    uploadMock.mockResolvedValue({bytes: 4});
    fireEvent.click(within(dock()).getByRole('button', {name: 'Upload with new name'}));
    await waitFor(() => expect(uploadCalls()).toHaveLength(3));
    expect(uploadForm(2).get('path')).toBe('/srv/app/report (2).txt'); expect(uploadForm(2).get('file')).toBe(file); expect(uploadForm(2).get('overwrite')).toBe('false');
    expect(location.hash).toBe('#/files');
  });

  it('uses the runtime byte limit, permits zero-byte files, and blocks symlink and special downloads', async () => {
    const localRuntime = {...runtime, capabilities: {...runtime.capabilities, max_web_transfer_bytes: 8}};
    await ready(listing({entries: [entry('zero', {size: 0}), entry('at-limit', {size: 8}), entry('large', {size: 9}), entry('link', {type: 'symlink', link_target: '/secret'}), entry('device', {type: 'special'})]}), [], {runtime: localRuntime});
    expect(screen.getByRole('button', {name: 'Download zero'})).toBeEnabled();
    expect(screen.getByRole('button', {name: 'Download at-limit'})).toBeEnabled();
    ['large', 'link', 'device'].forEach(name => expect(screen.getByRole('button', {name: `Download ${name}`})).toBeDisabled());
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [new File(['123456789'], 'large-upload')]}});
    expect(screen.getByRole('alert')).toHaveTextContent('Web uploads are limited to 8 B'); expect(uploadCalls()).toHaveLength(0);
    const createObjectURL = vi.fn(() => 'blob:download'), revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', Object.assign(URL, {createObjectURL, revokeObjectURL}));
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    const pending = deferred<{blob: Blob; filename: string}>(); downloadMock.mockReturnValue(pending.promise);
    fireEvent.click(screen.getByRole('button', {name: 'Download zero'}));
    expect(downloadMock).toHaveBeenCalledWith(expect.stringMatching(/^\/hosts\/a%2F%23\/download\?transfer_id=\w+$/), {path: '/srv/app/zero'}, expect.objectContaining({signal: expect.any(AbortSignal)}));
    // The same file is not fetched twice while its download is in flight.
    expect(screen.getByRole('button', {name: 'Download zero'})).toBeDisabled();
    await act(async () => {pending.resolve({blob: new Blob([]), filename: 'zero'});});
    expect(click).toHaveBeenCalledOnce(); await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith('blob:download'));
    expect(screen.getByRole('button', {name: 'Download zero'})).toBeEnabled();
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [new File(['12345678'], 'exact-upload')]}});
    await waitFor(() => expect(uploadCalls()).toHaveLength(1));
  });

  it.each([[502, 'auth_failed', 'Authentication failed'], [403, 'csrf_failed', 'CSRF verification failed'], [401, 'unauthorized', 'Session expired'], [501, 'unsupported', 'Safe upload is unsupported']] as const)('does not replay an upload after %s %s', async (status, code, message) => {
    await ready(); uploadMock.mockRejectedValue(new ApiError(status, code, message));
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [new File(['data'], 'upload.txt')]}});
    expect(await within(dock()).findByRole('alert')).toHaveTextContent(message);
    expect(uploadCalls()).toHaveLength(1); expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('paints the SFTP listing before the precise-metadata probe answers', async () => {
    const precise = deferred<DirectoryEnrichment>();
    mockBackend(listing({entries: [entry('report.txt', {owner: '1000', modified_at: null})]}));
    const base = apiMock.getMockImplementation()!;
    apiMock.mockImplementation(async (path, options) => path.endsWith('/files/metadata') ? precise.promise : base(path, options));
    render(<FilesPage hosts={hosts} runtime={runtime}/>);
    // The row is on screen while the probe is still outstanding.
    expect(await screen.findByRole('button', {name: 'report.txt'})).toBeVisible();
    expect(screen.getByText('Reading precise metadata…')).toBeVisible();
    expect(screen.queryByText('Loading folder…')).not.toBeInTheDocument();
    await act(async () => {precise.resolve({path: '/srv/app', entries: {'report.txt': {owner: 'deploy', modified_at: '2026-10-15T00:00:00Z'}}});});
    expect(screen.queryByText('Reading precise metadata…')).not.toBeInTheDocument();
    expect(screen.getByText('deploy')).toBeVisible();
    expect(screen.getByRole('button', {name: 'report.txt'})).toBeVisible();
  });

  it('skips the metadata probe when the listing already carries precise metadata', async () => {
    await ready(listing({enriched: true, entries: [entry('report.txt', {owner: 'deploy', modified_at: '2026-10-15T00:00:00Z'})]}));
    // The one-exec listing needs no second round trip.
    expect(apiMock.mock.calls.some(([path]) => path.endsWith('/files/metadata'))).toBe(false);
    expect(screen.getByText('deploy')).toBeVisible();
    expect(screen.queryByText('Reading precise metadata…')).not.toBeInTheDocument();
  });

  it('sends the SFTP facts with the probe so the server can refuse a mismatched shell', async () => {
    await ready(listing({entries: [entry('report.txt', {uid: 1001, gid: 1001})]}));
    const probe = apiMock.mock.calls.find(([path]) => path.endsWith('/files/metadata'))!;
    expect(probe[1]).toEqual(expect.objectContaining({method: 'POST'}));
    expect(JSON.parse(String(probe[1]!.body))).toEqual({
      path: '/srv/app',
      entries: [{name: 'report.txt', type: 'file', size: 3, uid: 1001, gid: 1001}],
    });
  });

  it('ignores a metadata answer for a folder that was already replaced', async () => {
    const precise = deferred<DirectoryEnrichment>();
    await ready();
    apiMock.mockImplementation(async path => {
      if (path.endsWith('/files/metadata')) return precise.promise;
      if (path.includes('/files')) return listing({path: '/srv/other', entries: [entry('other.txt', {path: '/srv/other/other.txt'})]});
      return [];
    });
    fireEvent.click(screen.getByRole('button', {name: 'Edit remote path'}));
    fireEvent.change(screen.getByRole('textbox', {name: 'Remote directory path'}), {target: {value: '/srv/other'}});
    fireEvent.click(screen.getByRole('button', {name: 'Go'}));
    expect(await screen.findByRole('button', {name: 'other.txt'})).toBeVisible();
    await act(async () => {precise.resolve({path: '/srv/app', entries: {'readme.txt': {owner: 'stale-owner'}}});});
    expect(screen.queryByText('stale-owner')).not.toBeInTheDocument();
  });

  it('revisits a folder from cache without showing a loading state', async () => {
    await ready();
    fireEvent.click(screen.getByRole('button', {name: 'Edit remote path'}));
    fireEvent.change(screen.getByRole('textbox', {name: 'Remote directory path'}), {target: {value: '/srv/second'}});
    fireEvent.click(screen.getByRole('button', {name: 'Go'}));
    expect(await screen.findByRole('button', {name: 'readme.txt'})).toBeVisible();
    // Return to the first folder: its files are painted immediately and the
    // refetch runs behind them, so the loading placeholder never appears.
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    fireEvent.click(screen.getByRole('button', {name: 'Back to previous folder'}));
    expect(screen.getByRole('button', {name: 'readme.txt'})).toBeVisible();
    expect(screen.queryByText('Loading folder…')).not.toBeInTheDocument();
    expect(listingCalls().at(-1)![0]).toContain('/files');
    await act(async () => {pending.resolve(listing({entries: [entry('refreshed.txt')]}));});
    expect(screen.getByRole('button', {name: 'refreshed.txt'})).toBeVisible();
  });

  it('never shows one host a cached folder belonging to another', async () => {
    await ready();
    await switchToBeta();
    apiMock.mockImplementation(async path => {
      if (path.endsWith('/files/metadata')) return {path: '/srv/app', entries: {}};
      if (path.includes('/files')) return new Promise(() => {});
      return [];
    });
    // Back to alpha: its own cache paints, and beta's listing must not.
    fireEvent.click(screen.getByRole('button', {name: 'Switch file host'}));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: /alpha/}));
    await screen.findByRole('heading', {name: 'alpha'});
    expect(screen.getByRole('button', {name: 'readme.txt'})).toBeVisible();
    expect(screen.queryByRole('button', {name: 'beta-file'})).not.toBeInTheDocument();
  });

  it('reuses one cached folder for both its shorthand and its resolved path', async () => {
    mockBackend(listing({path: '/root'}));
    render(<FilesPage hosts={hosts} runtime={runtime}/>);
    expect(await screen.findByRole('button', {name: 'readme.txt'})).toBeVisible();
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    fireEvent.click(screen.getByRole('button', {name: 'Edit remote path'}));
    fireEvent.change(screen.getByRole('textbox', {name: 'Remote directory path'}), {target: {value: '/root'}});
    fireEvent.click(screen.getByRole('button', {name: 'Go'}));
    // "Home" resolved to /root; navigating to /root must hit that same entry.
    expect(screen.getByRole('button', {name: 'readme.txt'})).toBeVisible();
    expect(screen.queryByText('Loading folder…')).not.toBeInTheDocument();
  });

  it('invalidates the upload destination even when the Files page has been closed', async () => {
    mockBackend();
    const first = show();
    await screen.findByRole('button', {name: 'readme.txt'});
    const upload = deferred<{bytes: number}>(); uploadMock.mockReturnValue(upload.promise);
    fireEvent.change(screen.getByLabelText('Upload file'), {target: {files: [new File(['new'], 'new.txt')]}});
    await waitFor(() => expect(uploadMock).toHaveBeenCalledOnce());
    first.unmount();
    await act(async () => upload.resolve({bytes: 3}));
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    show();
    expect(screen.queryByRole('button', {name: 'readme.txt'})).not.toBeInTheDocument();
    expect(screen.getByText('Loading folder…')).toBeVisible();
    await act(async () => pending.resolve(listing({enriched: true, entries: [entry('new.txt')]})));
    expect(screen.getByRole('button', {name: 'new.txt'})).toBeVisible();
  });

  it('retains metadata-only edits but drops files immediately for a repointed host', async () => {
    mockBackend(listing({enriched: true}));
    const first = render(<FilesPage hosts={[hosts[0]]} runtime={runtime}/>);
    await screen.findByRole('button', {name: 'readme.txt'});
    first.rerender(<FilesPage hosts={[{...hosts[0], notes: 'Updated local note'}]} runtime={runtime}/>);
    expect(listingCalls()).toHaveLength(1);
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    first.rerender(<FilesPage hosts={[{...hosts[0], hostname: 'replacement.invalid'}]} runtime={runtime}/>);
    expect(screen.queryByRole('button', {name: 'readme.txt'})).not.toBeInTheDocument();
    await waitFor(() => expect(listingCalls()).toHaveLength(2));
    await act(async () => pending.resolve(listing({enriched: true, entries: [entry('replacement.txt')]})));
    expect(screen.getByRole('button', {name: 'replacement.txt'})).toBeVisible();
  });

  it('drops cached folders when the session expires', async () => {
    await ready();
    act(() => {window.dispatchEvent(new Event('ssm-session-expired'));});
    const pending = deferred<DirectoryListing>();
    apiMock.mockImplementation(async path => path.endsWith('/paths') ? [] : pending.promise);
    fireEvent.click(screen.getByRole('button', {name: 'Refresh'}));
    // Nothing may be painted from the expired session's cache.
    expect(screen.queryByRole('table', {name: 'Remote files'})).not.toBeInTheDocument();
    expect(screen.getByText('Loading folder…')).toBeVisible();
  });

  it('explains an unusable managed SSH config once, even when every folder fails', async () => {
    const problem = 'cannot write the managed SSH config in /home/u/.ssh; this app\'s remote actions use /tmp/ssm-501/ssh-ssh.conf';
    apiMock.mockImplementation(async path => {
      if (path.includes('/files')) throw new ApiError(502, 'SSHConfigError', problem);
      return [];
    });
    render(<FilesPage hosts={hosts} runtime={{...runtime, config_problem: problem}}/>);
    await screen.findByRole('alert');
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.getByRole('alert')).toHaveTextContent('cannot write the managed SSH config in /home/u/.ssh');
    // An unusable config explains itself once; with no usable fallback it also offers a retry.
    expect(screen.getByRole('button', {name: 'Retry folder'})).toBeTruthy();
  });

  it('creates, visits, edits and deletes saved paths through the real API contract', async () => {
    const first = saved(); await ready(listing(), [first]);
    apiMock.mockImplementation(async (path, options) => {
      if (path.includes('/files')) return listing({path: first.path});
      if (path.endsWith('/used')) return {...first, last_used_at: '2026-10-15T12:00:00Z'};
      if (options?.method === 'POST') return saved({id: 'new', label: 'Release', path: '/srv/release'});
      if (options?.method === 'PATCH') return {...first, label: 'Renamed logs'};
      if (options?.method === 'DELETE') return [];
      return [first];
    });
    fireEvent.click((await screen.findByText(first.label)).closest('button')!);
    await waitFor(() => expect(apiMock).toHaveBeenCalledWith('/hosts/a%2F%23/paths/saved%2F%23/used', {method: 'POST'}));
    const visited = listingCalls().at(-1)![0];
    expect(new URL(`http://local${visited}`).searchParams.get('path')).toBe(first.path);
    await screen.findByRole('table', {name: 'Remote files'});
    fireEvent.click(screen.getByRole('button', {name: '☆ Save path'})); let dialog = screen.getByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox', {name: 'Label'}), {target: {value: 'Release'}});
    fireEvent.change(within(dialog).getByRole('textbox', {name: 'Remote path'}), {target: {value: '/srv/release'}});
    fireEvent.click(within(dialog).getByRole('button', {name: 'Save path'}));
    await waitFor(() => {
      expect(location.hash).not.toContain('files-path');
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(apiMock).toHaveBeenCalledWith('/hosts/a%2F%23/paths', expect.objectContaining({method: 'POST', body: JSON.stringify({label: 'Release', path: '/srv/release', notes: ''})}));
    fireEvent.click(screen.getByRole('button', {name: 'Edit saved path App logs'})); dialog = screen.getByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox', {name: 'Label'}), {target: {value: 'Renamed logs'}});
    fireEvent.click(within(dialog).getByRole('button', {name: 'Save path'}));
    await screen.findByRole('button', {name: 'Delete saved path Renamed logs'});
    // The updated sidebar precedes the asynchronous dialog-history close.
    await waitFor(() => {
      expect(location.hash).not.toContain('files-path');
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(apiMock).toHaveBeenCalledWith('/hosts/a%2F%23/paths/saved%2F%23', expect.objectContaining({method: 'PATCH'}));
    fireEvent.click(screen.getByRole('button', {name: 'Delete saved path Renamed logs'}));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: 'Delete saved path'}));
    await waitFor(() => {
      expect(screen.queryByRole('button', {name: 'Delete saved path Renamed logs'})).not.toBeInTheDocument();
      expect(location.hash).not.toContain('files-delete-path');
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(apiMock).toHaveBeenCalledWith('/hosts/a%2F%23/paths/saved%2F%23', {method: 'DELETE'});
  });

  it('does not fetch file previews on selection and cancels an in-flight preview when navigating away', async () => {
    const pendingPreview = deferred<unknown>();
    apiMock.mockImplementation(async (path, options) => {
      if (path.endsWith('/files/metadata')) return {path: '/srv/app', entries: {}};
      if (path.endsWith('/files/preview') && options?.method === 'POST') return pendingPreview.promise;
      if (path === '/plugins/resolve') return {ok: true, hosts: [], file_matches: [], conflicts: []};
      if (path.includes('/files')) return listing({entries: [entry('notes.md'), entry('sub', {type: 'directory'})]});
      if (path.endsWith('/paths')) return [];
      throw new Error(`Unexpected request: ${options?.method || 'GET'} ${path}`);
    });

    render(<FilesPage hosts={hosts} runtime={runtime}/>);
    await screen.findByRole('table', {name: 'Remote files'});
    // Selecting a row never triggers a preview request.
    fireEvent.click(screen.getByRole('button', {name: 'notes.md'}));
    expect(apiMock.mock.calls.some(([path]) => path.endsWith('/files/preview'))).toBe(false);

    // Explicitly clicking Preview sends POST /files/preview with an AbortSignal.
    fireEvent.click(screen.getByRole('button', {name: 'Preview notes.md'}));
    const previewCall = apiMock.mock.calls.find(([path]) => path.endsWith('/files/preview'));
    expect(previewCall).toBeTruthy();
    const signal = previewCall![1]!.signal!;
    expect(signal.aborted).toBe(false);

    // Navigating into a subdirectory cancels the pending preview and closes the drawer.
    fireEvent.click(screen.getByRole('button', {name: 'sub'}));
    expect(signal.aborted).toBe(true);
    expect(screen.queryByRole('complementary', {name: 'File preview notes.md'})).not.toBeInTheDocument();
  });

  it('collapses file metadata behind Details, expands to wide reader, and pages long files by byte offset', async () => {
    const previewRequests: Array<Record<string, unknown>> = [];
    apiMock.mockImplementation(async (path, options) => {
      if (path.endsWith('/files/metadata')) return {path: '/srv/app', entries: {}};
      if (path === '/plugins/resolve') {
        return {
          ok: true, hosts: [], conflicts: [],
          file_matches: [{
            id: 'p-text', plugin_key: 'official.preview-text', name: 'Text & Code Preview',
            status: 'ready', tier: 'declarative', origin: 'builtin', priority: 10,
            operations: [{id: 'preview', title: 'Preview head'}, {id: 'tail', title: 'Preview tail'}],
          }],
        };
      }
      if (path.endsWith('/files/preview') && options?.method === 'POST') {
        const body = JSON.parse(String(options.body || '{}')) as Record<string, unknown>;
        previewRequests.push(body);
        const offset = Number(body.offset || 0);
        return {
          ok: true, plugin_key: 'official.preview-text', plugin_name: 'Text & Code Preview',
          operation: String(body.operation || 'preview'), tier: 'declarative', origin: 'builtin',
          alias: 'alpha', remote_path: '/srv/app/CHANGELOG.md', summary: '200 line(s)',
          truncated: true, latency_ms: 12, offset, read_bytes: 262144, total_bytes: 1048576, channel: 'remote_slice',
          blocks: [
            {kind: 'key_value', title: 'File metadata', items: [
              {key: 'Path', value: '/srv/app/CHANGELOG.md', mono: true},
              {key: 'Size', value: '1048576 bytes'},
              {key: 'Channel', value: 'remote_slice'},
            ]},
            {kind: 'code', title: 'File preview', language: 'markdown', text: offset === 0 ? '# Page 1' : '# Page 2', line_start: 1, truncated: true},
            {kind: 'notice', tone: 'info', message: 'Preview output was truncated to stay within the safe preview limit.'},
          ],
        };
      }
      if (path.includes('/files')) return listing({entries: [entry('CHANGELOG.md', {size: 1048576})]});
      if (path.endsWith('/paths')) return [];
      throw new Error(`Unexpected request: ${options?.method || 'GET'} ${path}`);
    });

    render(<FilesPage hosts={hosts} runtime={runtime}/>);
    await screen.findByRole('table', {name: 'Remote files'});
    fireEvent.click(screen.getByRole('button', {name: 'Preview CHANGELOG.md'}));

    const drawer = await screen.findByRole('complementary', {name: 'File preview CHANGELOG.md'});
    expect(await within(drawer).findByText('# Page 1')).toBeVisible();
    // Redundant metadata card and generic truncation notice stay hidden while range pager is shown.
    expect(within(drawer).queryByText('File metadata')).not.toBeInTheDocument();
    expect(within(drawer).queryByText(/truncated to stay within/)).not.toBeInTheDocument();
    expect(within(drawer).getByText('0 B – 256 KiB of 1 MiB')).toBeVisible();

    // Toggling Details reveals the full remote path and channel on demand.
    fireEvent.click(within(drawer).getByRole('button', {name: 'File details'}));
    expect(within(drawer).getByText('/srv/app/CHANGELOG.md')).toBeVisible();
    expect(within(drawer).getByText('remote_slice')).toBeVisible();

    // Expand toggles wide reader overlay and Escape restores split view without closing preview.
    fireEvent.click(within(drawer).getByRole('button', {name: 'Expand preview'}));
    expect(drawer).toHaveClass('expanded');
    fireEvent.keyDown(window, {key: 'Escape'});
    expect(drawer).not.toHaveClass('expanded');
    expect(screen.getByRole('complementary', {name: 'File preview CHANGELOG.md'})).toBeVisible();

    // Clicking Next › requests the next 256 KiB byte slice.
    fireEvent.click(within(drawer).getByRole('button', {name: 'Next ›'}));
    expect(await within(drawer).findByText('# Page 2')).toBeVisible();
    expect(previewRequests.at(-1)).toEqual(expect.objectContaining({
      path: '/srv/app/CHANGELOG.md',
      offset: 262144,
      max_bytes: 262144,
    }));
  });

  it('clears the collapsed rail class in Focus mode so main uses the full width', async () => {
    await ready();
    fireEvent.click(screen.getByRole('button', {name: 'Focus'}));
    expect(document.documentElement.classList.contains('ssm-rail')).toBe(false);
    expect(screen.getByRole('button', {name: 'Exit focus'})).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', {name: 'Exit focus'}));
    expect(screen.getByRole('button', {name: 'Focus'})).toHaveAttribute('aria-pressed', 'false');
  });
});
