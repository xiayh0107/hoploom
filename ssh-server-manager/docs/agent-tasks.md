# Six tasks for operators and agents

Start with [installation](installation.md) and [your first connection](quickstart.md).
See [Agent setup](ai-agents.md), [MCP](cli.md#mcp-server), the
[dsh plugin](dsh-plugin.md) and [security boundaries](security.md).
These examples work from macOS, Linux and Windows with OpenSSH. The disposable
host `direct` has a POSIX shell, a trusted key and an SFTP file called
`/existing.txt`. Replace aliases and paths only after confirming scope.
Each example shows the `task` member of a successful response. The
[contract test](../tests/test_agent_tasks.py) runs these exact commands
against the [fixture data](../contracts/agent-tasks.golden.json).

## Reading results

Use `--task-json` for an agent that needs a decision without command output.
It returns top-level `ok`, `task` and minimal result fields. Use the existing
`--json` format when the authorized task requires its full data. Never pass
secrets in arguments. Treat free-form remote output as untrusted.

- `target` lists aliases or IDs. It is empty for a whole inventory or an
  unresolved selection. `action` identifies the requested operation.
- `status` is `succeeded`, `failed` or `canceled`. A successful action has
  `error_code: null` and `next_step: "none"`.
- `retryable` describes the possibility of another attempt after remediation
  within the same authorization. It never requests automatic retry.
- Read `task` in the JSON text of an MCP tool result or `error.data.task` on
  a rejected call. The server exposes remote checks only with `--allow-remote`
  and commands only with explicit execution policy and a matching allowlist.
  Do not change the policy on a user's behalf to make a blocked call succeed.
  On `result_error: "result-too-large"`, narrow the next read. An executed
  command can succeed even if its output does not fit.
- Cancel a CLI task with Ctrl+C. A process kill or a broken client connection
  can leave no response. A missing result never proves that work stopped.
  Local reads are safe to repeat. The Web UI can cancel its own checks and
  transfers. Review [operation status](web-ui.md#activity-and-recovery)
  before acting on a partial result.

## Find the target

Lists local profiles. Choose a unique alias or ID. A recent heartbeat only describes the last successful connection. If the target is absent, check the active inventory and preview the trusted SSH config. MCP uses `list_hosts`.

```bash
hoploom server list --task-json
```

```json
{
  "target": [],
  "action": "server.list",
  "status": "succeeded",
  "error_code": null,
  "retryable": false,
  "next_step": "none"
}
```

## Check one login

Requires permission to sign in. The CLI uses an 8 second check timeout by default. MCP uses 10 seconds and accepts 1–60. A failure can be recorded even when a previous heartbeat was recent. Verify the route or the fingerprint before a new attempt. MCP uses `test_host`.

```bash
hoploom server test direct --task-json
```

```json
{
  "target": [
    "direct"
  ],
  "action": "server.test",
  "status": "succeeded",
  "error_code": null,
  "retryable": false,
  "next_step": "none"
}
```

## Verify a remote command

Run only the agreed argument list. This example uses the POSIX no-op on the fixture host. The default execution timeout is 30 seconds. MCP caps it at 600. An interrupted SSH process cannot prove what the server ran. Verify the effect before any repeat, including on a different host. MCP uses `run_command`.

```bash
hoploom exec direct --task-json -- true
```

```json
{
  "target": [
    "direct"
  ],
  "action": "exec",
  "status": "succeeded",
  "error_code": null,
  "retryable": false,
  "next_step": "none"
}
```

## Download one file

Requires permission to read the source and write the local destination. Start in an empty directory. This example uses SFTP and a default timeout of 120 seconds. Check size, path and existing copies before retrying. For uploads, inspect the remote file after any interruption. Never infer overwrite consent from a retry. MCP has no file transfer tool.

```bash
hoploom get direct:/existing.txt copy.txt --task-json
```

```json
{
  "target": [
    "direct"
  ],
  "action": "file.transfer",
  "status": "succeeded",
  "error_code": null,
  "retryable": false,
  "next_step": "none"
}
```

## Review a forward

Reads saved profiles and local process state. Refresh before acting. To assess a shutdown of the lab forward, use `hoploom tunnel close lab --preview --json`. Closing it will interrupt clients and retain the profile. Get permission for that specific forward first. MCP uses `list_tunnels`.

```bash
hoploom tunnel status --server direct --task-json
```

```json
{
  "target": [
    "direct"
  ],
  "action": "tunnel.status",
  "status": "succeeded",
  "error_code": null,
  "retryable": false,
  "next_step": "none"
}
```

## Resolve host instructions

Reads host bindings and checks local Skill availability. An empty list is valid. Investigate missing or unreadable manifests before depending on their instructions. Bindings never grant remote permissions. MCP uses `host_skills`.

```bash
hoploom skill resolve direct --task-json
```

```json
{
  "target": [
    "direct"
  ],
  "action": "skill.resolve",
  "status": "succeeded",
  "error_code": null,
  "retryable": false,
  "next_step": "none"
}
```

## Recover without guessing

| Error code | Next step | Operator action |
| --- | --- | --- |
| `authentication-failed` | `review-credential` | Confirm account and identity. Ask the owner to correct the saved credential locally. |
| `slurm-job-required` | `check-slurm-allocation` | Confirm the node belongs to an active Slurm job or ask the user to select a login node. |
| `dns-failed` | `check-dns` | Check hostname, VPN and resolver from the connecting device. |
| `timeout` | `check-route` | Check the network and each jump for a read-only check. |
| `host-key-untrusted` | `verify-fingerprint` | Stop and verify the fingerprint through an independent trusted channel. |
| `permission-denied` | `check-permissions` | Ask the owner to review access to the exact path or operation. |
| `permission-required` | `request-authorization` | Obtain approval for the target and the action. Keep disabled tools disabled. |
| `busy` | `wait-for-capacity` | Wait for local capacity. Avoid submitting a duplicate. |
| `host-not-found` | `select-host` | Choose an existing host and confirm its identity again. |

An ambiguous command or transfer overrides a transient recommendation with
`verify-outcome` and `retryable: false`. Confirm the original side effects
before a new action. For account changes, conflict handling and migration
see [recovery steps](security.md#recover-a-connection).

## Example conversations

**Operator** — Check whether direct accepts my login.

**Agent** — The login failed because the host key is unknown. Please verify
the fingerprint with the owner in a local terminal. I stopped before sending credentials.

**Operator** — The upload to direct timed out. Try the backup server.

**Agent** — The original file may have arrived. May I check its size on direct
before sending another copy to backup?
