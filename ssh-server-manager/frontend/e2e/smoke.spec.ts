import {test, expect, type Locator, type Page} from '@playwright/test';
import type {HeartbeatAlerts, HeartbeatPolicy} from '../src/types';

test.setTimeout(30_000);

const observed = '2026-10-15T12:00:00Z';
const host = (alias: string, id: string, jumps: string[] = []) => ({
  id, alias, hostname: `${alias}.example.invalid`, username: 'deploy', port: 22,
  credential_id: 'credential-key', credential_kind: 'key', credential_label: 'Deployment key', proxy_jumps: jumps,
  tags: ['production'], notes: 'Browser acceptance fixture', source: 'manual', created_at: observed, updated_at: observed,
  last_test_at: observed, last_test_status: 'ok', last_test_error_code: null, last_test_latency_ms: 24,
  last_test_message: 'Connection checked', last_success_at: observed, last_resolved_ip: '203.0.113.4', address_scope: 'public',
  jump_for_count: 0, facts: {os_logo: 'ubuntu', os_pretty: 'Ubuntu 24.04 LTS', architecture: 'x86_64', observed_at: observed,
    kernel: 'Linux 6.8.0-41-generic', arch: 'x86_64', cpu_cores: '8', cpu_model: 'AMD EPYC 7B13',
    memory: 'Mem: 30.5Gi 11.2Gi 19.3Gi 0B 0B', disk: '/dev/nvme0n1p1 460G 120G 340G 27% /',
    uptime: 'up 14 days, 3 hours', load: '0.42 0.38 0.35'},
  geo: {country_code: 'US', city: 'Ashburn', source: 'manual'}, host_key: {state: 'verified', fingerprint: 'SHA256:browser-fixture', observed_at: observed},
});
const hosts = [host('prod-web-01', 'host/#one'), host('stage-api-01', 'host-two', ['external-jump']), host('build-agent-01', 'host-three')];
const credential = {id: 'credential-key', label: 'Deployment key', kind: 'key', key_path: '/fixture/keys/deploy_ed25519',
  has_secret: false, has_passphrase: true, created_at: observed, updated_at: observed, last_test: null,
  key_metadata: {path: '/fixture/keys/deploy_ed25519', status: 'valid', format: 'openssh', encrypted: true,
    algorithm: 'Ed25519', fingerprint: 'SHA256:browser-fixture', bits: 256,
    permissions: {method: 'posix_mode', assessment: 'secure', mode: '0600'}, observed_at: observed}};
const runtime = {api_version: '1', version: '0.12.1', ui: 'modern', shell: 'web', csrf: 'browser-fixture-csrf', server_time: new Date().toISOString(),
  auth: {master_password_enrolled: false, passkeys: 0, webauthn_available: false},
  session: {expires_at: new Date(Date.now() + 8 * 60 * 60 * 1000).toISOString()}, vault: {name: 'Fixture vault', status: 'ready'},
  capabilities: {bulk_checks: true, credentials: true, file_conflicts: true, files: true, host_routes: true, hosts: true, skills: true,
    credential_detach_delete: true, credential_probe: true, credential_test_history: true, local_key_browser: true,
    private_key_validation: true, ssh_agent_identities: true, native_dialogs: false, native_window: false,
    max_bulk_hosts: 64, max_check_concurrency: 4, max_web_transfer_bytes: 100 * 1024 * 1024},
};
const skill = {id: 'skill-one', name: 'production-operations', description: 'Deployment and maintenance instructions for the production hosts.',
  path: '/fixture/skills/production-operations/SKILL.md', status: 'ready', status_message: null, created_at: observed, updated_at: observed,
  servers: [{id: hosts[0].id, alias: hosts[0].alias}]};
const savedPath = (label: string, path: string, index: number) => ({id: `saved/#${index}`, server: hosts[0].alias, label, path,
  notes: '', created_at: observed, updated_at: observed, last_used_at: null as string | null});
const seedPaths = [savedPath('Application root', '/srv/app', 1), savedPath('Application logs', '/var/log/app', 2),
  savedPath('Deployments', '/opt/releases', 3), savedPath('Home', '/home/deploy', 4)];
const seedEntries = [
  {name: 'config', type: 'directory', size: 0}, {name: 'logs', type: 'directory', size: 0},
  {name: 'releases', type: 'directory', size: 0}, {name: 'current', type: 'symlink', size: 0, link_target: '/srv/app/releases/current'},
  {name: 'app.py', type: 'file', size: 2456}, {name: 'package.json', type: 'file', size: 1784},
  {name: 'README.md', type: 'file', size: 3800}, {name: 'backup.tar.gz', type: 'file', size: 150 * 1024 * 1024},
  {name: '.env.example', type: 'file', size: 310, hidden: true},
];
type RequestRecord = {method: string; path: string; body: string | null};

async function mockApi(page: Page, empty = false, unobserved = false, seedHosts = hosts, heartbeat = false) {
  const requests: RequestRecord[] = [], unexpected: string[] = [], errors: string[] = [];
  const inventory = seedHosts.map(value => ({
    ...value, facts: unobserved ? null : {...value.facts, observed_at: new Date().toISOString()},
    is_default: false, last_heartbeat_at: value.last_test_at ? value.last_success_at : null,
    availability: !value.last_test_at ? 'unknown' : value.last_test_status === 'failed' ? 'failed'
      : Date.now() - Date.parse(value.last_test_at) > 300_000 ? 'stale' : 'online',
  }));
  let paths = seedPaths.map(value => ({...value}));
  let imported = false, createdAgent: {kind: string; label: string; id: string} | undefined;
  let service: {running: boolean; started_at?: string; interval?: number} = {running: false};
  let startup: {enabled: boolean} = {enabled: false};
  const policies: Record<string, HeartbeatPolicy> = {};
  let revision = 0;
  const alerts: HeartbeatAlerts = {
    settings: {enabled: false, failure_threshold: 3, desktop_enabled: false}, offline_ids: [], recent: [],
  };
  const sendAlert = (kind: 'offline' | 'recovered') => {
    const host_id = hosts[1].id;
    alerts.offline_ids = kind === 'offline' ? [host_id] : [];
    alerts.recent.unshift({id: alerts.recent.length + 1, host_id, kind, occurred_at: new Date().toISOString(),
      failures: alerts.settings.failure_threshold, desktop_failed: false});
  };
  let heartbeatReads = 0;
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), url = new URL(request.url());
    const parts = url.pathname.slice('/api/v1/'.length).split('/').map(decodeURIComponent);
    const method = request.method();
    requests.push({method, path: url.pathname + url.search, body: request.postData()});
    const reply = async (value: unknown, status = 200) => route.fulfill({status, contentType: 'application/json', body: JSON.stringify(value)});
    if (method !== 'GET' && request.headers()['x-csrf-token'] !== runtime.csrf) {
      unexpected.push(`Missing CSRF: ${method} ${url.pathname}`);
      return reply({error: 'csrf_failed', message: 'Fixture CSRF verification failed'}, 403);
    }
    if (method === 'GET' && parts[0] === 'runtime') return reply({...runtime, capabilities: {...runtime.capabilities, heartbeat, heartbeat_autostart: heartbeat}});
    if (heartbeat && parts[0] === 'heartbeat') {
      if (parts[1] === 'policies' && method === 'PATCH') {
        const body = request.postDataJSON();
        if (body.policy_cursor !== String(revision)) return reply({message: 'Stale settings'}, 409);
        for (const id of body.host_ids) {
          const policy = {...policies[id], ...body.changes};
          if (Object.values(policy).every(field => field == null)) delete policies[id];
          else policies[id] = policy;
        }
        revision += 1;
        return reply({policies, policy_cursor: String(revision), alerts});
      }
      if (parts[1] === 'alerts' && method === 'PUT') {
        alerts.settings = request.postDataJSON();
        if (!alerts.settings.enabled) alerts.offline_ids = [];
        return reply(alerts);
      }
      if (parts[1] === 'autostart' && (method === 'GET' || method === 'PUT')) {
        if (method === 'PUT') {
          const body = request.postDataJSON();
          if (body.interval < body.timeout) return reply({message: 'Timeout must fit the interval.'}, 422);
          startup = !body.enabled ? {enabled: false} : body.started_at
            ? {...service, enabled: true} : {...body, host_ids: body.identifiers, concurrency: 4};
        }
        return reply({supported: true, backend: 'launchd', ...startup});
      }
      if (method === 'POST' && parts[1] === 'start') {
        const body = request.postDataJSON();
        service = {...body, host_ids: body.identifiers, running: true, started_at: new Date().toISOString(), concurrency: 4, checked: 0, failed: 0};
        return reply(service);
      }
      if (method === 'POST' && parts[1] === 'stop') {
        if (!service.started_at || request.postDataJSON().started_at !== service.started_at) return reply({}, 409);
        service = {running: false};
        return reply(service);
      }
      if (method === 'GET') {
        const changed = service.running && ++heartbeatReads === 2;
        const stamp = new Date().toISOString();
        const changes = changed ? [{id: hosts[1].id, updated_at: observed, availability: 'online',
          last_test_at: stamp, last_test_status: 'ok', last_test_error_code: null, last_test_latency_ms: 8,
          last_success_at: stamp, last_heartbeat_at: stamp, status_expires_at: new Date(Date.now() + 300_000).toISOString()}] : [];
        return reply({service, alerts, host_count: inventory.length, changes, cursor: changed ? stamp : (url.searchParams.get('since') || ''),
          policies: url.searchParams.get('policy_cursor') === String(revision) ? null : policies, policy_cursor: String(revision)});
      }
    }
    if (method === 'GET' && parts[0] === 'tunnels') return reply(inventory.slice(0, 2).map(item => ({
      id: 'tunnel-' + item.id, name: 'port-' + item.alias, server: item.alias, kind: 'local', running: true,
      pid: 42, forward: '8080:localhost:8080', bind_host: '127.0.0.1', bind_port: 8080,
    })));
    if (method === 'GET' && parts[0] === 'audit') {
      const events = inventory.slice(0, 2).map((item, i) => ({
        alias: item.alias, event: 'host_check', at: new Date().toISOString(), actor: 'web', ok: !!i,
        outcome: i ? 'succeeded' : 'failed', error_code: i ? null : 'timeout',
      })).filter(row => ['alias', 'outcome'].every(k => !url.searchParams.has(k) || row[k as 'alias'|'outcome'] === url.searchParams.get(k)));
      return reply({events, count: events.length, segments: []});
    }
    if (method === 'POST' && parts[0] === 'hosts' && parts.length === 1) {
      const created = {...inventory[0], ...request.postDataJSON(), id: 'new-id'};
      inventory.push(created);
      return reply(created, 201);
    }
    if (method === 'PUT' && parts[0] === 'hosts' && parts[1] === 'tags') {
      const {hosts: selection, tags} = request.postDataJSON();
      for (const host of inventory) if (selection.some((row: {id: string}) => row.id === host.id)) host.tags = tags;
      return reply({changed: selection.length, tags});
    }
    if (empty && method === 'POST' && parts[0] === 'import') {
      const current = inventory[0], revision = '1'.repeat(64);
      if (parts[1] === 'preview') return reply({config: 'fixture', revision, items: [{action: 'add', server: current}],
        errors: [], warnings: [], skipped_patterns: []});
      if (parts[1] === 'apply' && request.postDataJSON().expected_revision === revision) {
        imported = true;
        Object.assign(current, {credential_id: null, credential_label: null, credential_kind: null, last_test_at: null,
          last_test_status: null, last_heartbeat_at: null, last_success_at: null, availability: 'unknown'});
        return reply({added: [current.alias], updated: [], unchanged: [], skipped: [], errors: []});
      }
    }
    if (imported && method === 'POST' && parts[0] === 'credentials' && request.postDataJSON().kind === 'agent') {
      createdAgent = {id: 'agent', kind: 'agent', label: request.postDataJSON().label};
      return reply(createdAgent);
    }
    if (imported && method === 'PATCH' && parts[0] === 'hosts' && parts[1] === inventory[0].id && createdAgent) {
      Object.assign(inventory[0], {credential_id: request.postDataJSON().credential_id,
        credential_kind: 'agent', credential_label: createdAgent.label});
      return reply(inventory[0]);
    }
    if (method === 'GET' && parts[0] === 'hosts' && parts.length === 1) return reply(empty && !imported ? [] : inventory);
    if (method === 'GET' && parts[0] === 'credentials' && parts.length === 1) return reply(createdAgent ? [createdAgent] : empty ? [] : [credential]);
    if (method === 'GET' && parts[0] === 'credentials' && parts[1] === credential.id && parts[2] === 'deletion-preview') {
      return reply({credential_id: credential.id, expected_updated_at: credential.updated_at,
        expected_host_ids: hosts.map(value => value.id).sort(), hosts: hosts.map(({id, alias}) => ({id, alias})),
        has_secret: false, has_passphrase: false});
    }
    if (method === 'GET' && parts[0] === 'credential-deletions') return reply([]);
    if (method === 'POST' && parts[0] === 'credentials' && parts[1] === credential.id && parts[2] === 'test') {
      const result = {ok: false, error_code: 'authentication-failed', message: 'The selected credential was not accepted.',
        latency_ms: 412, checked_at: observed, host_id: hosts[0].id, host_alias: hosts[0].alias,
        credential_id: credential.id, method: 'publickey', stages: []};
      const lines = [{type: 'stage', stage: 'authenticate', status: 'failed', message: result.message}, {type: 'result', result}]
        .map(event => JSON.stringify(event)).join('\n') + '\n';
      return route.fulfill({status: 200, contentType: 'application/x-ndjson', body: lines});
    }
    if (method === 'GET' && parts[0] === 'contexts') return reply(empty ? [] : [{name: 'production', count: inventory.length}]);
    if (method === 'GET' && parts[0] === 'skills') return reply(empty ? [] : [skill]);
    const gpuPlugin = {
      id: 'plugin-gpu', plugin_key: 'official.service-gpu', name: 'NVIDIA GPU Telemetry', version: '1.0.0',
      description: 'Inspect NVIDIA GPUs via nvidia-smi.', tier: 'declarative', origin: 'builtin', lifecycle: 'active',
      priority: 50, capabilities: ['host.service'],
      operations: [{id: 'status', title: 'GPU status', description: '', capability: 'host.service', read_only: true, mutating: false, data_source_kind: 'ssh_exec', params_schema: {}}],
      has_mutating: false, root_path: null, content_sha256: 'deadbeef', approved_sha256: null, needs_approval: false,
      status: 'ready', status_message: null, python_dependencies: [], env_status: 'ready',
      expires_at: null, last_used_at: null, created_at: observed, updated_at: observed,
      servers: [{id: hosts[0].id, alias: hosts[0].alias}],
    };
    if (method === 'GET' && parts[0] === 'plugins' && parts.length === 1) return reply(empty ? [] : [gpuPlugin]);
    if (method === 'GET' && parts[0] === 'plugins' && parts[1] === 'official.service-gpu') return reply({...gpuPlugin, manifest: {}, server_configs: {}, env_plan: null});
    if (method === 'POST' && parts[0] === 'plugins' && parts[1] === 'resolve') return reply({ok: true, hosts: [], file_matches: [], conflicts: []});
    if (parts[0] === 'hosts') {
      const collect = (current: typeof inventory[number]) => {
        if (current.id === hosts[1].id) return {alias: current.alias, ok: false, latency_ms: 24, error_code: 'timeout', message: 'Remote system probe timed out'};
        current.facts = {...hosts.find(value => value.id === current.id)!.facts, observed_at: new Date().toISOString()};
        return {alias: current.alias, ok: true, latency_ms: 24, error_code: null, message: 'Host info collected'};
      };
      if (method === 'POST' && parts[1] === 'observe' && parts.length === 2) {
        const identifiers = request.postDataJSON().identifiers as string[];
        return reply({results: inventory.filter(value => identifiers.includes(value.id)).map(collect)});
      }
      const current = inventory.find(value => value.id === parts[1]);
      if (current && method === 'DELETE' && parts.length === 2) {
        inventory.splice(inventory.indexOf(current), 1);
        return reply(current);
      }
      if (current && method === 'PUT' && parts[2] === 'default') {
        for (const host of inventory) host.is_default = host === current && request.postDataJSON().enabled;
        return reply(current);
      }
      if (current && method === 'GET' && parts.length === 2) return reply(current);
      if (current && method === 'GET' && parts[2] === 'workspace') return reply({server: current, host: current, credential, paths, skills: [skill], plugins: empty ? [] : [gpuPlugin]});
      if (current && method === 'POST' && parts[2] === 'files' && parts[3] === 'preview') {
        const body = request.postDataJSON() as {path: string};
        return reply({
          ok: true, plugin_key: 'official.preview-text', plugin_name: 'Text & Code Preview', operation: 'preview',
          tier: 'declarative', origin: 'builtin', alias: current.alias, remote_path: body.path,
          summary: '2 line(s)', truncated: false, latency_ms: 14,
          blocks: [{kind: 'code', title: 'File preview', language: 'markdown', text: '# Fixture README\nHello from preview', line_start: 1, truncated: false}],
        });
      }
      if (current && method === 'POST' && parts[2] === 'plugins' && parts[3] === 'official.service-gpu' && parts[4] === 'invoke') {
        return reply({
          ok: true, plugin_key: 'official.service-gpu', plugin_name: 'NVIDIA GPU Telemetry', operation: 'status',
          tier: 'declarative', origin: 'builtin', alias: current.alias, remote_path: null,
          summary: '1 row(s)', truncated: false, latency_ms: 19,
          blocks: [{kind: 'metrics', items: [{label: 'GPUs', value: '2', tone: 'ok'}]}],
        });
      }
      if (current && method === 'GET' && parts[2] === 'route') return reply({alias: current.alias, blocked_by: null,
        hops: [...current.proxy_jumps.map(alias => ({alias, external: true})), {alias: current.alias, external: false}]});
      if (current?.alias === 'compute-01' && method === 'POST' && parts[2] === 'test') {
        Object.assign(current, {last_test_at: new Date().toISOString(), last_test_status: 'failed',
          last_test_error_code: 'slurm-job-required', availability: 'failed'});
        const message = [
          '** WARNING: connection is not using a post-quantum key exchange algorithm.',
          'Access denied: user fixture (uid=42) has no active jobs on this node.',
          'Connection closed by UNKNOWN port 65535',
        ].join('\n');
        return reply({alias:current.alias, ok:false, error_code:'slurm-job-required', message, latency_ms:300});
      }
      if (current?.id === hosts[1].id && method === 'POST' && parts[2] === 'test') {
        Object.assign(current, {last_test_at: new Date().toISOString(), last_test_status: 'failed',
          last_test_error_code: 'timeout', availability: 'unreachable'});
        return reply({alias: current.alias, ok: false, error_code: 'timeout', message: 'Connection timed out', latency_ms: 8000});
      }
      if (current && imported && method === 'POST' && parts[2] === 'test') {
        const now = new Date().toISOString();
        Object.assign(current, {last_test_at: now, last_test_status: 'ok', last_heartbeat_at: now, last_success_at: now, availability: 'online'});
      }
      if (current && method === 'POST' && parts[2] === 'test') return reply({alias: current.alias, ok: true,
        error_code: null, message: 'Connection checked', latency_ms: 24, checked_at: observed});
      if (current && method === 'POST' && parts[2] === 'diagnose') return reply({alias: current.alias, checks: []});
      if (current && method === 'POST' && parts[2] === 'observe') return reply(collect(current));
      if (current && method === 'GET' && parts[2] === 'files') {
        const path = url.searchParams.get('path') || '/srv/app', filter = url.searchParams.get('name_filter') || '';
        const entries = seedEntries.filter(value => value.name.toLowerCase().includes(filter.toLowerCase())).map(value => ({
          modified: 'Oct 15 12:00', modified_at: observed, permissions: value.type === 'directory' ? 'drwxr-xr-x' : '-rw-r--r--',
          owner: 'deploy', group: 'deploy', hidden: false, uid: 1001, gid: 1001, link_target: null,
          ...value, path: `${path === '/' ? '' : path}/${value.name}`,
        }));
        // SFTP-listing shape: the UI paints this and then asks for precise
        // metadata, exactly as it does against a real host.
        return reply({alias: current.alias, path, parent: path === '/' ? null : path.slice(0, path.lastIndexOf('/')) || '/',
          entries, total: seedEntries.length, matching_total: entries.length, truncated: false, unparsed: 0, latency_ms: 24,
          enrichment_ms: null, total_ms: 24, enriched: false, connection_checked_at: observed});
      }
      if (current && method === 'POST' && parts[2] === 'files' && parts[3] === 'metadata') {
        // The optional second round trip: precise fields per name, which the
        // SFTP listing deliberately cannot carry.
        const body = request.postDataJSON() as {path: string; entries: {name: string}[]};
        const extras = Object.fromEntries(body.entries.map(entry => [entry.name, {
          uid: 1001, gid: 1001, owner: 'deploy', group: 'deploy', modified_at: observed, link_target: null,
        }]));
        return reply({path: body.path, entries: extras});
      }
      if (current && parts[2] === 'paths') {
        if (method === 'GET') return reply(paths);
        if (method === 'POST' && parts.length === 3) {
          const body = request.postDataJSON(); const saved = {...savedPath(body.label, body.path, 5), notes: body.notes || ''};
          paths = [...paths, saved]; return reply(saved, 201);
        }
        const saved = paths.find(value => value.id === parts[3]);
        if (saved && method === 'POST' && parts[4] === 'used') {saved.last_used_at = observed; return reply(saved);}
        if (saved && method === 'PATCH') {Object.assign(saved, request.postDataJSON()); return reply(saved);}
        if (saved && method === 'DELETE') {paths = paths.filter(value => value.id !== saved.id); return reply(paths);}
      }
      if (current && method === 'POST' && parts[2] === 'upload') {
        if (request.postData()?.includes('name="overwrite"\r\n\r\ntrue')) return reply({alias: current.alias, bytes: 13, path: '/srv/app/report.txt'});
        return reply({error: 'exists', message: 'Remote file already exists', existing: {type: 'file', size: 8, modified_at: observed}}, 409);
      }
      if (current && method === 'POST' && parts[2] === 'download') return route.fulfill({status: 200,
        headers: {'content-type': 'application/octet-stream', 'content-disposition': 'attachment; filename="README.md"'}, body: 'browser fixture'});
    }
    if (method === 'GET' && parts[0] === 'transfers' && parts.length === 2) return reply({phase: 'host', bytes: null, total: null});
    unexpected.push(`${method} ${url.pathname}`);
    return reply({error: 'fixture_unhandled', message: 'Unhandled browser fixture request'}, 500);
  });
  const setHostPolicy = (id: string, settings: HeartbeatPolicy) => {
    policies[id] = settings;
    revision += 1;
  };
  return {requests, unexpected, errors, sendAlert, setHostPolicy};
}

const nav = (page: Page, label: string) => page.getByRole('navigation', {name: 'Primary navigation'}).getByRole('link', {name: new RegExp(`^${label}(?:\\s*\\d+)?$`)});
const pathOf = (request: RequestRecord) => request.path.split('?')[0];
const assertClean = (state: Awaited<ReturnType<typeof mockApi>>) => {expect(state.unexpected).toEqual([]); expect(state.errors).toEqual([]);};

test('hover lazily collects missing fields with inline skeletons and deduplicates revisits', async ({page}, info) => {
  const state = await mockApi(page, false, true);
  let release!: () => void;
  const responseGate = new Promise<void>(resolve => {release = resolve;});
  await page.route(/\/hosts\/[^/]+\/observe$/, async route => {await responseGate; await route.fallback();});
  await page.goto('/assets/');
  const name = page.getByRole('button', {name: hosts[0].alias, exact: true});
  await expect(name).toBeVisible();
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  await expect(page.getByRole('button', {name: /Collect host info/})).toHaveCount(0);
  await name.hover();
  await expect(page.getByLabel('Loading OS', {exact: true})).toBeVisible();
  await expect(page.getByLabel('Loading CPU load', {exact: true})).toBeVisible();
  await expect(page.getByRole('tooltip')).toContainText('Refreshing');
  await page.screenshot({path: info.outputPath('host-preview-loading.png')});
  release();
  await expect(page.getByRole('tooltip')).toContainText('Ubuntu 24.04 LTS');
  await expect(page.getByLabel('Loading OS', {exact: true})).toHaveCount(0);
  await page.getByRole('heading', {name: 'Hosts', exact: true}).hover();
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  await name.hover();
  await expect(page.getByRole('tooltip')).toContainText('Ubuntu 24.04 LTS');
  expect(state.requests.filter(request => request.method === 'POST').map(request => request.path)).toEqual([`/api/v1/hosts/${encodeURIComponent(hosts[0].id)}/observe`]);
  await page.screenshot({path: info.outputPath('host-preview-loaded.png')});
  await page.getByRole('button', {name: hosts[1].alias, exact: true}).hover();
  await expect(page.getByRole('tooltip')).toContainText('Refresh unavailable');
  await expect(page.getByRole('tooltip').locator('.preview-skeleton')).toHaveCount(0);
  assertClean(state);
});

test('Paper route fixture keeps children beside their jump hosts in privacy mode', async ({page}, info) => {
  const state = await mockApi(page);
  const demo = (alias: string, logo: string, os: string, jumps: string[] = [], tag = 'Production') => ({
    ...host(alias, alias, jumps), address_scope: jumps.length ? 'private' : 'public', tags: [tag],
    facts: {...host(alias, alias).facts, os_logo: logo, os_pretty: os, observed_at: new Date().toISOString()},
  });
  const inventory = [
    demo('prod-web-01', 'ubuntu', 'Ubuntu 24.04', ['bastion']),
    demo('prod-db-01', 'rocky', 'Rocky Linux 9', ['bastion']),
    {...demo('bastion', 'debian', 'Debian 12'), jump_for_count: 4},
    {...demo('staging-api', 'ubuntu', 'Ubuntu 22.04', ['bastion'], 'Staging'), last_test_status: 'failed', last_test_error_code: 'auth-failed'},
    demo('staging-web', 'ubuntu', 'Ubuntu 22.04', ['bastion'], 'Staging'),
    demo('lab-gpu-01', 'ubuntu', 'Ubuntu 22.04', ['lab-gateway'], 'Lab'),
    {...demo('lab-gateway', 'alpine', 'Alpine 3.20', [], 'Lab'), jump_for_count: 2, last_test_status: 'failed', last_test_error_code: 'timed-out'},
    demo('lab-build', 'debian', 'Debian 12', ['lab-gateway'], 'Lab'),
    {...demo('nas-home', 'unknown', 'OS unknown'), facts: null, credential_id: null, credential_kind: null, credential_label: null, tags: [], last_test_at: null, last_test_status: null},
  ];
  await page.route('**/api/v1/hosts', route => route.fulfill({json: inventory.map(value => ({
    ...value, is_default: false, last_heartbeat_at: value.last_test_at ? value.last_success_at : null,
    last_test_at: value.last_test_status === 'failed' ? new Date().toISOString() : value.last_test_at,
    availability: !value.last_test_at ? 'unknown' : value.last_test_status === 'failed' ? 'failed' : 'stale',
  }))}));
  await page.goto('/assets/');
  await page.getByRole('button', {name: 'Hide details', exact: true}).click();
  expect(await page.locator('.host-row').evaluateAll(nodes => nodes.map(node => node.getAttribute('data-host')))).toEqual([
    'bastion', 'prod-web-01', 'prod-db-01', 'staging-api', 'staging-web', 'lab-gateway', 'lab-gpu-01', 'lab-build', 'nas-home',
  ]);
  await expect(page.locator('.route-child')).toHaveCount(6);
  await expect(page.locator('.route-child.blocked')).toHaveCount(2);
  await expect(page.locator('.route-child.route-last')).toHaveCount(2);
  await page.getByRole('button', {name: 'prod-web-01', exact: true}).hover();
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath('hosts-route-details-hidden-paper.png'), fullPage: true});
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  assertClean(state);
});

test('removing the default host from details requires confirmation and only deletes once', async ({page}) => {
  const state = await mockApi(page);
  await page.goto('/assets/#/hosts/stage-api-01');
  const drawer = page.getByRole('dialog', {name: 'Host details stage-api-01'});
  await drawer.getByRole('button', {name: 'Set as default'}).click();
  await expect(drawer.getByText('Default execution host')).toBeVisible();
  const remove = drawer.getByRole('button', {name: 'Remove host…'});
  const confirm = page.getByRole('dialog', {name: 'Remove stage-api-01?'});
  await remove.click();
  await expect(confirm).toContainText('default execution host will be cleared');
  await confirm.getByRole('button', {name: 'Cancel'}).click();
  await expect(confirm).toHaveCount(0);
  expect(state.requests.filter(request => request.method === 'DELETE')).toHaveLength(0);
  await remove.click();
  await confirm.getByRole('button', {name: 'Remove host', exact: true}).click();
  await expect(page).toHaveURL(/#\/hosts$/);
  await expect(page.locator('.host-row')).toHaveCount(hosts.length - 1);
  await expect(page.getByRole('button', {name: 'stage-api-01', exact: true})).toHaveCount(0);
  await page.goBack();
  await page.goForward();
  expect(state.requests.filter(request => request.method !== 'GET').map(request => request.method)).toEqual(['PUT', 'DELETE']);
  assertClean(state);
});

test('start at login copies the running worker even when the current selection is empty', async ({page}) => {
  const state = await mockApi(page, false, false, hosts, true);
  await page.goto('/assets/');
  const select = page.getByRole('checkbox', {name: 'Select stage-api-01', exact: true});
  await select.check();
  await page.getByRole('button', {name: 'Heartbeat · Off'}).click();
  const dialog = page.getByRole('dialog', {name: 'Background heartbeat'});
  await dialog.getByRole('button', {name: 'Start heartbeat'}).click();
  await expect(dialog.getByRole('button', {name: 'Stop heartbeat'})).toBeVisible();
  await page.goBack();
  await select.uncheck();
  await page.getByRole('button', {name: 'Heartbeat · 30s'}).click();
  const toggle = dialog.getByRole('switch', {name: 'Start at login'});
  await toggle.click();
  await expect(toggle).toBeChecked();
  await dialog.getByRole('button', {name: 'Stop heartbeat'}).click();
  await expect(dialog).toContainText('All hosts (3)');
  await expect(dialog.locator('.heartbeat-login')).toContainText('stage-api-01');
  await expect(toggle).toBeChecked();
  const changes = state.requests.filter(request => request.method === 'PUT');
  expect(changes).toHaveLength(1);
  expect(JSON.parse(changes[0].body!)).toEqual({enabled: true, started_at: expect.any(String)});
  assertClean(state);
});

test('heartbeat settings preview all 64 selected hosts and prevent an oversized batch', async ({page}) => {
  const inventory = Array.from({length: 65}, (_, i) => host(`worker-${i}`, `worker-id-${i}`));
  const state = await mockApi(page, false, false, inventory, true);
  await page.goto('/assets/');
  await page.getByRole('checkbox', {name: 'Select all visible hosts'}).check();
  const open = page.getByRole('button', {name: 'Heartbeat settings', exact: true});
  await expect(open).toBeDisabled();
  await expect(page.getByText('Select at most 64 hosts.')).toBeVisible();
  await page.getByRole('checkbox', {name: 'Select worker-0', exact: true}).uncheck();
  await open.click();
  const editor = page.getByRole('dialog', {name: 'Heartbeat settings', exact: true});
  await expect(editor.getByRole('listitem')).toHaveCount(64);
  await editor.getByRole('combobox', {name: 'Desktop notifications'}).selectOption('off');
  await editor.getByRole('button', {name: 'Apply to 64 hosts'}).click();
  await expect(editor).toHaveCount(0);
  const writes = state.requests.filter(request => request.method !== 'GET');
  expect(writes.map(pathOf)).toEqual(['/api/v1/heartbeat/policies']);
  const batch = JSON.parse(writes[0].body!);
  expect(batch.changes).toEqual({desktop_enabled: false});
  expect(batch.host_ids.sort()).toEqual(inventory.slice(1).map(item => item.id).sort());
  assertClean(state);
});

test('host notifications override defaults and conflicting edits refresh without replay', async ({page}) => {
  const state = await mockApi(page, false, false, hosts, true);
  await page.goto('/assets/');
  await page.getByRole('checkbox', {name: 'Select stage-api-01', exact: true}).check();
  const open = page.getByRole('button', {name: 'Heartbeat settings', exact: true});
  const editor = page.getByRole('dialog', {name: 'Heartbeat settings', exact: true});
  const toggle = editor.getByRole('combobox', {name: 'Offline and recovery alerts'});
  const save = editor.getByRole('button', {name: 'Save changes'});
  await open.click();
  await toggle.selectOption('on');
  state.setHostPolicy(hosts[1].id, {interval: 17});
  await save.click();
  await expect(editor).toContainText('Close and reopen');
  await expect(save).toBeDisabled();
  await editor.getByRole('button', {name: 'Cancel'}).click();
  await open.click();
  await expect(editor.getByLabel('Interval (seconds)')).toHaveValue('17');
  await toggle.selectOption('on');
  await save.click();
  await expect(editor).toHaveCount(0);
  state.sendAlert('offline');
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  const notice = page.locator('.heartbeat-notice');
  await expect(notice).toContainText('stage-api-01 · Offline');
  await open.click();
  await toggle.selectOption('off');
  await save.click();
  await expect(editor).toHaveCount(0);
  await expect(notice).toHaveCount(0);
  const writes = state.requests.filter(request => request.method !== 'GET');
  expect(writes.map(pathOf)).toEqual(Array(3).fill('/api/v1/heartbeat/policies'));
  expect(writes.map(request => JSON.parse(request.body!).policy_cursor)).toEqual(['0', '1', '2']);
  assertClean(state);
});

for (const width of [1440, 390]) {
test(`per-host heartbeat settings support partial batch updates and reset at ${width}px`, async ({page}, info) => {
  const state = await mockApi(page, false, false, hosts, true);
  await page.setViewportSize({width, height: 840});
  await page.goto('/assets/#/hosts/stage-api-01');
  const drawer = page.getByRole('dialog', {name: 'Host details stage-api-01'});
  const editor = page.getByRole('dialog', {name: 'Heartbeat settings', exact: true});
  await drawer.getByRole('button', {name: 'Heartbeat settings'}).click();
  await editor.getByRole('combobox', {name: 'Heartbeat interval', exact: true}).selectOption('custom');
  await editor.getByLabel('Interval (seconds)').fill('4');
  await expect(editor.getByRole('button', {name: 'Save changes'})).toBeDisabled();
  await editor.getByLabel('Interval (seconds)').fill('12');
  await editor.getByRole('combobox', {name: 'Offline and recovery alerts'}).selectOption('on');
  await editor.getByRole('combobox', {name: 'Desktop notifications'}).selectOption('off');
  await editor.getByRole('button', {name: 'Save changes'}).click();
  await expect(editor).toHaveCount(0);
  await expect(drawer).toContainText('Every 12s · 3 failures · Web alerts');
  await page.goto('/assets/#/hosts');
  for (const name of ['prod-web-01', 'stage-api-01']) {
    await page.getByRole('checkbox', {name: `Select ${name}`, exact: true}).check();
  }
  await page.getByRole('button', {name: 'Heartbeat settings', exact: true}).click();
  await expect(editor.getByRole('combobox', {name: 'Heartbeat interval', exact: true})).toHaveValue('keep');
  await editor.getByRole('combobox', {name: 'Failure threshold', exact: true}).selectOption('custom');
  await editor.getByLabel('Consecutive failures').fill('2');
  await expect(editor.getByRole('listitem').filter({hasText: 'stage-api-01'})).toContainText('Every 12s · 2 failures · Web alerts');
  await expect(editor.getByRole('listitem').filter({hasText: 'prod-web-01'})).toContainText('Service interval · 2 failures · Alerts off');
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`heartbeat-bulk-${width}.png`)});
  await editor.getByRole('button', {name: 'Apply to 2 hosts'}).click();
  await expect(editor).toHaveCount(0);
  await page.goForward();
  await expect(editor).toBeVisible();
  await expect(editor.getByRole('button', {name: 'Apply to 2 hosts'})).toBeDisabled();
  await page.goBack();
  await expect(editor).toHaveCount(0);
  await page.goto('/assets/#/hosts/stage-api-01');
  await drawer.getByRole('button', {name: 'Heartbeat settings'}).click();
  await expect(editor.getByLabel('Consecutive failures')).toHaveValue('2');
  await expect(editor.getByLabel('Interval (seconds)')).toHaveValue('12');
  await page.screenshot({path: info.outputPath(`heartbeat-single-${width}.png`)});
  await editor.getByRole('button', {name: 'Reset to defaults'}).click();
  await editor.getByRole('button', {name: 'Save changes'}).click();
  await expect(drawer).toContainText('Service interval · 3 failures · Alerts off');
  const writes = state.requests.filter(request => request.method !== 'GET');
  expect(writes.map(pathOf)).toEqual(Array(3).fill('/api/v1/heartbeat/policies'));
  expect(JSON.parse(writes[1].body!)).toEqual({host_ids: [hosts[0].id, hosts[1].id], changes: {failure_threshold: 2}, policy_cursor: '1'});
  expect(Object.values(JSON.parse(writes[2].body!).changes)).toEqual([null, null, null, null]);
  assertClean(state);
});

test(`alerts persist, notify once per transition and never replay on reload at ${width}px`, async ({page}, info) => {
  const state = await mockApi(page, false, false, hosts, true);
  await page.setViewportSize({width, height: 800});
  await page.goto('/assets/');
  const open = page.getByRole('button', {name: /Heartbeat · Off/});
  const dialog = page.getByRole('dialog', {name: 'Background heartbeat'});
  const showAlerts = async () => {
    await open.click();
    await dialog.getByRole('button', {name: /^Alerts/}).click();
  };
  await showAlerts();
  const enabled = dialog.getByRole('switch', {name: 'Offline and recovery alerts'});
  const desktop = dialog.getByRole('switch', {name: 'Desktop notifications'});
  const threshold = dialog.getByLabel('Consecutive failures');
  await expect(enabled).not.toBeChecked();
  await expect(desktop).toBeDisabled();
  await expect(threshold).toHaveValue('3');
  await threshold.fill('0');
  await expect(dialog.getByRole('button', {name: 'Apply'})).toBeDisabled();
  await expect(dialog.getByRole('alert')).toContainText('1 to 30');
  await threshold.fill('2');
  await dialog.getByRole('button', {name: 'Apply'}).click();
  await expect(dialog.getByRole('button', {name: 'Apply'})).toBeDisabled();
  await enabled.click();
  await expect(enabled).toBeChecked();
  await desktop.click();
  await expect(desktop).toBeChecked();
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  const poll = async () => {
    const result = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/heartbeat');
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await result;
  };
  state.sendAlert('offline');
  await poll();
  const notice = page.locator('.heartbeat-notice');
  await expect(notice).toContainText('stage-api-01 · Offline');
  await expect(notice).toContainText('2 consecutive checks');
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`offline-${width}.png`)});
  await notice.getByRole('button').click();
  await poll();
  await expect(notice).toHaveCount(0);
  await expect(open).toContainText('1 offline');
  state.sendAlert('recovered');
  await poll();
  await expect(notice).toContainText('stage-api-01 · Back online');
  await page.reload();
  await showAlerts();
  await expect(notice).toHaveCount(0);
  await expect(threshold).toHaveValue('2');
  await expect(desktop).toBeChecked();
  await expect(dialog.getByRole('listitem')).toHaveCount(2);
  await expect(dialog.getByRole('listitem').first()).toContainText('Back online');
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`alert-settings-${width}.png`)});
  await enabled.click();
  await expect(desktop).not.toBeChecked();
  const writes = state.requests.filter(request => request.method !== 'GET');
  expect(writes.map(pathOf)).toEqual(Array(4).fill('/api/v1/heartbeat/alerts'));
  expect(JSON.parse(writes[3].body!)).toEqual({enabled: false, failure_threshold: 2, desktop_enabled: false});
  assertClean(state);
});

test(`login switch saves a selection independently of start and stop at ${width}px`, async ({page}, info) => {
  const state = await mockApi(page, false, false, hosts, true);
  await page.setViewportSize({width, height: 800});
  await page.goto('/assets/');
  await page.getByRole('checkbox', {name: 'Select stage-api-01', exact: true}).check();
  expect(state.requests.some(request => pathOf(request).endsWith('/autostart'))).toBe(false);
  await page.getByRole('button', {name: 'Heartbeat · Off'}).click();
  const dialog = page.getByRole('dialog', {name: 'Background heartbeat'});
  const toggle = dialog.getByRole('switch', {name: 'Start at login'});
  await expect(toggle).not.toBeChecked();
  await dialog.getByLabel('Interval (seconds)').fill('15');
  await dialog.getByLabel('Timeout (seconds)').fill('18');
  await toggle.click();
  await expect(dialog.getByRole('alert')).toContainText('Timeout must fit');
  await expect(toggle).not.toBeChecked();
  await dialog.getByLabel('Timeout (seconds)').fill('4');
  await toggle.press('Space');
  await expect(toggle).toBeChecked();
  await expect(dialog.getByRole('alert')).toHaveCount(0);
  await expect(dialog.getByRole('button', {name: 'Start heartbeat'})).toBeEnabled();
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await page.goForward();
  await expect(toggle).toBeChecked();
  await expect(dialog.locator('.heartbeat-login')).toContainText('Every 15s');
  await expect(dialog.locator('.heartbeat-login')).toContainText('stage-api-01');
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`login-switch-${width}.png`)});
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  const writes = state.requests.filter(request => request.method !== 'GET');
  expect(writes.map(pathOf)).toEqual(Array(3).fill('/api/v1/heartbeat/autostart'));
  expect(JSON.parse(writes[1].body!)).toEqual({enabled: true, identifiers: [hosts[1].id], interval: 15, timeout: 4});
  expect(JSON.parse(writes[2].body!)).toEqual({enabled: false});
  assertClean(state);
});

test(`heartbeat updates one row without reloading hosts or replaying controls at ${width}px`, async ({page}, info) => {
  const state = await mockApi(page, false, false, hosts, true);
  await page.setViewportSize({width, height: 900});
  await page.goto('/assets/');
  await page.getByRole('checkbox', {name: 'Select stage-api-01', exact: true}).check();
  await page.getByRole('button', {name: 'Heartbeat · Off'}).click();
  const dialog = page.getByRole('dialog', {name: 'Background heartbeat'});
  await expect(dialog).toContainText('Selected hosts (1)');
  await expect(dialog).toContainText('stage-api-01');
  await dialog.getByLabel('Interval (seconds)').fill('10');
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`heartbeat-start-${width}.png`)});
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  await dialog.getByRole('button', {name: 'Start heartbeat'}).click();
  await expect(dialog).toContainText('Checking every 10 seconds');
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  const row = page.getByRole('row').filter({has: page.getByRole('button', {name: 'stage-api-01', exact: true})});
  await expect(row).toContainText('Online · 8 ms');
  await expect(row.locator('time')).toHaveText(/\d\d:\d\d:\d\d/);
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`heartbeat-live-${width}.png`)});
  await page.goForward();
  await dialog.getByRole('button', {name: 'Stop heartbeat'}).click();
  await expect(dialog.getByRole('button', {name: 'Start heartbeat'})).toBeVisible();
  const writes = state.requests.filter(request => request.method !== 'GET');
  expect(writes.map(pathOf)).toEqual(['/api/v1/heartbeat/start', '/api/v1/heartbeat/stop']);
  expect(JSON.parse(writes[0].body!)).toEqual({identifiers: [hosts[1].id], interval: 10, timeout: 5});
  expect(state.requests.filter(request => pathOf(request) === '/api/v1/hosts')).toHaveLength(1);
  assertClean(state);
});

test(`Slurm job restrictions show an expandable log and a local host choice at ${width}px`, async ({page}, info) => {
  const state = await mockApi(page, false, false, [host('login-01','login'), host('compute-01','compute',['login-01'])]);
  await page.setViewportSize({width, height: 820});
  await page.goto('/assets/');
  await page.getByRole('button', {name:'Run check compute-01'}).click();
  const notice = page.locator('.hosts-page > .check-failure');
  await expect(notice).toContainText('compute-01 · Slurm job required');
  await expect(notice).toContainText('choose a login node');
  await expect(page.getByText(/0 failing · 1 restricted/)).toBeVisible();
  await expect(notice.locator('pre')).toBeHidden();
  await expect(page.getByRole('combobox', {name:'Choose another host'})).toBeVisible();
  await assertNoPageOverflow(page);
  await page.screenshot({path:info.outputPath(`slurm-${width}.png`)});
  await notice.getByText('View diagnostic log').press('Enter');
  await expect(notice.locator('pre')).toBeVisible();
  await expect(notice.locator('pre')).toContainText('Access denied: user fixture');
  await assertNoPageOverflow(page);
  await page.screenshot({path:info.outputPath(`slurm-details-${width}.png`)});
  await page.getByRole('button',{name:'Hide details'}).click();
  await expect(notice.locator('details')).toHaveCount(0);
  await expect(notice).not.toContainText('fixture');
  expect(state.requests.filter(request => request.method !== 'GET').map(pathOf)).toEqual(['/api/v1/hosts/compute/test']);
  assertClean(state);
});

test(`a failed check offers a local choice and explicit default changes at ${width}px`, async ({page}, info) => {
  const state = await mockApi(page);
  await page.setViewportSize({width, height: 900});
  await page.goto('/assets/');
  await page.getByRole('button', {name: 'Run check stage-api-01'}).click();
  await page.getByRole('combobox', {name: 'Choose another host'}).selectOption(hosts[0].id);
  const dialog = page.getByRole('dialog', {name: 'Host details prod-web-01'});
  await expect(dialog.getByText('Last heartbeat', {exact: true})).toBeVisible();
  expect(state.requests.filter(request => request.method !== 'GET').map(pathOf)).toEqual(['/api/v1/hosts/host-two/test']);
  await dialog.getByRole('button', {name: 'Set as default'}).click();
  await expect(dialog.getByText('Default execution host')).toBeVisible();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`execution-default-${width}.png`)});
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await page.getByRole('combobox', {name: 'Filter by status'}).selectOption('default');
  await expect(page.locator('.host-row')).toHaveCount(1);
  await expect(page.locator('.host-row')).toContainText('prod-web-01');
  await page.goForward();
  await dialog.getByRole('button', {name: 'Clear default'}).click();
  await expect(dialog.getByRole('button', {name: 'Set as default'})).toBeVisible();
  expect(state.requests.filter(request => request.method !== 'GET').map(request => request.method)).toEqual(['POST','PUT','PUT']);
  assertClean(state);
});

test(`details hidden at ${width}px preserves Paper lanes and masks rather than removing metadata`, async ({page}, info) => {
  const state = await mockApi(page);
  await page.setViewportSize({width, height: 900});
  await page.goto('/assets/');
  const headers = page.getByRole('columnheader');
  await expect(headers).toHaveCount(7);
  const before = await headers.evaluateAll(nodes => nodes.map(node => ({label: node.textContent, width: node.getBoundingClientRect().width})));
  await page.getByRole('button', {name: 'Hide details', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Details hidden', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByLabel('Endpoint hidden')).toHaveCount(hosts.length);
  await expect(page.getByLabel('Credential hidden')).toHaveCount(hosts.length);
  expect(await headers.evaluateAll(nodes => nodes.map(node => ({label: node.textContent, width: node.getBoundingClientRect().width})))).toEqual(before);
  for (const value of [hosts[0].hostname, hosts[0].username, hosts[0].notes, hosts[0].geo.city, credential.label]) await expect(page.locator('main')).not.toContainText(value);
  await expect(page.getByRole('button', {name: `Copy SSH command ${hosts[0].alias}`, exact: true})).toBeDisabled();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`01-hosts-details-hidden-${width}.png`), fullPage: true});
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  assertClean(state);
});
}

for (const width of [1440, 390]) {
test(`explicit host info backfill at ${width}px preserves cheap checks and history`, async ({page}, info) => {
  const state = await mockApi(page, false, true);
  await page.setViewportSize({width, height: 900});
  await page.goto('/assets/');
  const row = page.getByRole('row').filter({has: page.getByRole('button', {name: hosts[0].alias, exact: true})});
  await expect(row).toContainText('OS unknown');
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  await page.getByRole('button', {name: `Run check ${hosts[0].alias}`, exact: true}).click();
  await expect(page.getByRole('status').filter({hasText: 'Connection checked'})).toBeVisible();
  await expect(row).toContainText('OS unknown');
  await page.getByRole('checkbox', {name: `Select ${hosts[0].alias}`, exact: true}).check();
  await page.getByRole('checkbox', {name: `Select ${hosts[1].alias}`, exact: true}).check();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`host-info-selection-${width}.png`), fullPage: true});
  await page.getByRole('button', {name: 'Collect host info', exact: true}).click();
  const results = page.getByRole('dialog', {name: 'Host info results', exact: true});
  await expect(results).toContainText('Host info collected');
  await expect(results).toContainText('Remote system probe timed out');
  await results.getByRole('button', {name: 'Close', exact: true}).click();
  await expect(results).toHaveCount(0);
  await expect(row).toContainText('Ubuntu 24.04 LTS');
  const writes = state.requests.filter(request => request.method === 'POST');
  expect(writes.map(request => request.path)).toEqual([`/api/v1/hosts/${encodeURIComponent(hosts[0].id)}/test`, '/api/v1/hosts/observe']);
  expect(JSON.parse(writes[1].body!)).toEqual({identifiers: [hosts[0].id, hosts[1].id], timeout: 8, concurrency: 4});
  await page.goForward();
  await expect(results).toBeVisible();
  expect(state.requests.filter(request => request.method === 'POST')).toHaveLength(2);
  assertClean(state);
});
}

test('Hide details suppresses active, delayed and keyboard-focus previews', async ({page}) => {
  const state = await mockApi(page);
  await page.goto('/assets/');
  const name = page.getByRole('button', {name: hosts[0].alias, exact: true});
  await name.hover();
  await expect(page.getByRole('tooltip')).toBeVisible();
  await page.getByRole('button', {name: 'Hide details', exact: true}).click();
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  await name.hover();
  await name.focus();
  await expect(name).not.toHaveAttribute('aria-describedby');
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  await expect(page.locator('main')).not.toContainText(hosts[0].hostname);
  await expect(page.locator('main')).not.toContainText(credential.label);
  await page.getByRole('button', {name: 'Show details', exact: true}).click();
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  assertClean(state);
});

test('inventory shortcuts preserve button and navigation activation and survive filtering', async ({page}) => {
  const state = await mockApi(page);
  await page.goto('/assets/');
  await expect(page.getByRole('heading', {name: 'Hosts', exact: true})).toBeVisible();
  await page.keyboard.press('ArrowDown');
  const check = page.getByRole('button', {name: `Run check ${hosts[0].alias}`, exact: true});
  await check.focus();
  await check.press('Enter');
  await expect(page.getByRole('status')).toContainText('Connection checked');
  expect(state.requests.filter(request => request.method !== 'GET')).toHaveLength(1);
  await page.getByRole('heading', {name: 'Hosts', exact: true}).click();
  await page.keyboard.press('ArrowDown');
  await page.getByRole('textbox', {name: 'Search hosts', exact: true}).fill(hosts[0].alias);
  await page.getByRole('heading', {name: 'Hosts', exact: true}).click();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await nav(page, 'Tags').focus();
  await nav(page, 'Tags').press('Enter');
  await expect(page.getByRole('heading', {name: 'Tags', exact: true})).toBeVisible();
  assertClean(state);
});

test('saved diagnosis and edit row pins remain functional', async ({page}) => {
  await page.addInitScript(() => localStorage.setItem('ssm.host-pins', JSON.stringify(['diagnose', 'edit'])));
  const state = await mockApi(page);
  await page.goto('/assets/');
  await page.getByRole('button', {name: `Run full diagnosis ${hosts[0].alias}`, exact: true}).click();
  const diagnosis = page.getByRole('dialog', {name: `Diagnosis · ${hosts[0].alias}`, exact: true});
  await expect(diagnosis).toBeVisible();
  await diagnosis.getByRole('button', {name: 'Close', exact: true}).click();
  await page.getByRole('button', {name: `Edit host ${hosts[0].alias}`, exact: true}).click();
  await expect(page.getByRole('dialog', {name: `Edit ${hosts[0].alias}`, exact: true})).toBeVisible();
  expect(state.requests.filter(request => request.method !== 'GET').map(request => request.path))
    .toEqual([`/api/v1/hosts/${encodeURIComponent(hosts[0].id)}/diagnose`]);
  assertClean(state);
});

test('unbound credentials can be tested and timeout checkpoints stay unconfirmed', async ({page}, info) => {
  const state = await mockApi(page);
  const probes: unknown[] = [];
  await page.route('**/api/v1/hosts', route => route.fulfill({contentType: 'application/json', body: JSON.stringify(
    hosts.map(value => ({...value, credential_id: null, credential_kind: null, credential_label: null})),
  )}));
  await page.route(`**/api/v1/credentials/${credential.id}/test`, route => {
    expect(route.request().method()).toBe('POST');
    expect(route.request().headers()['x-csrf-token']).toBe(runtime.csrf);
    probes.push(route.request().postDataJSON());
    return route.fulfill({contentType: 'application/x-ndjson',
      body: JSON.stringify({type: 'result', result: {ok: false, error_code: 'timeout', message: 'Credential authentication exceeded its deadline.',
        latency_ms: 8000, checked_at: observed, host_id: hosts[0].id, host_alias: hosts[0].alias, credential_id: credential.id, method: null, stages: []}}) + '\n'});
  });
  await page.goto('/assets/#/credentials');
  const open = page.getByRole('button', {name: 'Test on host…', exact: true});
  await expect(open).toBeEnabled();
  await open.click();
  const dialog = page.getByRole('dialog', {name: `Test ${credential.label}`, exact: true});
  await expect(dialog.getByText('Not run yet', {exact: true})).toBeVisible();
  expect(probes).toEqual([]);
  await dialog.getByRole('button', {name: 'Run test', exact: true}).click();
  await expect(dialog.getByText('Credential authentication exceeded its deadline.', {exact: true})).toBeVisible();
  await expect(dialog.locator('.test-step.ok')).toHaveCount(0);
  await expect(dialog.getByText('Not confirmed', {exact: true})).toHaveCount(3);
  await expect(dialog.getByText(/rejected for user|ssh-copy-id/)).toHaveCount(0);
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath('credential-timeout.png'), fullPage: true});
  expect(probes).toEqual([{host_id: hosts[0].id, timeout: 8}]);
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  assertClean(state);
});

for (const width of [390, 1440]) test(`keyboard tasks, scoped actions and filters at ${width}px`, async ({page}, info) => {
  await page.setViewportSize({width, height: 920});
  const state = await mockApi(page);
  await page.goto('/assets/#/hosts');
  const press = async (control: Locator) => {await control.focus(); await page.keyboard.press('Enter');};
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  const tableFits = async (selector: string) => {
    await assertNoPageOverflow(page);
    const area = page.locator(selector).first();
    await expect(area).toBeVisible();
    expect(await area.evaluate(node => node.scrollWidth - node.clientWidth), selector).toBeLessThanOrEqual(2);
  };
  await press(button('Add host'));
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByLabel('Alias', {exact: true})).toBeFocused();
  await page.keyboard.type('dev-worker');
  await page.keyboard.press('Tab');
  await page.keyboard.type('worker.example.invalid');
  await page.keyboard.press('Tab');
  await page.keyboard.type('dev');
  await press(button('Save host'));
  await expect(dialog).toHaveCount(0);
  await expect(button('dev-worker')).toBeVisible();
  await tableFits('.host-table-region');
  for (const item of hosts.slice(0, 2)) {
    const box = page.getByRole('checkbox', {name: 'Select ' + item.alias, exact: true});
    await box.focus();
    await page.keyboard.press('Space');
  }
  await press(button('Edit tags'));
  await dialog.getByLabel('Tags · comma separated').focus();
  await page.keyboard.type('compute, lab');
  await expect(dialog.getByRole('listitem')).toHaveCount(2);
  await press(button('Replace tags'));
  await expect(dialog.getByRole('status')).toContainText('2 changed');
  await press(button('Done'));
  await expect(dialog).toHaveCount(0);
  await press(button('Clear selection'));
  await page.keyboard.press('f');
  await expect(page.getByRole('button', {name: /^All 4/})).toBeFocused();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  await press(page.locator('.saved-filters summary'));
  await press(button('Save filter'));
  await expect(button('Saved')).toBeDisabled();
  await press(page.locator('.saved-filters summary'));
  await press(button('More actions for prod-web-01'));
  await press(button('Connect…'));
  await expect(dialog).toContainText('hoploom connect prod-web-01');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await press(button('More actions for prod-web-01'));
  await press(button('Run command…'));
  await expect(dialog).toContainText('hoploom exec prod-web-01 -- uptime');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await press(button('prod-web-01'));
  await press(dialog.getByRole('link', {name: 'Tunnels'}));
  await expect(page.getByText('port-prod-web-01')).toBeVisible();
  await expect(page.getByText('port-stage-api-01')).toHaveCount(0);
  await tableFits('.ports-table');
  await page.goBack();
  await press(dialog.getByRole('link', {name: 'Audit'}));
  await page.getByLabel('Filter by result').focus();
  await page.keyboard.press('f');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('cell', {name: 'timeout'})).toBeVisible();
  await expect(page.getByLabel('Filter by result')).toHaveValue('failed');
  await tableFits('.audit-table');
  await page.screenshot({path: info.outputPath(`audit-${width}.png`)});
  await page.goBack();
  expect(state.requests.filter(r => r.method !== 'GET').map(pathOf)).toEqual(['/api/v1/hosts', '/api/v1/hosts/tags']);
  await press(dialog.getByRole('button', {name: 'Browse files'}));
  await expect(button('Download README.md')).toBeEnabled();
  await tableFits('.files-table-wrap');
  const row = button('Download README.md').locator('xpath=ancestor::tr');
  expect(await row.locator('.files-name strong').evaluate(node => node.clientWidth >= node.scrollWidth)).toBe(true);
  expect(await button('Download README.md').evaluate(node => node.getBoundingClientRect().right <= node.closest('td')!.getBoundingClientRect().right)).toBe(true);
  await page.screenshot({path: info.outputPath(`files-${width}.png`)});
  const download = page.waitForEvent('download');
  await press(button('Download README.md'));
  expect((await download).suggestedFilename()).toBe('README.md');
  assertClean(state);
});

test('a slow check can be canceled locally without replay', async ({page}) => {
  const state = await mockApi(page);
  let attempts = 0;
  let release!: () => void;
  const pending = new Promise<void>(resolve => {release = resolve;});
  await page.route('**/hosts/*/test', async route => {attempts++; await pending; await route.abort().catch(() => {});});
  await page.goto('/assets/#/hosts');
  try {
    await page.getByRole('button', {name: 'Run check prod-web-01'}).click();
    await expect.poll(() => attempts).toBe(1);
    await page.getByRole('button', {name: 'Cancel check'}).click();
    await expect(page.getByText(/Canceled locally/)).toBeVisible({timeout: 2000});
    await expect(page.getByRole('button', {name: 'Run check prod-web-01'})).toBeEnabled();
    expect(attempts).toBe(1);
  } finally {release();}
  assertClean(state);
});

async function assertNoPageOverflow(page: Page) {
  const bounds = await page.evaluate(() => ({width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
    overflowing: [...document.querySelectorAll<HTMLElement>('main,header,section,aside,form,.modal')]
      .filter(element => element.getBoundingClientRect().right > innerWidth + 1)
      .map(element => ({tag: element.tagName, class: element.className, right: Math.round(element.getBoundingClientRect().right)}))}));
  expect(bounds.scrollWidth, JSON.stringify(bounds.overflowing)).toBeLessThanOrEqual(bounds.width);
}

async function assertFocusTrap(page: Page, dialog: Locator) {
  const focusables = dialog.locator('button:not([disabled]),input:not([disabled]):not([type=hidden]),select:not([disabled]),textarea:not([disabled]),a[href],[tabindex="0"]').filter({visible: true});
  await focusables.last().focus();
  await page.keyboard.press('Tab');
  await expect(focusables.first()).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(focusables.last()).toBeFocused();
}

async function closeWithEscape(page: Page, dialog: Locator, launcher: Locator) {
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(launcher).toBeFocused();
  await expect.poll(() => page.evaluate(() => new URLSearchParams(location.hash.split('?')[1] || '').getAll('dialog').length)).toBe(0);
}

for (const width of [1440, 1024, 820, 640]) {
test(`all six views at ${width}px use the v1 contract and local host details stay read-only`, async ({page}, info) => {
  const recent = new Date(Date.now() - 60_000).toISOString();
  const examples = [
    {...hosts[0], notes: 'Primary web server', last_test_at: recent, last_success_at: recent},
    {...hosts[1], notes: 'API release checks via the jump host'},
    {...hosts[2], notes: 'Build runner', last_test_at: recent, last_success_at: recent, last_test_latency_ms: 18},
    {...host('gpu-worker-01', 'worker'), notes: 'Model training'},
    {...host('prod-web-02', 'web-two'), notes: 'Secondary web server', last_test_at: recent, last_success_at: recent},
  ];
  const state = await mockApi(page, false, false, examples, true);
  await page.setViewportSize({width, height: 900});
  await page.goto('/assets/');
  await expect(page.getByRole('heading', {name: 'Hosts', exact: true})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Heartbeat · Off'})).toBeVisible();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`01-hosts-${width}.png`), fullPage: true});
  await page.getByRole('button', {name: 'prod-web-01', exact: true}).hover();
  await expect(page.getByRole('tooltip')).toBeVisible();
  await page.screenshot({path: info.outputPath(`01b-host-preview-${width}.png`), fullPage: false});
  await page.getByRole('button', {name: 'prod-web-01', exact: true}).click();
  const detail = page.getByRole('dialog', {name: 'Host details prod-web-01'});
  await expect(detail.getByRole('heading', {name: 'Route'})).toBeVisible();
  await expect(detail.getByText('SHA256:browser-fixture')).toBeVisible();
  await expect(detail.getByText('Application root')).toBeVisible();
  expect(state.requests.filter(request => request.method !== 'GET')).toEqual([]);
  expect(state.requests.some(request => /\/(?:test|observe|diagnose|upload|download)(?:\?|$)/.test(request.path))).toBe(false);
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`02-host-details-${width}.png`), fullPage: true});
  await detail.locator('.drawer-body').evaluate(node => {node.scrollTop = node.scrollHeight;});
  await page.screenshot({path: info.outputPath(`02b-host-details-system-${width}.png`), fullPage: true});
  await detail.locator('.drawer-body').evaluate(node => {node.scrollTop = 0;});
  await assertFocusTrap(page, detail);
  await closeWithEscape(page, detail, page.getByRole('button', {name: 'prod-web-01', exact: true}));
  await page.goto('/assets/#/files');
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Download backup.tar.gz'})).toBeDisabled();
  await expect(page.getByRole('button', {name: 'Download current'})).toBeDisabled();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`03-files-${width}.png`), fullPage: true});
  await nav(page, 'Tags').click();
  await expect(page.getByRole('heading', {name: 'Tags', exact: true})).toBeVisible();
  await expect(page.getByRole('heading', {name: 'production', exact: true})).toBeVisible();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`04-tags-${width}.png`), fullPage: true});
  await nav(page, 'Skills').click();
  await expect(page.getByRole('heading', {name: 'Skill Library', exact: true})).toBeVisible();
  await expect(page.getByRole('heading', {name: 'production-operations', exact: true})).toBeVisible();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`05-skills-${width}.png`), fullPage: true});
  await nav(page, 'Credentials').click();
  await expect(page.getByRole('heading', {name: 'Credentials', exact: true})).toBeVisible();
  await expect(page.getByRole('heading', {name: 'Deployment key', exact: true})).toBeVisible();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`06-credentials-${width}.png`), fullPage: true});
  assertClean(state);
});

test(`key dialogs at ${width}px contain keyboard focus and close with Escape`, {tag: '@webkit'}, async ({page}, info) => {
  const state = await mockApi(page);
  await page.setViewportSize({width, height: 900});
  await page.goto('/assets/');
  await expect(page.getByRole('heading', {name: 'Hosts', exact: true})).toBeVisible();
  const inspect = async (name: string, launcher: Locator, title: string, ready?: () => Promise<void>) => {
    await launcher.click();
    const dialog = page.getByRole('dialog', {name: title, exact: true});
    await expect(dialog).toBeVisible();
    if (ready) await ready();
    await assertNoPageOverflow(page);
    expect(await page.locator('input[type=password]').evaluateAll(nodes => nodes.every(node => !(node as HTMLInputElement).value))).toBe(true);
    await page.screenshot({path: info.outputPath(`${name}-${width}.png`), fullPage: true});
    await assertFocusTrap(page, dialog);
    await closeWithEscape(page, dialog, launcher);
  };
  await inspect('07-add-host', page.getByRole('button', {name: 'Add host', exact: true}), 'Add host');
  await inspect('08-import-hosts', page.getByRole('button', {name: 'Import SSH config', exact: true}), 'Import OpenSSH configuration');
  await page.getByRole('button', {name: 'prod-web-01', exact: true}).click();
  const detail = page.getByRole('dialog', {name: 'Host details prod-web-01', exact: true});
  await expect(detail.getByText('Application root', {exact: true})).toBeVisible();
  await inspect('09-assign-skills', detail.getByRole('button', {name: 'Attach', exact: true}), 'Skills for prod-web-01',
    async () => {await expect(page.getByRole('dialog', {name: 'Skills for prod-web-01', exact: true}).getByRole('checkbox', {name: /^production-operations/})).toBeVisible();});
  await expect(detail).toBeVisible();
  await closeWithEscape(page, detail, page.getByRole('button', {name: 'prod-web-01', exact: true}));
  await page.goto('/assets/#/files');
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  await inspect('10-file-host-switcher', page.getByRole('button', {name: 'Switch file host', exact: true}), 'Switch file host');
  await inspect('11-save-directory', page.getByRole('button', {name: '☆ Save path', exact: true}), 'Save path');
  await page.getByLabel('Upload file').setInputFiles({name: 'report.txt', mimeType: 'text/plain', buffer: Buffer.from('browser-smoke')});
  // A conflict waits in the app-wide transfer dock, not in a modal.
  const transfers = page.getByRole('region', {name: 'Transfers', exact: true});
  await expect(transfers.getByText('Already exists', {exact: true})).toBeVisible();
  await expect(transfers.getByRole('textbox', {name: 'New filename'})).toHaveValue('report.txt');
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`12-upload-conflict-${width}.png`), fullPage: true});
  await transfers.getByRole('button', {name: 'Cancel upload report.txt', exact: true}).click();
  await transfers.getByRole('button', {name: 'Clear finished transfers', exact: true}).click();
  await expect(transfers).toHaveCount(0);
  await nav(page, 'Tags').click();
  await expect(page.getByRole('heading', {name: 'production', exact: true})).toBeVisible();
  await inspect('13-new-tag', page.getByRole('button', {name: 'New tag', exact: true}), 'New tag');
  await nav(page, 'Skills').click();
  await expect(page.getByRole('heading', {name: 'production-operations', exact: true})).toBeVisible();
  await inspect('14-register-skill', page.getByRole('button', {name: 'Register skill', exact: true}), 'Register local skill');
  await nav(page, 'Credentials').click();
  await expect(page.getByRole('heading', {name: 'Deployment key', exact: true})).toBeVisible();
  await inspect('15-test-credential', page.getByRole('button', {name: 'Test on host…', exact: true}), 'Test Deployment key',
    async () => {
      const dialog = page.getByRole('dialog', {name: 'Test Deployment key', exact: true});
      await expect(dialog.getByText('TCP connect 203.0.113.4:22')).toBeVisible();
      await dialog.getByRole('button', {name: 'Run test', exact: true}).click();
      await expect(dialog.getByText('Failed after 0.4 s')).toBeVisible();
      await expect(dialog.getByText('Public key rejected for user “deploy”')).toBeVisible();
      await expect(dialog.getByText('ssh-copy-id -i /fixture/keys/deploy_ed25519.pub deploy@203.0.113.4')).toBeVisible();
    });
  await inspect('16-delete-credential', page.getByRole('button', {name: 'Delete', exact: true}), 'Delete “Deployment key”?',
    async () => {
      const dialog = page.getByRole('dialog', {name: 'Delete “Deployment key”?', exact: true});
      await expect(dialog.getByText(/3 hosts use this credential/)).toBeVisible();
      await dialog.getByRole('textbox', {name: 'Type the label to confirm'}).fill('Deployment key');
      await expect(dialog.getByRole('button', {name: 'Delete credential', exact: true})).toBeEnabled();
    });
  await inspect('17-new-credential', page.getByRole('button', {name: 'Add credential', exact: true}), 'Add credential',
    async () => {
      const dialog = page.getByRole('dialog', {name: 'Add credential', exact: true});
      await expect(dialog.getByRole('radio', {name: /Private key file/})).toBeChecked();
      await dialog.getByRole('textbox', {name: 'Label'}).fill('ci-runner');
    });
  // Deliberate writes only. The precise-metadata probe is a read that happens
  // to use POST, so it is excluded rather than silently counted as an action.
  const actions = state.requests.filter(value => value.method !== 'GET' && !value.path.endsWith('/files/metadata'));
  expect(actions).toHaveLength(2);
  expect(actions[0].path).toMatch(/\/upload\?transfer_id=[0-9a-f]{32}$/);
  expect(actions[1].path).toMatch(/\/test$/);
  assertClean(state);
});
}

test('linked remote paths, filtering and explicit overwrite preserve the original host', async ({page}) => {
  const state = await mockApi(page);
  const directory = '/srv/space #&?中';
  await page.goto(`/assets/#/files/${encodeURIComponent(hosts[0].id)}?path=${encodeURIComponent(directory)}`);
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  // A record keeps "pathname?query", so match the endpoint, not the whole path.
  const isListing = (value: string) => new URL(`http://fixture${value}`).pathname.endsWith('/files');
  const listings = state.requests.filter(value => isListing(value.path));
  expect(new URL(`http://fixture${listings[0]!.path}`).searchParams.get('path')).toBe(directory);
  await page.getByRole('textbox', {name: 'Filter this folder'}).fill('README');
  await expect(page.getByRole('button', {name: 'README.md', exact: true})).toBeVisible();
  await expect(page.getByRole('button', {name: 'app.py', exact: true})).toHaveCount(0);
  // The filter request is a listing, not the precise-metadata probe.
  expect(new URL(`http://fixture${state.requests.filter(value => isListing(value.path)).at(-1)!.path}`).searchParams.get('name_filter')).toBe('README');
  await page.getByLabel('Upload file').setInputFiles({name: 'report.txt', mimeType: 'text/plain', buffer: Buffer.from('browser-smoke')});
  const transfers = page.getByRole('region', {name: 'Transfers'});
  await expect(transfers.getByText('Already exists', {exact: true})).toBeVisible();
  await expect(transfers.getByRole('link', {name: `${hosts[0].alias}:${directory}`, exact: true})).toBeVisible();
  expect(state.requests.filter(value => pathOf(value).endsWith('/upload'))).toHaveLength(1);
  await transfers.getByRole('button', {name: 'Overwrite this file'}).click();
  await expect(transfers.getByText('Uploaded · 13 B', {exact: true})).toBeVisible();
  const uploads = state.requests.filter(value => pathOf(value).endsWith('/upload'));
  expect(uploads).toHaveLength(2);
  expect(uploads.every(value => pathOf(value) === `/api/v1/hosts/${encodeURIComponent(hosts[0].id)}/upload`)).toBe(true);
  expect(new Set(uploads.map(value => value.path)).size).toBe(2);
  expect(uploads[0].body).toContain('name="overwrite"\r\n\r\nfalse');
  expect(uploads[1].body).toContain('name="overwrite"\r\n\r\ntrue');
  expect(uploads[1].body).toContain(`${directory}/report.txt`);
  assertClean(state);
});

test('saved directory CRUD reaches encoded APIs with CSRF', async ({page}) => {
  const state = await mockApi(page);
  await page.goto('/assets/#/files');
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  await page.getByRole('button', {name: '☆ Save path'}).click();
  const editor = page.getByRole('dialog', {name: 'Save path', exact: true});
  await editor.getByRole('textbox', {name: 'Label', exact: true}).fill('Acceptance logs');
  await editor.getByRole('textbox', {name: 'Remote path', exact: true}).fill('/var/log/acceptance #&?中');
  await editor.getByRole('button', {name: 'Save path', exact: true}).click();
  await expect(editor).toHaveCount(0);
  await page.getByRole('button', {name: 'Edit saved path Acceptance logs'}).click();
  const edit = page.getByRole('dialog', {name: 'Edit saved path'});
  await edit.getByRole('textbox', {name: 'Label', exact: true}).fill('Acceptance archive');
  await edit.getByRole('button', {name: 'Save path', exact: true}).click();
  await expect(edit).toHaveCount(0);
  await page.getByRole('button', {name: /Acceptance archive \/var\/log\/acceptance/}).click();
  await expect.poll(() => state.requests.some(value => value.path.endsWith('/paths/saved%2F%235/used'))).toBe(true);
  await page.getByRole('button', {name: 'Delete saved path Acceptance archive'}).click();
  const confirm = page.getByRole('dialog', {name: 'Delete saved path'});
  await confirm.getByRole('button', {name: 'Delete saved path'}).click();
  await expect(confirm).toHaveCount(0);
  await expect(page.getByRole('button', {name: 'Delete saved path Acceptance archive'})).toHaveCount(0);
  expect(state.requests.some(value => value.method === 'PATCH' && value.path.endsWith('/paths/saved%2F%235'))).toBe(true);
  expect(state.requests.some(value => value.method === 'DELETE' && value.path.endsWith('/paths/saved%2F%235'))).toBe(true);
  assertClean(state);
});

test('Files has collapsed and focus layouts without page overflow', async ({page}, info) => {
  const state = await mockApi(page);
  await page.setViewportSize({width: 1024, height: 900});
  await page.goto('/assets/#/files');
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  await expect(page.getByRole('complementary', {name: 'Saved paths'})).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({path: info.outputPath('files-1024-collapsed.png'), fullPage: true});
  await page.getByRole('button', {name: 'Toggle saved paths panel', exact: true}).click();
  await expect(page.getByRole('complementary', {name: 'Saved paths'})).toBeVisible();
  await page.getByRole('button', {name: 'Focus', exact: true}).click();
  await expect(page.getByRole('navigation', {name: 'Primary navigation'})).toBeHidden();
  await expect(page.getByRole('complementary', {name: 'Saved paths'})).toBeHidden();
  // Regression guard: Focus must expand main to the full viewport width instead of collapsing into the 56px rail column.
  const focusWidth = await page.locator('main').evaluate(node => ({main: node.getBoundingClientRect().width, viewport: innerWidth}));
  expect(focusWidth.main).toBeGreaterThanOrEqual(focusWidth.viewport - 2);
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  await page.screenshot({path: info.outputPath('files-1024-focus.png'), fullPage: true});
  await page.keyboard.press('Escape');
  await expect(page.getByRole('navigation', {name: 'Primary navigation'})).toBeVisible();
  await expect(nav(page, 'Files')).toHaveAttribute('aria-current', 'page');
  await page.setViewportSize({width: 390, height: 844});
  await page.screenshot({path: info.outputPath('files-390.png'), fullPage: true});
  const mobile = await page.evaluate(() => ({width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
    overflowing: [...document.querySelectorAll<HTMLElement>('*')].filter(element => element.getBoundingClientRect().right > innerWidth && getComputedStyle(element).overflowX === 'visible').map(element => ({class: element.className, width: element.getBoundingClientRect().width})).slice(0, 12)}));
  expect(mobile.scrollWidth, JSON.stringify(mobile.overflowing)).toBeLessThanOrEqual(mobile.width);
  assertClean(state);
});

test('restored and deleted file routes never read another host', async ({page}) => {
  const state = await mockApi(page);
  await page.goto('/assets/#/hosts');
  await page.getByRole('button', {name: 'Browse files prod-web-01', exact: true}).click();
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  const listing = () => state.requests.filter(row => pathOf(row).endsWith('/files'));
  expect(listing()).toHaveLength(1);
  await expect.poll(() => page.evaluate(() => history.state?.ssmFileVisit)).toBe(true);
  await nav(page, 'Hosts').click();
  await expect(page.getByRole('heading', {name: 'Hosts', exact: true})).toBeVisible();
  await page.goBack();
  await expect(page.getByText(/History restored this view/)).toBeVisible();
  expect(listing()).toHaveLength(1);
  await page.getByRole('button', {name: 'Browse files', exact: true}).click();
  await expect.poll(() => listing().length).toBe(2);
  await page.goto('/assets/#/files/deleted-id');
  await expect(page.getByText(/This file host is unavailable/)).toBeVisible();
  expect(listing()).toHaveLength(2);
  assertClean(state);
});

test('dialog Back and Forward never replay transfers or touch the transfer dock', async ({page}) => {
  const state = await mockApi(page);
  await page.goto('/assets/#/files');
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  await page.getByRole('button', {name: 'Switch file host'}).click();
  const switcher = page.getByRole('dialog', {name: 'Switch file host'});
  await expect(switcher).toBeVisible();
  await page.goBack(); await expect(switcher).toHaveCount(0);
  await page.goForward(); await expect(switcher).toBeVisible();
  // History navigation issues no action. The precise-metadata probe is a read
  // that happens to use POST; it is counted separately so that this stays a
  // real assertion rather than an allowlist that hides a replayed transfer.
  const actions = () => state.requests.filter(value => value.method !== 'GET' && !value.path.endsWith('/files/metadata'));
  expect(actions()).toHaveLength(0);
  expect(state.requests.filter(value => value.path.endsWith('/files/metadata')).length).toBeLessThanOrEqual(1);
  await switcher.getByRole('button', {name: 'Close', exact: true}).click();
  await page.getByRole('button', {name: 'New file tab'}).click();
  const newTab = page.getByRole('dialog', {name: 'Open a file tab'});
  await expect(newTab).toBeVisible();
  await page.keyboard.press('Escape'); await expect(newTab).toHaveCount(0);
  await page.getByLabel('Upload file').setInputFiles({name: 'back-forward.txt', mimeType: 'text/plain', buffer: Buffer.from('browser-smoke')});
  const transfers = page.getByRole('region', {name: 'Transfers'});
  const pending = transfers.getByRole('listitem').filter({hasText: 'back-forward.txt'});
  await expect(pending.getByText('Already exists', {exact: true})).toBeVisible();
  // Transfer records never enter the URL, so history cannot restore or replay one.
  expect(page.url()).not.toContain('back-forward');
  await page.getByRole('button', {name: 'Switch file host'}).click();
  await page.goBack(); await expect(switcher).toHaveCount(0);
  await page.goForward(); await expect(switcher).toBeVisible();
  await page.keyboard.press('Escape'); await expect(switcher).toHaveCount(0);
  await expect(pending.getByText('Already exists', {exact: true})).toBeVisible();
  expect(state.requests.filter(value => pathOf(value).endsWith('/upload'))).toHaveLength(1);
  await pending.getByRole('button', {name: 'Cancel upload back-forward.txt', exact: true}).click();
  await expect(pending.getByText('Canceled', {exact: true})).toBeVisible();
  await page.getByLabel('Upload file').setInputFiles({name: 'rapid-reopen.txt', mimeType: 'text/plain', buffer: Buffer.from('browser-smoke')});
  const reopened = transfers.getByRole('listitem').filter({hasText: 'rapid-reopen.txt'});
  await expect(reopened.getByText('Already exists', {exact: true})).toBeVisible();
  await expect(reopened.getByRole('link', {name: 'prod-web-01:/srv/app', exact: true})).toBeVisible();
  expect(state.requests.filter(value => pathOf(value).endsWith('/upload'))).toHaveLength(2);
  assertClean(state);
});

for (const width of [1440, 390]) {
test(`first connection reviews import, creates an agent identity and checks only on request at ${width}px`, async ({page}, info) => {
  const state = await mockApi(page, true, false, [host('home', 'imported-home')]);
  const writes = () => state.requests.filter(item => item.method !== 'GET');
  await page.setViewportSize({width, height: 800});
  await page.goto('/assets/');
  await expect(page.getByText('Import personal hosts')).toBeVisible();
  await assertNoPageOverflow(page);
  await page.screenshot({path: info.outputPath(`first-host-${width}.png`)});
  await page.getByText('Import personal hosts').click();
  const apply = page.getByRole('button', {name: 'Import hosts', exact: true});
  await expect(apply).toBeDisabled();
  await page.getByRole('button', {name: 'Preview', exact: true}).click();
  await expect(apply).toBeEnabled();
  await apply.click();
  await page.getByRole('link', {name: 'Review host'}).click();
  const drawer = page.getByRole('dialog', {name: 'Host details home'});
  await drawer.getByRole('button', {name: 'choose a credential'}).click();
  await page.getByRole('button', {name: 'New credential'}).click();
  const create = page.getByRole('dialog', {name: 'Add credential', exact: true});
  await create.getByText('SSH agent', {exact: true}).click();
  await create.getByLabel('Label', {exact: true}).fill('Local agent');
  await create.getByRole('button', {name: 'Add credential'}).click();
  await expect(create).toHaveCount(0);
  await expect(page.getByRole('combobox', {name: 'Credential', exact: true})).toHaveValue('agent');
  await page.getByRole('button', {name: 'Save host'}).click();
  await expect(drawer.getByText('Identity selected.', {exact: false})).toBeVisible();
  expect(writes().map(pathOf)).toEqual(['/api/v1/import/preview', '/api/v1/import/apply', '/api/v1/credentials', '/api/v1/hosts/imported-home']);
  expect(JSON.parse(writes()[3].body!)).toEqual({credential_id: 'agent'});
  await drawer.getByRole('button', {name: 'Run check', exact: true}).click();
  await expect(drawer).toContainText('Online');
  expect(writes().filter(r => pathOf(r).endsWith('/test'))).toHaveLength(1);
  await assertNoPageOverflow(page);
  assertClean(state);
});
}

test('empty workspace shows useful states across every primary page', async ({page}) => {
  const state = await mockApi(page, true);
  await page.goto('/assets/');
  await expect(page.getByRole('heading', {name: 'Your servers, in one place'})).toBeVisible();
  await page.goto('/assets/#/files');
  await expect(page.getByRole('heading', {name: 'No hosts yet', exact: true})).toBeVisible();
  for (const [label, heading] of [['Tags', 'Create your first tag'],
    ['Skills', 'Bring your host instructions together'], ['Plugins', 'Select a plugin'], ['Credentials', 'Add your first identity']]) {
    await nav(page, label).click(); await expect(page.getByRole('heading', {name: heading, exact: true})).toBeVisible();
  }
  assertClean(state);
});

test('large inventory keeps rows bounded through scrolling, keyboard navigation and privacy search', async ({page}, testInfo) => {
  const inventory = Array.from({length: 10_000}, (_, index) => ({...host(`node-${String(index).padStart(5, '0')}`, `large-${index}`), tags: [index % 2 ? 'production' : 'testing']}));
  const state = await mockApi(page, false, false, inventory);
  await page.goto('/assets/');
  const table = page.getByRole('table', {name: 'Hosts'}), rows = table.locator('.host-row');
  await expect(table).toHaveAttribute('aria-rowcount', '10001');
  await expect(rows).not.toHaveCount(0);
  expect(await rows.count()).toBeLessThan(50);
  await table.evaluate(element => {element.scrollTop = 58 * 5000;});
  await expect(table.getByRole('button', {name: 'node-05000', exact: true})).toBeVisible();
  expect(await rows.count()).toBeLessThan(50);
  await page.keyboard.press('ArrowUp');
  await expect(table.locator('.cursor')).toHaveAttribute('data-host', 'node-09999');
  await expect(table.getByRole('button', {name: 'node-09999', exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Tag', exact: true}).click();
  await expect(table).toHaveAttribute('aria-rowcount', '10003');
  await page.getByRole('textbox', {name: 'Search hosts'}).fill('node-05000.example.invalid');
  await expect(table.getByRole('button', {name: 'node-05000', exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Hide details', exact: true}).click();
  await expect(page.getByRole('heading', {name: 'No matching hosts'})).toBeVisible();
  await page.getByRole('textbox', {name: 'Search hosts'}).fill('node-05000');
  await expect(page.getByRole('button', {name: 'node-05000', exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Show details', exact: true}).click();
  await page.getByRole('textbox', {name: 'Search hosts'}).fill('');
  await expect(table).toHaveAttribute('aria-rowcount', '10003');
  await table.evaluate(element => {element.scrollTop = 0;});
  await expect(table.getByRole('button', {name: 'node-00000', exact: true})).toBeVisible();
  const dimensions = await table.evaluate(element => {
    const group = element.querySelector('.group-row')!.getBoundingClientRect();
    const first = element.querySelector('.host-row')!.getBoundingClientRect();
    const next = element.querySelectorAll('.host-row')[1].getBoundingClientRect();
    return {headerGap: first.top - group.bottom, rowGap: next.top - first.bottom};
  });
  expect(dimensions).toEqual({headerGap: 0, rowGap: 0});
  expect(await rows.count()).toBeLessThan(50);
  await page.screenshot({path: testInfo.outputPath('large-hosts.png')});
  expect(state.requests.every(request => request.method === 'GET' && /^\/api\/v1\/(runtime|hosts|credentials)$/.test(request.path))).toBe(true);
  assertClean(state);
});

test('Plugins hub, host Services card, and explicit file preview work without implicit remote calls', async ({page}) => {
  const state = await mockApi(page);
  await page.goto('/assets/');
  await nav(page, 'Plugins').click();
  await expect(page.getByRole('heading', {name: 'Plugins', exact: true})).toBeVisible();
  await expect(page.getByRole('heading', {name: 'NVIDIA GPU Telemetry'})).toBeVisible();

  // Host details Services card renders bound plugins without calling /invoke until clicked.
  await nav(page, 'Hosts').click();
  await page.getByRole('button', {name: hosts[0].alias, exact: true}).click();
  const dialog = page.getByRole('dialog', {name: `Host details ${hosts[0].alias}`});
  await expect(dialog).toBeVisible();
  expect(state.requests.some(r => r.path.includes('/invoke'))).toBe(false);
  await dialog.getByRole('button', {name: 'GPU status'}).click();
  await expect(dialog.getByText('GPUs')).toBeVisible();
  await dialog.getByRole('button', {name: 'Close host details'}).click();

  // Files page never calls /files/preview until Preview is explicitly clicked.
  await page.goto(`/assets/#/files/${encodeURIComponent(hosts[0].id)}`);
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  expect(state.requests.some(r => r.path.endsWith('/files/preview'))).toBe(false);
  await page.getByRole('button', {name: 'Preview README.md'}).click();
  const drawer = page.getByRole('complementary', {name: 'File preview README.md'});
  await expect(drawer).toBeVisible();
  await expect(drawer.getByText('Hello from preview')).toBeVisible();
  assertClean(state);
});

for (const width of [390, 1440]) test(`review adjacent results and return to the list at ${width}px`, async ({page}, info) => {
  await page.setViewportSize({width, height: 900});
  const state = await mockApi(page);
  await page.goto(`/assets/#/files/${encodeURIComponent(hosts[0].id)}`);
  const reads = () => state.requests.filter(r => r.path.endsWith('/files/preview'));
  const first = page.getByRole('button', {name:'Preview app.py', exact:true});
  await first.focus();
  await page.keyboard.press('Enter');
  const drawer = page.getByRole('complementary', {name:/File preview/});
  await expect(drawer.getByText('Hello from preview')).toBeVisible();
  await expect(drawer.getByText('Hello from preview')).toBeInViewport();
  await page.screenshot({path:info.outputPath(`review-${width}.png`)});
  expect(reads()).toHaveLength(1);
  await expect(drawer.getByRole('button', {name:'Previous file'})).toBeDisabled({timeout:2000});
  const next = drawer.getByRole('button', {name:'Next file'});
  await next.focus();
  await page.keyboard.press('Enter');
  await expect(drawer).toHaveAccessibleName('File preview backup.tar.gz');
  await drawer.getByRole('button', {name:'Previous file'}).click();
  await expect(drawer).toHaveAccessibleName('File preview app.py');
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
  await expect(first).toBeFocused();
  expect(reads()).toHaveLength(3);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  assertClean(state);
});

for (const width of [390, 844, 1440]) test(`result tables at ${width}px keep filters local and recover after a failed read`, {tag: '@webkit'}, async ({page}, info) => {
  const landscape = width === 844;
  await page.setViewportSize({width, height: landscape ? 390 : 900});
  await page.emulateMedia({colorScheme: width === 390 ? 'dark' : 'light', reducedMotion: 'reduce'});
  const state = await mockApi(page);
  const name = '2026-12-30_队列分析_模型评分_第十二次运行.csv';
  await page.route('**/api/v1/hosts/*/files', async route => {
    const names = ['baseline.csv', name, 'results.tsv', 'summary.Rmd'];
    const entries = names.map((name, i) => ({name, path:'/srv/results/'+name, type:'file', hidden:false,
      size:1234 + i, modified:'Dec 30 12:00', modified_at:observed, permissions:'-rw-r--r--', owner:'deploy', group:'deploy'}));
    await route.fulfill({json:{alias:hosts[0].alias, path:'/srv/results', entries, total:names.length, enriched:true,
      parent:'/srv', unparsed:0, latency_ms:15, truncated:false, matching_total:names.length}});
  });
  let calls = 0;
  await page.route('**/files/preview', async route => {
    calls++;
    if (calls === 1 || route.request().postDataJSON().operation === 'tail') {
      return route.fulfill({status:502, json:{message:'Connection interrupted'}});
    }
    const rows = Array.from({length: 24}, (_, i) => [`trial-${i+1}`, i % 2 ? 'control' : 'treated', (0.82+i/200).toFixed(3), String(18+i)]);
    const columns = ['Sample', 'Group', 'Score', 'Count'];
    await route.fulfill({json:{ok:true, plugin_key:'official.preview-text', plugin_name:'Text & Code Preview', operation:'preview',
      summary:'25 line(s)', latency_ms:12, read_bytes:1235, total_bytes:landscape ? 500000 : 1235, blocks:[
        {kind:'code', language:'csv', text:[columns,...rows].join('\n'), title:'File preview', line_start:1},
        {kind:'table', columns, rows, title:'CSV', total_rows:rows.length, truncated:false},
      ]}});
  });
  await page.goto(`/assets/#/files/${encodeURIComponent(hosts[0].id)}`);
  await page.getByRole('button',{name:'Preview '+name}).click();
  await expect(page.getByText('Connection interrupted')).toBeVisible();
  await page.getByRole('button',{name:'Refresh preview'}).click();
  const table = page.getByRole('table', {name:'CSV'});
  await expect(table).toBeInViewport();
  await expect(table.getByRole('row').nth(1)).toBeInViewport();
  await page.getByLabel('Filter CSV').fill('control');
  await expect(table.getByRole('row')).toHaveCount(13);
  await table.getByRole('button',{name:'Score'}).click();
  await page.screenshot({path:info.outputPath(`results-${width}.png`)});
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  expect(calls).toBe(2);
  if (landscape) {
    await page.locator('.files-preview-pager').getByRole('button', {name:'Tail'}).click();
    await expect(page.getByText('Connection interrupted')).toBeVisible();
    await expect(table).toHaveCount(0);
    await expect(page.locator('.files-preview-range')).toHaveCount(0);
    expect(calls).toBe(3);
  }
  assertClean(state);
});

async function openScorePreview(page: Page) {
  const state = await mockApi(page);
  const reads: string[] = [];
  await page.route('**/api/v1/hosts/*/files', route => {
    const entries = ['a.csv', 'b.csv'].map(name => ({
      name, path: '/reports/' + name, type: 'file', hidden: false, size: 128, modified: 'Dec 30 12:00',
      modified_at: observed, permissions: '-rw-r--r--', owner: 'deploy', group: 'deploy',
    }));
    return route.fulfill({json: {alias: hosts[0].alias, path: '/reports', entries, parent: '/', total: 2,
      matching_total: 2, enriched: true, unparsed: 0, latency_ms: 10, truncated: false}});
  });
  await page.route('**/files/preview', route => {
    reads.push(route.request().postDataJSON().path);
    const columns = ['id', 'score'];
    const rows = [['trial A', '1e-6'], ['trial B', '2e-9'], ['control', ''], ['trial C', '-0.7'], ['trial D', '-12.4']];
    if (reads.length > 1) rows.push(['trial E', '0.5']);
    return route.fulfill({json: {ok: true, plugin_key: 'official.preview-text', plugin_name: 'Text & Code Preview',
      operation: 'preview', summary: 'Scores', latency_ms: 10, read_bytes: 128, total_bytes: 128, blocks: [
        {kind:'code', language:'csv', text:[columns, ...rows].join('\n'), title:'File preview', line_start:1},
        {kind:'table', title:'CSV', columns, rows, total_rows:rows.length, truncated:false},
      ]}});
  });
  await page.goto('/assets/#/files/' + encodeURIComponent(hosts[0].id));
  const first = page.getByRole('button', {name: 'Preview a.csv', exact: true});
  await first.click();
  await expect(page.getByLabel('Filter CSV')).toBeVisible();
  return {first, state, reads};
}

test('expanded file preview keeps Tab and Shift+Tab inside the preview', {tag: '@webkit'}, async ({page}) => {
  const {first, state, reads} = await openScorePreview(page);
  await page.getByRole('button', {name:'Expand preview'}).click();
  const start = page.getByRole('button', {name:'File details'});
  const end = page.getByRole('button', {name:'score', exact:true});
  await start.focus();
  await page.keyboard.press('Shift+Tab');
  await expect(end).toBeFocused({timeout: 1800});
  await page.keyboard.press('Tab');
  await expect(start).toBeFocused();
  await expect(page.getByRole('dialog', {name:'File preview a.csv'})).toHaveAttribute('aria-modal', 'true');
  await page.keyboard.press('Escape');
  await expect(page.getByRole('button', {name:'Expand preview'})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(first).toBeFocused();
  expect(reads).toEqual(['/reports/a.csv']);
  assertClean(state);
});

test('Escape clears a preview search before restoring the split view or returning to the file', {tag: '@webkit'}, async ({page}) => {
  const {first, state, reads} = await openScorePreview(page);
  const filter = page.getByLabel('Filter CSV');
  await filter.fill('trial');
  await filter.press('Escape');
  await expect(filter).toHaveValue('');
  await filter.press('Escape');
  await expect(first).toBeFocused({timeout: 1800});
  await first.press('Enter');
  await page.getByRole('button', {name:'Expand preview'}).click();
  await page.getByRole('button', {name:'Source', exact:true}).click();
  const find = page.getByRole('textbox', {name:'Find in File preview'});
  await find.fill('trial');
  await find.press('Escape');
  await expect(find).toHaveValue('');
  await expect(page.getByRole('button', {name:'Restore split preview'})).toBeVisible();
  await find.press('Escape');
  await expect(page.getByRole('button', {name:'Expand preview'})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(first).toBeFocused();
  expect(reads).toEqual(['/reports/a.csv', '/reports/a.csv']);
  assertClean(state);
});

test('numeric samples with blank cells keep their ordering and filter on a same-file refresh', {tag: '@webkit'}, async ({page}) => {
  const {state, reads} = await openScorePreview(page);
  const table = page.getByRole('table', {name:'CSV'});
  const scores = table.locator('tbody td:last-child');
  await table.getByRole('button', {name:'score'}).click();
  await expect.soft(scores).toHaveText(['-12.4', '-0.7', '2e-9', '1e-6', ''], {timeout: 1500});
  await page.getByLabel('Filter CSV').fill('trial');
  await page.getByRole('button', {name:'Refresh preview'}).click();
  await expect(table.getByText('trial E')).toBeVisible();
  await expect(page.getByLabel('Filter CSV')).toHaveValue('trial', {timeout: 1500});
  await expect(scores).toHaveText(['-12.4', '-0.7', '2e-9', '1e-6', '0.5']);
  await page.getByRole('button', {name:'Next file'}).click();
  await expect(page.getByRole('complementary', {name:'File preview b.csv'})).toBeVisible();
  await expect(page.getByLabel('Filter CSV')).toHaveValue('');
  await expect(table.locator('th').last()).toHaveAttribute('aria-sort','none');
  await expect(table.getByText('control')).toBeVisible();
  expect(reads).toEqual(['/reports/a.csv', '/reports/a.csv', '/reports/b.csv']);
  assertClean(state);
});

test('refresh hides stale results while loading and drops them if the read fails', {tag: '@webkit'}, async ({page}) => {
  const {state, reads} = await openScorePreview(page);
  const refresh = page.getByRole('button', {name:'Refresh preview'});
  const table = page.getByRole('table', {name:'CSV'});
  let resume!: () => void;
  const wait = new Promise<void>(resolve => {resume = resolve;});
  await page.route('**/files/preview', async route => {
    reads.push(route.request().postDataJSON().path);
    await wait;
    await route.fulfill({status:502, json:{message:'Refresh interrupted'}});
  }, {times:1});
  try {
    await refresh.click();
    await expect(page.getByText('Loading preview…')).toBeVisible();
    await expect(table).toBeHidden();
  } finally {
    resume();
  }
  await expect(page.getByText('Refresh interrupted')).toBeVisible();
  await expect(page.locator('.plugin-table')).toHaveCount(0);
  await refresh.click();
  await expect(table.getByText('trial E')).toBeVisible();
  await expect(page.getByText('Refresh interrupted')).toHaveCount(0);
  expect(reads).toEqual(['/reports/a.csv', '/reports/a.csv', '/reports/a.csv']);
  assertClean(state);
});
