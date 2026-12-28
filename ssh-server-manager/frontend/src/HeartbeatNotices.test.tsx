import {render, screen} from '@testing-library/react';
import {expect, it} from 'vitest';
import HeartbeatNotices from './HeartbeatNotices';
import {host} from './test-fixtures';
import type {HeartbeatAlerts, HeartbeatEvent} from './types';

it('retires an offline notice when Slurm clears the outage without a recovery event', () => {
  const node = host();
  const alerts: HeartbeatAlerts = {
    settings: {enabled: true, failure_threshold: 2, desktop_enabled: false}, offline_ids: [], recent: [],
  };
  const event: HeartbeatEvent = {
    id: 1, host_id: node.id, kind: 'offline', occurred_at: node.updated_at, failures: 2, desktop_failed: false,
  };
  const {rerender} = render(<HeartbeatNotices hosts={[node]} alerts={alerts}/>);
  rerender(<HeartbeatNotices hosts={[node]} alerts={{...alerts, offline_ids: [node.id], recent: [event]}}/>);
  expect(screen.getByRole('alert')).toHaveTextContent('alpha · Offline');
  const restricted = host({availability: 'failed', last_test_error_code: 'slurm-job-required'});
  rerender(<HeartbeatNotices hosts={[restricted]} alerts={{...alerts, recent: [event]}}/>);
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByText(/Back online/)).toBeNull();
});
