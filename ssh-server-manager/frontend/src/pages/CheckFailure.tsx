import type {ReactNode} from 'react';
import {availabilityLabels, slurmJobRequired} from './hostInventory';

function checkTitle(code?: string | null) {
  switch (code) {
    case slurmJobRequired: return availabilityLabels.restricted;
    case 'host-key-untrusted': return 'Host key not trusted';
    case 'authentication-failed': return 'Authentication failed';
    case 'dns-failed': return 'Hostname not resolved';
    case 'timeout': return 'Connection timed out';
    case 'connection-refused': return 'Connection refused';
    case 'network-unreachable': return 'Network unreachable';
    case 'ssh-not-found': return 'SSH client not found';
    case 'sftp-failed': return 'SFTP check failed';
    case 'remote-probe-failed': case 'observation-failed': return 'Host info unavailable';
    default: return 'SSH check failed';
  }
}

function checkGuidance(code?: string | null) {
  switch (code) {
    case slurmJobRequired: return 'This account has no active job on this node. Request a Slurm allocation or choose a login node.';
    case 'host-key-untrusted': return 'Stop and verify the host key fingerprint with the administrator over a trusted channel. Update known_hosts only after verification. Never bypass the check.';
    case 'authentication-failed': return 'Check the user and credential in Edit. Verify the saved identity under Credentials before another login.';
    case 'dns-failed': return 'Verify the hostname, VPN and DNS settings on the connecting device.';
    case 'timeout': case 'connection-refused': case 'network-unreachable':
      return 'Check the route, VPN and SSH port. Verify each jump host before the destination.';
    case 'ssh-not-found': return 'Run hoploom doctor on this device to review missing SSH tools.';
    default: return 'Review the endpoint and jump hosts. Run a full diagnosis when authorized.';
  }
}

type Props = {alias?: string; code?: string | null; log?: string | null; children?: ReactNode};

// Diagnostics are untrusted text from the explicit check. Only mount them when details are visible.
export function CheckFailure({alias, code, log, children}: Props) {
  const title = checkTitle(code);
  return <div className={`check-failure notice ${code === slurmJobRequired ? 'warning' : 'danger'}`}>
    <div className="check-summary" role="status">
      <strong>{alias && <>{alias} · </>}{title}</strong>
      <p>{checkGuidance(code)}</p>
    </div>
    {children}
    {log && log !== title && <details className="check-log">
      <summary>View diagnostic log</summary>
      <pre>{log}</pre>
    </details>}
  </div>;
}
