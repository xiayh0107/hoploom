import {useEffect, useRef, useState} from 'react';
import {Button, Icon, StatusDot} from './ui';
import type {HeartbeatAlerts, HeartbeatEvent, HeartbeatPolicies, Host} from './types';

function Notice({event, alias, dismiss}: {event: HeartbeatEvent; alias: string; dismiss: () => void}) {
  const offline = event.kind === 'offline';
  const close = useRef(dismiss);
  close.current = dismiss;
  useEffect(() => {
    const timer = window.setTimeout(() => close.current(), 12000);
    return () => window.clearTimeout(timer);
  }, []);
  return <div className="heartbeat-notice" role={offline ? 'alert' : 'status'}>
    <StatusDot tone={offline ? 'danger' : 'ok'}/>
    <div><strong>{alias} · {offline ? 'Offline' : 'Back online'}</strong>
      <p className="muted">{offline
        ? `Unreachable for ${event.failures} consecutive ${event.failures === 1 ? 'check' : 'checks'}`
        : 'SSH check succeeded'}</p>
    </div>
    <Button variant="ghost" aria-label={`Dismiss notification for ${alias}`} onClick={dismiss}><Icon name="close"/></Button>
  </div>;
}

export default function HeartbeatNotices({alerts, policies, hosts}: {
  alerts?: HeartbeatAlerts; policies?: HeartbeatPolicies['policies']; hosts: Host[];
}) {
  const cursor = useRef<number | undefined>(undefined);
  const [visible, setVisible] = useState<number[]>([]);
  useEffect(() => {
    if (!alerts) return;
    const previous = cursor.current;
    const last = alerts.recent[0]?.id ?? 0;
    cursor.current = Math.max(previous ?? 0, last);
    // The initial read is history. Keep the high-water mark across navigation,
    // visibility changes, deleted profiles and manual service restarts.
    if (previous === undefined) return;
    setVisible(current => {
      if (!current.length && last <= previous) return current;
      const seen = new Set<string>();
      return alerts.recent.filter(event => {
        if (!(policies?.[event.host_id]?.enabled ?? alerts.settings.enabled)) return false;
        if (seen.has(event.host_id) || (event.id <= previous && !current.includes(event.id))) return false;
        seen.add(event.host_id);
        // A Slurm denial can clear an outage without a new recovery event.
        return event.kind !== 'offline' || alerts.offline_ids.includes(event.host_id);
      }).slice(0, 3).map(event => event.id);
    });
  }, [alerts, policies]);
  if (!alerts || !visible.length) return null;
  return <div className="heartbeat-notices">
    {alerts.recent.filter(event => visible.includes(event.id)).map(event => {
      const host = hosts.find(item => item.id === event.host_id);
      return host && <Notice key={event.id} event={event} alias={host.alias}
        dismiss={() => setVisible(current => current.filter(id => id !== event.id))}/>;
    })}
  </div>;
}
