import {test as base, expect, type Page} from '@playwright/test';
import {spawn, type ChildProcessWithoutNullStreams} from 'node:child_process';
import {mkdtemp, readFile, rm, access} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';

type Loopback = {base_url: string; hosts: Record<string, string>; max_web_transfer_bytes: number};

async function waitForReady(child: ChildProcessWithoutNullStreams, filename: string): Promise<Loopback> {
  const deadline = Date.now() + 40_000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error('Isolated SSH/SFTP fixture exited before becoming ready');
    try {return JSON.parse(await readFile(filename, 'utf8')) as Loopback;} catch { /* Private file is still being created. */ }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('Isolated SSH/SFTP fixture startup timed out');
}

async function stopFixture(child: ChildProcessWithoutNullStreams) {
  if (child.exitCode !== null) return;
  const exited = new Promise<void>(resolve => child.once('exit', () => resolve()));
  child.stdin.end('stop\n'); // Graceful cleanup also works on Windows.
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {timer = setTimeout(() => {
    child.kill('SIGKILL'); reject(new Error('Isolated SSH/SFTP fixture failed to cleanly stop'));
  }, 15_000);});
  try {await Promise.race([exited, deadline]);} finally {if (timer) clearTimeout(timer);}
}

const test = base.extend<{loopback: Loopback; ioDelayMs: number; largeInventory: boolean}>({
  // Slows the fixture's SFTP server so a transfer lasts long enough to watch and cancel.
  ioDelayMs: [0, {option: true}],
  largeInventory: [false, {option: true}],
  loopback: async ({page, ioDelayMs, largeInventory}, use) => {
    const directory = await mkdtemp(join(tmpdir(), 'ssm-browser-'));
    const launchFile = join(directory, 'launch-url'), readyFile = join(directory, 'ready.json');
    const project = resolve(process.cwd(), '..');
    const python = process.env.SSM_E2E_PYTHON || join(project, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
    const child = spawn(python, [join(project, 'tests/manual/modern_fixture.py'), '--url-file', launchFile,
      '--ready-file', readyFile, '--stdin-stop', ...(largeInventory ? ['--large-inventory'] : []),
      ...(ioDelayMs ? ['--io-delay-ms', String(ioDelayMs)] : [])], {cwd: project, stdio: ['pipe', 'pipe', 'pipe']});
    let startupError: Error | undefined;
    child.on('error', error => {startupError = error;});
    // Drain output; never attach login URLs, CSRF values or request bodies to artifacts.
    child.stdout.on('data', () => {}); child.stderr.on('data', () => {});
    try {
      if (startupError) throw new Error('Isolated SSH/SFTP fixture Python could not start');
      const fixture = await waitForReady(child, readyFile);
      const launchUrl = (await readFile(launchFile, 'utf8')).trim();
      try {await page.goto(launchUrl);} catch {throw new Error('Isolated fixture login failed');}
      await expect(page.getByRole('heading', {name: 'Hosts', exact: true})).toBeVisible();
      if (await page.evaluate(() => new URL(location.href).searchParams.has('token'))) {
        throw new Error('Launch URL was not removed after login');
      }
      let consumed = false;
      try {await access(launchFile);} catch {consumed = true;}
      expect(consumed, 'The one-use launch file is deleted after login').toBe(true);
      await use(fixture);
    } finally {
      await stopFixture(child);
      await rm(directory, {recursive: true, force: true});
    }
  },
});

test.describe('inventory performance', () => {
  test.use({largeInventory: true});
  test('500 hosts reach a painted, usable inventory in two seconds', async ({page, loopback}) => {
    expect(loopback.hosts.direct).toBeTruthy();
    const times: number[] = [];
    for (let index = 0; index < 20; index++) {
      if (index) await page.reload();
      await expect(page.getByText(/^500 hosts ·/)).toBeVisible();
      await expect(page.getByRole('button', {name: 'direct', exact: true})).toBeVisible();
      const elapsed = await page.evaluate(() => new Promise<number>(resolve => {
        requestAnimationFrame(() => requestAnimationFrame(() => resolve(performance.now())));
      }));
      times.push(Math.round(elapsed));
    }
    times.sort((left, right) => left - right);
    console.log(JSON.stringify({inventory_p50_ms: times[9], inventory_p95_ms: times[18], samples: times.length}));
    expect(times[18]).toBeLessThanOrEqual(2000);
    expect(await page.locator('[data-host-id]').count()).toBeLessThan(100);
  });
});

async function files(page: Page, loopback: Loopback, alias: string, path = '/') {
  await page.goto(`${loopback.base_url}/#/files/${encodeURIComponent(loopback.hosts[alias])}?path=${encodeURIComponent(path)}`);
  await expect(page.getByRole('heading', {name: alias, exact: true})).toBeVisible();
  await expect(page.getByRole('table', {name: 'Remote files'})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Upload here', exact: true})).toBeEnabled();
}

async function downloadText(page: Page, name: string) {
  const downloading = page.waitForEvent('download');
  await page.getByRole('button', {name: `Download ${name}`, exact: true}).click();
  const result = await downloading;
  expect(result.suggestedFilename()).toBe(name);
  const filename = await result.path();
  if (!filename) throw new Error('Fixture download did not complete');
  return readFile(filename, 'utf8');
}

test('a live per-host interval shortens the next wait without restarting or expanding scope', async ({page, loopback}) => {
  await page.getByRole('checkbox', {name: 'Select direct', exact: true}).check();
  await page.getByRole('button', {name: 'Heartbeat · Off'}).click();
  const dialog = page.getByRole('dialog', {name: 'Background heartbeat'});
  await dialog.getByLabel('Interval (seconds)').fill('60');
  await dialog.getByRole('button', {name: 'Start heartbeat'}).click();
  await expect(dialog.getByRole('button', {name: 'Stop heartbeat'})).toBeVisible();
  await dialog.getByRole('button', {name: 'Alerts', exact: true}).click();
  await dialog.getByLabel('Consecutive failures').fill('2');
  await dialog.getByRole('switch', {name: 'Offline and recovery alerts'}).click();
  await expect(dialog.getByRole('switch', {name: 'Offline and recovery alerts'})).toBeChecked();
  await expect(dialog.getByRole('switch', {name: 'Desktop notifications'})).not.toBeChecked();
  await page.keyboard.press('Escape');
  const row = page.getByRole('row').filter({has: page.getByRole('button', {name: 'direct', exact: true})});
  await expect(row).toContainText('Online', {timeout: 15_000});
  const observed = await row.locator('time').getAttribute('datetime');
  const snapshotUrl = `${loopback.base_url}/api/v1/heartbeat`;
  const original = await (await page.request.get(snapshotUrl)).json();
  await page.getByRole('button', {name: 'Heartbeat settings', exact: true}).click();
  const editor = page.getByRole('dialog', {name: 'Heartbeat settings', exact: true});
  await editor.getByRole('combobox', {name: 'Heartbeat interval'}).selectOption('custom');
  await editor.getByLabel('Interval (seconds)').fill('5');
  await editor.getByRole('button', {name: 'Save changes'}).click();
  await expect(editor).toHaveCount(0);
  await expect(row.locator('time')).not.toHaveAttribute('datetime', observed!, {timeout: 15_000});
  const updated = await (await page.request.get(snapshotUrl)).json();
  expect(updated.service.started_at).toBe(original.service.started_at);
  expect(updated.service.interval).toBe(60);
  expect(updated.policies[loopback.hosts.direct].interval).toBe(5);
  await page.getByRole('button', {name: 'Heartbeat · 5s'}).click();
  await dialog.getByRole('button', {name: 'Stop heartbeat'}).click();
  await expect(dialog.getByRole('button', {name: 'Start heartbeat'})).toBeVisible();
  const snapshot = await (await page.request.get(`${loopback.base_url}/api/v1/heartbeat`)).json();
  expect(snapshot.service.running).toBe(false);
  expect(snapshot.alerts.settings).toEqual({enabled: true, failure_threshold: 2, desktop_enabled: false});
  expect(snapshot.alerts.recent).toEqual([]);
  expect(snapshot.changes.map((row: {id: string}) => row.id)).toEqual([loopback.hosts.direct]);
});

test('real direct, multi-hop and external SSH checks, diagnosis and failure', async ({page, loopback}) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  for (const alias of ['direct', 'multi-hop', 'external-route', 'bad-auth']) {
    const checked = page.waitForResponse(response => response.url().endsWith(`/hosts/${loopback.hosts[alias]}/test`) && response.request().method() === 'POST');
    await page.getByRole('button', {name: `Run check ${alias}`, exact: true}).click();
    const result = await (await checked).json();
    expect(result.ok).toBe(alias !== 'bad-auth');
    if (alias === 'bad-auth') expect(result.error_code).toBe('authentication-failed');
    const row = page.getByRole('row').filter({has: page.getByRole('button', {name: alias, exact: true})});
    await expect(row).toContainText(alias === 'bad-auth' ? 'authentication failed' : 'Online');
  }
  await page.getByRole('button', {name: 'direct', exact: true}).click();
  const details = page.getByRole('dialog', {name: 'Host details direct', exact: true});
  await expect(details).toContainText('loopback');
  await expect(details).toContainText('SHA256:');
  await details.getByRole('button', {name: 'Diagnose again', exact: true}).click();
  const diagnosis = page.getByRole('dialog', {name: 'Diagnosis · direct', exact: true});
  await expect(diagnosis).toContainText('SFTP');
  await expect(diagnosis).toContainText('Remote system responded');
  await diagnosis.getByRole('button', {name: 'Close', exact: true}).click();
  await expect(details).toContainText('Fixture Linux');
  await details.getByRole('button', {name: 'Close host details', exact: true}).click();
  await page.getByRole('checkbox', {name: 'Select direct', exact: true}).check();
  await page.getByRole('checkbox', {name: 'Select bad-auth', exact: true}).check();
  await page.getByRole('button', {name: 'Run checks', exact: true}).click();
  const batch = page.getByRole('dialog', {name: 'Batch check results', exact: true});
  await expect(batch).toContainText('direct');
  await expect(batch).toContainText('bad-auth');
  await expect(batch.getByText('bad-auth · Authentication failed')).toBeVisible();
  await expect(batch.locator('.check-log pre')).toBeHidden();
  await batch.getByText('View diagnostic log').click();
  await expect(batch.locator('.check-log pre')).toContainText(/Permission denied/i);
  expect(errors).toEqual([]);
});

test('real single and bulk host info collection backfills facts with partial failures', async ({page, loopback}) => {
  const direct = page.getByRole('row').filter({has: page.getByRole('button', {name: 'direct', exact: true})});
  await expect(direct).toContainText('OS unknown');
  const collected = page.waitForResponse(response => response.url().endsWith(`/hosts/${loopback.hosts.direct}/observe`) && response.request().method() === 'POST');
  await page.getByRole('button', {name: 'direct', exact: true}).hover();
  expect((await (await collected).json()).ok).toBe(true);
  await expect(direct).toContainText('Fixture Linux');
  for (const alias of ['multi-hop', 'external-route', 'bad-auth']) {
    await page.getByRole('checkbox', {name: `Select ${alias}`, exact: true}).check();
  }
  await page.getByRole('button', {name: 'Collect host info', exact: true}).click();
  const results = page.getByRole('dialog', {name: 'Host info results', exact: true});
  await expect(results).toContainText('multi-hop');
  await expect(results).toContainText('external-route');
  await expect(results).toContainText('bad-auth');
  await expect(results.getByText('bad-auth · Authentication failed')).toBeVisible();
  await expect(results.getByText('View diagnostic log')).toBeVisible();
  await expect(results.locator('.check-log pre')).toBeHidden();
  const hosts = await (await page.request.get(`${loopback.base_url}/api/v1/hosts`)).json();
  for (const alias of ['direct', 'multi-hop', 'external-route']) {
    const host = hosts.find((value: {alias: string}) => value.alias === alias);
    expect(host.facts.os_pretty).toBe('Fixture Linux');
    expect(host.facts.observed_at).toBeTruthy();
  }
  expect(hosts.find((value: {alias: string}) => value.alias === 'bad-auth').facts).toBeNull();
});

test('real routed SFTP browse, upload conflict, explicit overwrite and download', async ({page, loopback}) => {
  await files(page, loopback, 'multi-hop');
  const table = page.getByRole('table', {name: 'Remote files'});
  await expect(table).toContainText('readme.txt');
  await expect(table).toContainText('fixture');
  await page.getByRole('button', {name: 'readme.txt', exact: true}).click();
  await expect(page.getByLabel('Selected file metadata')).toContainText('/readme.txt');
  expect(await downloadText(page, 'readme.txt')).toBe('loopback SFTP download\n');
  await expect(table).not.toContainText('.hidden.txt');
  await page.getByRole('button', {name: /^Hidden files/}).click();
  await expect(table).toContainText('.hidden.txt');
  await page.getByLabel('Upload file').setInputFiles({name: 'existing.txt', mimeType: 'text/plain', buffer: Buffer.from('explicit browser replacement\n')});
  const transfers = page.getByRole('region', {name: 'Transfers', exact: true});
  const pending = () => transfers.getByRole('listitem').filter({hasText: 'existing.txt'}).filter({hasText: 'Already exists'});
  await expect(pending()).toBeVisible();
  await expect(pending()).toContainText('multi-hop');
  await pending().getByRole('button', {name: 'Cancel upload existing.txt', exact: true}).click();
  await expect(pending()).toHaveCount(0);
  expect(await downloadText(page, 'existing.txt')).toBe('original fixture content\n');
  await page.getByLabel('Upload file').setInputFiles({name: 'existing.txt', mimeType: 'text/plain', buffer: Buffer.from('explicit browser replacement\n')});
  await expect(pending()).toBeVisible();
  await pending().getByRole('button', {name: 'Overwrite this file', exact: true}).click();
  await expect(transfers.getByText(/^Uploaded · /)).toBeVisible();
  expect(await downloadText(page, 'existing.txt')).toBe('explicit browser replacement\n');
  await page.getByLabel('Upload file').setInputFiles({name: 'new-browser.txt', mimeType: 'text/plain', buffer: Buffer.from('atomic no-overwrite upload\n')});
  await expect(table).toContainText('new-browser.txt');
  // Five completed transfers can cover the action column on shorter screens.
  const toggle = transfers.getByRole('button', {name: /^Transfers/});
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect(await downloadText(page, 'new-browser.txt')).toBe('atomic no-overwrite upload\n');
  await page.getByRole('button', {name: 'Switch file host', exact: true}).click();
  const switcher = page.getByRole('dialog', {name: 'Switch file host', exact: true});
  await switcher.getByRole('button', {name: /external-route/}).click();
  await expect(page.getByRole('heading', {name: 'external-route', exact: true})).toBeVisible();
  await expect(table).toContainText('new-browser.txt');
});

test('independent credential authentication streams against a host with another saved key', async ({page, loopback}) => {
  const checked = page.waitForResponse(response => response.url().endsWith(`/hosts/${loopback.hosts['bad-auth']}/test`));
  await page.getByRole('button', {name: 'Run check bad-auth', exact: true}).click();
  expect((await (await checked).json()).ok).toBe(false);
  const before = await (await page.request.get(`${loopback.base_url}/api/v1/hosts/${loopback.hosts['bad-auth']}`)).json();
  expect(before.credential_id).toBe('fixture-wrong-key');
  await page.goto(`${loopback.base_url}/#/credentials/fixture-key`);
  await page.getByRole('button', {name: 'Test on host…', exact: true}).click();
  const dialog = page.getByRole('dialog').filter({has: page.getByRole('heading', {name: 'Test Loopback fixture key', exact: true})});
  await expect(dialog).toHaveAccessibleName('Test Loopback fixture key');
  await dialog.getByRole('combobox', {name: 'Host', exact: true}).selectOption(loopback.hosts['bad-auth'], {timeout: 10_000});
  await dialog.getByRole('button', {name: 'Run test', exact: true}).click();
  await expect(dialog.getByText(/Credential verified\./)).toBeVisible();
  await expect(dialog).toContainText('The selected credential was accepted.');
  const after = await (await page.request.get(`${loopback.base_url}/api/v1/hosts/${loopback.hosts['bad-auth']}`)).json();
  expect(after).toEqual(before);
  await dialog.locator('header').getByRole('button', {name: 'Close', exact: true}).click();
  const history = page.locator('.usage-section');
  await expect(history).toContainText('Credential verified');
  await expect(history).toContainText('bad-auth');
});

test('large directory full-name filtering, transfer caps, empty folder and nullable metadata', async ({page, loopback}) => {
  await files(page, loopback, 'direct', '/large');
  await expect(page.getByRole('status').filter({hasText: '5005 parsed entries'})).toBeVisible();
  await expect(page.getByText('Results are truncated.', {exact: false})).toBeVisible();
  await expect(page.getByRole('button', {name: /^Show next/})).toBeVisible();
  await page.getByLabel('Filter this folder').fill('entry-05004');
  await expect(page.getByRole('table', {name: 'Remote files'})).toContainText('entry-05004.txt');
  await expect(page.getByRole('status').filter({hasText: '1 matches · 5005 parsed entries'})).toBeVisible();
  await files(page, loopback, 'direct');
  await expect(page.getByRole('button', {name: 'Download oversize.bin', exact: true})).toBeDisabled();
  const capResult = await page.evaluate(async ({hostId}) => {
    const runtime = await (await fetch('/api/v1/runtime')).json();
    const response = await fetch(`/api/v1/hosts/${hostId}/download`, {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': runtime.csrf}, body: JSON.stringify({path: '/oversize.bin'})});
    const body = await response.json(); return {status: response.status, error: body.error_code || body.error};
  }, {hostId: loopback.hosts.direct});
  expect(capResult).toEqual({status: 413, error: 'too_large'});
  await files(page, loopback, 'direct', '/empty');
  await expect(page.getByRole('heading', {name: 'This folder is empty', exact: true})).toBeVisible();
  await files(page, loopback, 'metadata-fallback');
  await expect(page.getByRole('table', {name: 'Remote files'})).toContainText('readme.txt');
  await expect(page.locator('main')).not.toContainText('Invalid Date');
  await expect(page.locator('main')).not.toContainText('undefined');
});

test.describe('slow host transfers', () => {
  // About 12 s per 24 MiB transfer: far longer than any wait these tests allow.
  test.use({ioDelayMs: 15});

  test('a cancelled overwrite reports host progress, stops sftp and keeps the original', async ({page, loopback}) => {
    await files(page, loopback, 'direct');
    const table = page.getByRole('table', {name: 'Remote files'});
    const transfers = page.getByRole('region', {name: 'Transfers', exact: true});
    await page.getByLabel('Upload file').setInputFiles({name: 'existing.txt', mimeType: 'application/octet-stream', buffer: Buffer.alloc(24 * 1024 * 1024, 7)});
    const row = transfers.getByRole('listitem').filter({hasText: 'existing.txt'});
    await row.getByRole('button', {name: 'Overwrite this file', exact: true}).click();
    // The browser hands the file over at once; the rest is sftp on the host, counted in real bytes.
    await expect(row.getByText(/^Writing on host · [1-9]\d?%$/)).toBeVisible({timeout: 20_000});
    await row.getByRole('button', {name: 'Cancel upload existing.txt', exact: true}).click();
    await expect(row.getByText('Canceled', {exact: true})).toBeVisible();
    // sftp stops, so its staged copy is removed within seconds; an sftp left
    // running would keep writing it for the ~12 s the whole file takes.
    await page.getByRole('button', {name: /^Hidden files/}).click();
    const settled = async () => {
      await page.getByRole('button', {name: 'Refresh', exact: true}).click();
      await expect(table).toContainText('existing.txt');
      await expect(table).not.toContainText('.ssm-upload-');
    };
    await expect(settled).toPass({timeout: 5_000});
    await page.waitForTimeout(3_000);
    await settled();
    expect(await downloadText(page, 'existing.txt')).toBe('original fixture content\n');
  });

  test('a cancelled download frees its server slot at once', async ({page, loopback}) => {
    await files(page, loopback, 'direct');
    const transfers = page.getByRole('region', {name: 'Transfers', exact: true});
    const saved: string[] = [];
    page.on('download', download => saved.push(download.suggestedFilename()));
    await page.getByRole('button', {name: 'Download large-download.bin', exact: true}).click();
    const first = transfers.getByRole('listitem').filter({hasText: 'large-download.bin'});
    await expect(first.getByText(/^Reading on host · \d+%$/)).toBeVisible({timeout: 20_000});
    const started = Date.now();
    await first.getByRole('button', {name: 'Cancel download large-download.bin', exact: true}).click();
    await expect(first.getByText('Canceled', {exact: true})).toBeVisible({timeout: 2000});
    const cancelMs = Date.now() - started;
    console.log(JSON.stringify({download_local_cancel_ms: cancelMs}));
    expect(cancelMs).toBeLessThanOrEqual(2000);
    // Another window holds one slot for the whole test; the next download
    // gets the slot the cancelled one released, without waiting for it.
    const other = await page.context().newPage();
    await files(other, loopback, 'direct');
    await other.getByRole('button', {name: 'Download large-download.bin', exact: true}).click();
    const elsewhere = other.getByRole('region', {name: 'Transfers', exact: true}).getByRole('listitem').filter({hasText: 'large-download.bin'});
    await expect(elsewhere.getByText(/^Reading on host · \d+%$/)).toBeVisible({timeout: 20_000});
    await page.getByRole('button', {name: 'Clear finished transfers', exact: true}).click();
    await page.getByRole('button', {name: 'Download large-download.bin', exact: true}).click();
    const again = transfers.getByRole('listitem').filter({hasText: 'large-download.bin'});
    // Had the cancelled sftp kept its slot, this would wait for that transfer to end.
    await expect(again.getByText(/^Reading on host · \d+%$/)).toBeVisible({timeout: 5_000});
    const progress = async () => Number((await elsewhere.getByText(/^Reading on host · \d+%$/).textContent())?.match(/(\d+)%/)?.[1]);
    const beforeCancel = await progress();
    await again.getByRole('button', {name: 'Cancel download large-download.bin', exact: true}).click();
    // Both requests share the same host/master. The other one's real byte
    // count must continue after this request's entire process group is stopped.
    await expect.poll(progress, {timeout: 5_000}).toBeGreaterThan(beforeCancel);
    await elsewhere.getByRole('button', {name: 'Cancel download large-download.bin', exact: true}).click();
    expect(saved).toEqual([]);
  });
});


test('SFTP result table, source and adjacent R script use only explicit reads', async ({page, loopback}) => {
  let reads = 0;
  page.on('request', request => {if (request.url().endsWith('/files/preview')) reads++;});
  await files(page, loopback, 'direct', '/reports');
  await page.getByRole('button', {name: '01.csv', exact: true}).click();
  expect(reads).toBe(0);
  await page.getByRole('button', {name: 'Preview 01.csv'}).click();
  const table = page.getByRole('table', {name: 'CSV'});
  await expect(table).toContainText('run,一');
  await table.getByRole('button', {name: 'score'}).click();
  await expect(table.getByRole('row').nth(1)).toContainText('run,二');
  await expect(table.getByRole('row').last()).toContainText('control');
  const filter = page.getByLabel('Filter CSV');
  await filter.fill('run,');
  await expect(table).not.toContainText('control');
  expect(reads).toBe(1);
  await page.getByRole('button', {name: 'Refresh preview'}).click();
  await expect(filter).toHaveValue('run,');
  await expect(table.getByRole('row').nth(1)).toContainText('run,二');
  await expect(table).not.toContainText('control');
  await filter.fill('二');
  await expect(table).not.toContainText('run,一');
  await page.getByRole('button', {name: 'Source', exact: true}).click();
  await expect(page.getByText('"run,一",1e-6', {exact: true})).toBeVisible();
  expect(reads).toBe(2);
  await page.getByRole('button', {name: 'Next file'}).click();
  await expect(page.getByText("print('source only')", {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Close preview'}).click();
  await expect(page.getByRole('button', {name:'Preview 02.R'})).toBeFocused();
  expect(reads).toBe(3);
});
