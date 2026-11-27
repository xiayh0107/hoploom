import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import {beforeEach, expect, it, vi} from 'vitest';
import {api} from '../api';
import {host} from '../test-fixtures';
import type {PluginDetail, PluginSummary} from '../types';
import PluginsPage from './PluginsPage';

vi.mock('../api', async original => ({...await original<typeof import('../api')>(), api: vi.fn()}));
const mocked = vi.mocked(api);

const draftScriptPlugin: PluginSummary = {
  id: 'plug-1',
  plugin_key: 'local.custom-inspect',
  name: 'Custom Inspector',
  version: '0.1.0',
  description: 'Inspect custom binary files.',
  tier: 'python_script',
  origin: 'draft',
  lifecycle: 'draft',
  priority: 50,
  capabilities: ['host.service'],
  operations: [{id: 'status', title: 'Status', description: '', capability: 'host.service', read_only: true, mutating: false, data_source_kind: 'local_metadata', params_schema: {}}],
  has_mutating: false,
  root_path: '/tmp/plugins/drafts/local.custom-inspect',
  content_sha256: 'abc1234567890def',
  approved_sha256: null,
  needs_approval: true,
  status: 'approval_required',
  status_message: 'Tier B script plugin requires human approval before execution.',
  python_dependencies: [],
  env_status: 'ready',
  expires_at: '2026-12-03T00:00:00Z',
  last_used_at: null,
  created_at: '2026-11-26T00:00:00Z',
  updated_at: '2026-11-26T00:00:00Z',
  servers: [],
};

const detailDoc: PluginDetail = {
  ...draftScriptPlugin,
  manifest: {},
  server_configs: {},
  env_plan: null,
};

beforeEach(() => {
  mocked.mockReset();
  history.replaceState({}, '', '#/plugins');
});

it('displays pending Tier B approvals and posts expected_sha256 on Approve', async () => {
  mocked.mockImplementation(async (path, options) => {
    if (path === '/plugins') return [draftScriptPlugin];
    if (path === '/plugins/local.custom-inspect' && !options?.method) return detailDoc;
    if (path === '/plugins/local.custom-inspect/approve' && options?.method === 'POST') {
      return {...detailDoc, approved_sha256: draftScriptPlugin.content_sha256, needs_approval: false, status: 'ready'};
    }
    throw new Error(`Unexpected request: ${options?.method || 'GET'} ${path}`);
  });

  render(<PluginsPage hosts={[host()]}/>);
  expect(await screen.findByText(/awaiting human SHA-256 approval/i)).toBeVisible();
  expect(screen.getByText('abc1234567890def')).toBeVisible();

  fireEvent.click(screen.getByRole('button', {name: /Approve SHA-256/i}));
  await waitFor(() =>
    expect(mocked).toHaveBeenCalledWith(
      '/plugins/local.custom-inspect/approve',
      expect.objectContaining({method: 'POST', body: JSON.stringify({expected_sha256: 'abc1234567890def'})})
    )
  );
});
