import {useEffect, useRef, useState, type Dispatch, type SetStateAction} from 'react';
import {api, ApiError, json} from './api';
import type {HeartbeatAlerts, HeartbeatAlertSettings, HeartbeatChange, HeartbeatPolicies, HeartbeatPolicy, HeartbeatSnapshot, HeartbeatStatus, Host} from './types';

export type HeartbeatMonitor = {
  status?: HeartbeatStatus;
  alerts?: HeartbeatAlerts;
  policies?: HeartbeatPolicies['policies'];
  policyCursor?: string;
  savePolicies: (ids: string[], changes: HeartbeatPolicy, cursor: string) => Promise<void>;
  saveAlerts: (settings: HeartbeatAlertSettings) => Promise<void>;
  unavailable: boolean;
  changed: (next: HeartbeatStatus) => void;
};

/** Never attach a delayed observation to an edited endpoint or undo a newer manual check. */
export function mergeHeartbeat(host: Host, change?: HeartbeatChange): Host {
  if (!change || change.id !== host.id || host.updated_at !== change.updated_at || (host.last_test_at || '') >= change.last_test_at) return host;
  return {...host, ...change, last_test_message: null};
}

export function useHeartbeat(enabled: boolean, hosts: Host[], setHosts: Dispatch<SetStateAction<Host[]>>,
                             refresh: () => Promise<void>): HeartbeatMonitor | undefined {
  const [status, setStatus] = useState<HeartbeatStatus>();
  const [alerts, setAlerts] = useState<HeartbeatAlerts>();
  const [policies, setPolicies] = useState<HeartbeatPolicies['policies']>();
  const policyCursor = useRef<string | undefined>(undefined);
  const alertRevision = useRef(0);
  const [unavailable, setUnavailable] = useState(false);
  const [revision, setRevision] = useState(0);
  const latest = useRef(hosts);
  latest.current = hosts;
  useEffect(() => {
    if (!enabled) return;
    let timer: number | undefined, controller: AbortController | undefined;
    let cursor = '';
    const poll = async () => {
      if (document.hidden) return;
      const request = new AbortController();
      controller = request;
      let delay = 5000;
      try {
        const readingAlerts = alertRevision.current;
        const params = new URLSearchParams();
        if (cursor) params.set('since', cursor);
        if (policyCursor.current) params.set('policy_cursor', policyCursor.current);
        const path = params.size ? `/heartbeat?${params}` : '/heartbeat';
        const response = await api<HeartbeatSnapshot>(path, {signal: request.signal});
        if (request.signal.aborted) return;
        const {service, changes, host_count} = response;
        setStatus(service);
        // A poll started before a successful save must not undo it.
        if (readingAlerts === alertRevision.current) {
          setAlerts(response.alerts);
          if (response.policies) {
            policyCursor.current = response.policy_cursor;
            setPolicies(response.policies);
          }
        }
        delay = service.running ? 2000 : 10000;
        if (changes.length || latest.current.length !== host_count) {
          const index = new Map(latest.current.map(host => [host.id, host]));
          if (index.size !== host_count || changes.some(change => index.get(change.id)?.updated_at !== change.updated_at)) {
            await refresh();
          } else {
            const updates = new Map(changes.map(change => [change.id, change]));
            setHosts(current => {
              const next = current.map(host => mergeHeartbeat(host, updates.get(host.id)));
              return next.some((host, index) => host !== current[index]) ? next : current;
            });
          }
        }
        cursor = response.cursor;
        if (!request.signal.aborted) setUnavailable(false);
      } catch {
        if (!request.signal.aborted) setUnavailable(true);
      } finally {
        if (!request.signal.aborted) timer = window.setTimeout(poll, delay);
      }
    };
    const cancel = () => {window.clearTimeout(timer); controller?.abort();};
    const visibility = () => {cancel(); if (!document.hidden) void poll();};
    document.addEventListener('visibilitychange', visibility);
    void poll();
    return () => {cancel(); document.removeEventListener('visibilitychange', visibility);};
  }, [enabled, refresh, revision, setHosts]);
  if (!enabled) return undefined;
  const saveAlerts = async (settings: HeartbeatAlertSettings) => {
    const saved = await api<HeartbeatAlerts>('/heartbeat/alerts', json('PUT', settings));
    alertRevision.current += 1;
    setAlerts(saved);
  };
  const savePolicies = async (ids: string[], changes: HeartbeatPolicy, cursor: string) => {
    let saved: HeartbeatPolicies;
    try {
      saved = await api<HeartbeatPolicies>('/heartbeat/policies', json('PATCH', {
        host_ids: ids, changes, policy_cursor: cursor,
      }));
    } catch (reason) {
      // Fetch the conflicting write before the editor is reopened. Never replay a patch.
      if (reason instanceof ApiError && [404, 409].includes(reason.status)) setRevision(value => value + 1);
      throw reason;
    }
    alertRevision.current += 1;
    policyCursor.current = saved.policy_cursor;
    setPolicies(saved.policies);
    setAlerts(saved.alerts);
  };
  return {status, alerts, policies, policyCursor: policyCursor.current, savePolicies, saveAlerts, unavailable,
    changed: next => {setStatus(next); setRevision(value => value + 1);}};
}
