import {expect, it} from 'vitest';
import {host} from './test-fixtures';
import {mergeHeartbeat} from './useHeartbeat';
import type {HeartbeatChange} from './types';

it('applies fresh status without overwriting a newer manual check or an edited host', () => {
  const saved = host({last_test_at: null, last_test_message: 'Earlier error'});
  const stamp = '2026-09-12T10:00:00Z';
  const change: HeartbeatChange = {
    id: saved.id, updated_at: saved.updated_at, last_test_at: stamp, last_test_status: 'ok',
    last_test_latency_ms: 15, last_test_error_code: null, last_success_at: stamp, last_heartbeat_at: stamp,
    availability: 'online', status_expires_at: '2026-09-12T10:05:00Z',
  };
  const next = mergeHeartbeat(saved, change);
  expect(next).toMatchObject({...change, alias: saved.alias, last_test_message: null});
  expect(mergeHeartbeat(next, {...change, availability: 'failed'})).toBe(next);
  const edited = {...saved, updated_at: 'new revision'};
  expect(mergeHeartbeat(edited, change)).toBe(edited);
  const newer = {...saved, last_test_at: '2026-09-12T10:03:00Z'};
  expect(mergeHeartbeat(newer, change)).toBe(newer);
});
