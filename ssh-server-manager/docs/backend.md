# Shared backend and local API

CLI and HTTP use the same application services over SQLite, OpenSSH and the OS
credential vault. The React + TypeScript + Vite frontend replaces the former
browser UI and uses `/api/v1` throughout. Its packaged build is served locally;
Node.js is a development dependency. The [Apple Silicon preview](../../desktop/README.md)
uses the same frontend assets and installed backend wheel in its own window.

## Boundaries

```text
CLI ------------------+
                      +--> ApplicationServices --> existing DB / SSH / Vault
FastAPI /api, /api/v1 -+

LocalRuntime --> loopback FastAPI --> bundled React browser UI
```

`application.py` owns host CRUD and config rendering, credential operations,
file operations, saved paths, diagnostics, contexts, Skills, modular plugins
(`PluginService`), and imports.
Construction and inventory/workspace reads do not acquire the vault or start
SSH. Skill readiness reads local frontmatter; it never executes a skill body.
Plugin discovery/resolution stays strictly local and never runs plugin code.
HTTP keeps cookie/CSRF/reveal authorization and transfer staging. CLI owns
arguments, local prompts, terminal checks and output. CLI never calls HTTP.

Core validation and schema version 10 remain authoritative. Schema 9 adds
plugin tables and schema 10 stores heartbeat streaks and events. Schema checks and
migrations, partial read/merge/write updates, and ProxyJump graph validation
hold one SQLite write transaction. Alias renames validate the resulting graph
before rewriting dependencies. Config rendering serializes its snapshot and
atomic replacement with database writers so an older snapshot cannot replace
a newer configuration. Rendering is invoked after the mutation commits; it
does not support being called inside an uncommitted external DB transaction.
Config rendering
follows successful host/credential/import mutations, matching legacy behavior;
a filesystem failure while rendering does not roll back an already committed
database mutation. Saved-path and note edits remain local metadata operations.

## Runtime

`hoploom web` and its compatible `hoploom ui` alias use one `LocalRuntime`.
All previous flags, including `--credential`, `--url-file`, `--status`, and
`--stop`, remain available. One managed runtime runs at a time: an exclusive
OS lock in the private runtime directory is held for the runtime's lifetime, so
even simultaneous launches cannot both serve. The kernel releases the lock if
the process dies. The status record is written before the launch URL file, so
`--status`/`--stop` see a runtime as soon as its URL is usable. The launch URL
stays inside the process or an explicitly requested private file; it is never
printed. Access logging remains disabled. On macOS and Linux a fixed `--port`
can be reused immediately after `--stop`.

`LocalRuntime.start()` starts the backend on a worker thread and returns after
Uvicorn startup. Its private `launch_url` is for browser sessions.
`stop()` or context-manager exit
joins the worker and cleans the runtime record and socket. Startup errors and
timeouts also clean resources. Browser mode serves in the foreground and opens
the browser after readiness. The loopback socket remains bound between port
selection and Uvicorn startup.

## API v1

Bounded remote work uses a shared `OperationContext`, `ExecutionSpec` and task
handle. Python owns policy, authorization, credentials and command generation;
the selected execution core owns processes and bounded pipes. Rust is the
default, with `HOPLOOM_EXECUTOR=python` as an explicit rollback. The PyO3 module
initializes its two-thread Tokio runtime only on first execution. Synchronous
waits detach from Python; asynchronous completion is notified without a Python
polling task or waiter thread per Rust process.

One operation covers queue waiting, probes and fallback, with eight active
operations, two per host and at most 64 queued callers, including batch waiters.
Batch concurrency is enforced within that same scheduler. Nested substeps reuse
the parent's permit. Directory requests have a 45-second total deadline.
Cancellation, disconnect and session expiry stop only the owning operation;
canceled work does not record a host failure. Shared namespace probes retain
one consumer per waiting request and stop when the last consumer leaves.

Request processes use private POSIX process groups or suspended Windows
processes attached to a kill-on-close Job before they can start helpers.
Foreground shared OpenSSH masters have their own lifetime, separate from every
request group, with operation leases and idle expiration. The master cache holds
at most 64 entries. Immutable mode-600 request configs disable inherited helper
multiplexing without editing the user's config; a master retains its startup
config until it exits. Cancellation of one task therefore preserves other tasks
and their shared connection. Cleanup of an operation's own remote staging file
uses an independent three-second deadline.

Pipe output is capped while reading. An output overflow is an explicit
`output_limit` error, never a partial success. Canceled, timed-out, over-limit,
failed-start and failed-cleanup results have no successful exit code. The API
returns 503 with `Retry-After` for `busy` or `executor_unavailable`, 504 for an
operation deadline, and a structured failure for other execution errors. No
failure automatically changes executors or replays a write.

The browser exchanges a single-use launch URL for a session. The macOS preview
starts a separate child on its own IPv4 loopback port. It passes a one-time
proof through a private pipe and then in the initial request header. The server
accepts only its exact Host and local origin and rejects URL-based launch.
The child exits on pipe EOF and leaves the browser runtime record alone.

Both clients need an authenticated session for API requests. Read `/api/v1/runtime` first for the session CSRF token,
version, shell, authentication metadata and capabilities. `ui` is `modern`;
`session.expires_at` is the actual UTC expiration and `server_time` supports a
clock-correct countdown. `vault.name` and `vault.status` describe the last
explicitly observed backend; initially the name can be null and status is
`unknown`. Reading runtime never opens or health-checks the vault. Capabilities
describe implemented operations. Browser mode returns `shell=web`. The preview
returns `shell=desktop` and `native_window=true`. The key picker remains the Web
picker (`native_dialogs=false`). Passkeys require the browser's localhost origin.
Master-password checks still apply in the preview.

| Resource | Routes and operations |
|---|---|
| Runtime | `GET /api/v1/runtime` |
| Session activity | `GET /api/v1/operations` returns this session's active, queued, transfer and canceling counts. |
| Tag review | `PUT /api/v1/hosts/tags` checks up to 64 unique IDs, aliases and original tag lists in one transaction. A stale selection yields 409. |
| Hosts | `GET, POST /api/v1/hosts`; `GET, PATCH, DELETE /api/v1/hosts/{identifier}` |
| Workspace | `GET /api/v1/hosts/{identifier}/workspace` returns host, credential metadata, saved paths, Skills and bound service plugins |
| Execution default | `PUT /api/v1/hosts/{identifier}/default` takes `{"enabled":true}` to select the profile or `{"enabled":false}` to clear it only if still selected. Returns the updated host. |
| Heartbeat | `GET /api/v1/heartbeat` for local status and changes. Use `POST /api/v1/heartbeat/start` and `POST /api/v1/heartbeat/stop` for explicit lifecycle controls. |
| Heartbeat login startup | `GET /api/v1/heartbeat/autostart` reads registration and saved scope. `PUT` on the same route changes startup for the current user. |
| Heartbeat alerts | `GET /api/v1/heartbeat/alerts` returns settings, unresolved host IDs and recent events. `PUT` saves inventory defaults. |
| Heartbeat policies | `PATCH /api/v1/heartbeat/policies` changes selected fields for 1–64 hosts in one transaction. |
| Route | `GET /api/v1/hosts/{identifier}/route` returns actual managed hops, external boundaries and cached `blocked_by` |
| Notes | `PUT /api/v1/hosts/{identifier}/notes`, with `mode: append, set, clear` |
| Diagnostics | `POST /api/v1/hosts/{identifier}/test` or `/diagnose`; optional bounded `timeout` |
| Batch checks | `POST /api/v1/hosts/test` with `identifiers`, optional `timeout` and `concurrency` |
| Files | `GET /api/v1/hosts/{identifier}/files?path=...&name_filter=...`; explicit `POST /download`, `POST /upload` (optional `?transfer_id=`), `POST /files/preview` (CSRF-protected, TransferGate-bounded); `GET /api/v1/transfers/{transfer_id}` for host-side progress; `POST /files/metadata` for the optional precise-metadata probe |
| Saved paths | `GET, POST, PUT /api/v1/hosts/{identifier}/paths`; `PATCH, DELETE /paths/{path_id}`; `POST /paths/{path_id}/used` |
| Credentials | `GET, POST /api/v1/credentials`; `GET, PATCH, DELETE /credentials/{identifier}` |
| Credential tests | `POST /api/v1/credentials/{identifier}/test` returns NDJSON stages/result; `GET /credentials/{identifier}/tests` |
| Credential deletion | `GET /api/v1/credentials/{identifier}/deletion-preview`; `POST /credentials/{identifier}/detach-delete`; `GET /credential-deletions?pending=true`; `POST /credential-deletions/{operation_id}/retry` |
| Private keys | `POST /api/v1/credentials/key/inspect`; `POST /credentials/key/validate` |
| Local metadata | `POST /api/v1/local/key-browser/scopes`; `POST /local/key-browser/list`; `GET /local/ssh-agent` |
| Contexts/tags | `GET, POST /api/v1/contexts`; `PATCH, DELETE /api/v1/contexts/{name}` |
| Skills | `GET, POST /api/v1/skills`; `GET /skills/discover`; `POST /skills/{identifier}/refresh`; `PUT /skills/{identifier}/servers`; `DELETE /skills/{identifier}` |
| Host Skills | `PUT /api/v1/hosts/{identifier}/skills` |
| Plugins | `GET /api/v1/plugins`, `/plugins/catalog`, `/plugins/discover`, `/plugins/resolve`, `/plugins/{key}`, `/plugins/{key}/deps/plan`; `POST /plugins/install`, `/plugins/draft`, `/plugins/prune-drafts`, `/plugins/{key}/verify`, `/approve`, `/promote`, `/enable`, `/disable`, `/deps/install`; `PUT /plugins/{key}/servers`; `DELETE /plugins/{key}` |
| Host Plugins | `PUT /api/v1/hosts/{identifier}/plugins`; `POST /api/v1/hosts/{identifier}/plugins/{key}/invoke` |
| Import | `POST /api/v1/import/preview`, `POST /api/v1/import/apply` |
| Reveal authentication | `POST /api/v1/auth/master/enroll`, `/master/verify`, `/passkey/register/options`, `/passkey/register/verify`, `/reveal/options`, `/reveal/verify` |
| Secret display | `POST /api/v1/credentials/{identifier}/reveal` after credential-specific reauthentication |

Host identifiers accept IDs or aliases. Host-list `query` searches alias,
hostname, username, tags and notes; `tag` is a case-insensitive exact tag filter.
Lists preserve the core's ordering and return arrays. Creates return `201`.
Host and credential updates are `PATCH` only — partial updates, with no `PUT`
full-replacement form. Omit fields to retain them, send `credential_id: null` to
detach a credential, and send an empty tags/jumps array to clear that list.
`geo` accepts a manual `{country_code, city?}` override or null to clear it.
Other host fields reject explicit null. Contexts are addressed by name in the
path: percent-encode it as one segment (`Team A/B` → `Team%20A%2FB`); `PATCH`
accepts `new_name` and/or `server_ids`, and `DELETE` takes no body. Bulk
context `server_ids` are database IDs. Credential creation is discriminated by `kind`
and rejects fields belonging to another credential kind.

Host responses include nullable, saved `facts`, `host_key`, `geo`,
`last_resolved_ip`, and `last_success_at`, plus local `address_scope`,
`proxy_jump_details` and `jump_for_count`. Inventory reads avoid DNS and SSH.
Explicit checks and authorized heartbeats use OpenSSH. Successful diagnosis stores sanitized system
facts. `verified` requires a negotiated SHA256 key matching a saved ordinary
host key; missing evidence remains `unknown`. No key is accepted by HTTP.
Failure retains prior system facts and last-success history. Hostname/port
changes clear derived observations, and late old-endpoint results are ignored.
Country/city is currently manual only; no online lookup occurs.

Host lists, details and workspaces include `is_default`, `availability`,
`status_expires_at` and `last_heartbeat_at`. These are local observations.
The default mutation requires a session and CSRF. Clearing a superseded
selection returns 409. Refresh the full inventory after a default change so
the previous host also loses its marker. Conversation labels stay outside
the browser API. See [execution environments](cli.md#execution-environments).

With `capabilities.heartbeat` the client can read `GET /api/v1/heartbeat`
and pass the returned `cursor` as the URL-encoded `since` query parameter
on the next read. Each response includes `service`, `host_count`, `cursor`
and `changes` with health fields and profile revisions. Apply newer results
only to matching host IDs and revisions. Refresh the inventory if its size
or a profile revision changes. These reads never start SSH or access a vault.

Both control routes require an authenticated session and CSRF. The start
body accepts `identifiers`, `interval`, `timeout` and `concurrency` as described
in [background heartbeats](cli.md#background-heartbeats). Omitted or null
`identifiers` monitors all profiles. An empty array is rejected. Stop requires
the current service's `started_at`. A stale stop or duplicate start returns
409. The worker outlives the UI and holds a per-inventory OS lock. It has no
HTTP listener. Stop requests target the specific run through a private file.

When `capabilities.heartbeat_autostart` is available, opening the heartbeat
dialog reads the login setting once. The response includes `supported`,
`enabled`, `backend`, saved scope and timing, and an optional `problem`.
Authenticated, CSRF-protected `PUT` accepts `{"enabled":false}` to disable.
To enable, send `enabled: true` with the current worker's `started_at` to
copy its settings, or supply stable host IDs in `identifiers` and start
options. A stale worker returns 409. Omitting the IDs without a worker
timestamp selects all current and future hosts. No client can supply a
startup executable, command line or path. Changes affect future logins only.

The heartbeat snapshot also includes `alerts`. Older backends omit this field.
The web client uses the first event ID as its initial high-water mark. Later
polls deliver new events independently of the observation cursor. Event IDs
increase even if profiles or older events are removed. Events include the
host ID, kind (`offline` or `recovered`), timestamp, failure count and whether
desktop dispatch failed. Host aliases come from the local inventory.

The authenticated, CSRF-protected alert update takes `enabled` (boolean),
`failure_threshold` (integer 1–30) and optional `desktop_enabled` (default
false). Desktop delivery requires alerts to be enabled. Writes return the
same fields as the alert read. They never initiate an SSH check or test
notification. See [alert behavior](cli.md#offline-and-recovery-alerts).

Import preview returns a `revision` for the resolved plan and the matching
local profiles. Pass this as `expected_revision` on apply. A changed plan
returns 409 before any profile is updated. Review a fresh preview before
requesting overwrite again. Older clients may omit this optional field.

For per-host heartbeat settings, keep the `policies` map from the heartbeat
snapshot, keyed by stable host ID. Hosts absent from the map and fields set
to `null` follow defaults. Pass the returned `policy_cursor` on the next read
alongside `since`. When the map is unchanged the server sends `policies: null`.
Replace the cached map on every other response, including an empty map.
The web client hides these controls on older backends without the fields.

Authenticated, CSRF-protected `PATCH /api/v1/heartbeat/policies` takes
`host_ids` (1–64 distinct IDs), `changes` and an optional `policy_cursor`.
Send the editor's original cursor to guard against conflicting host edits.
The response includes the complete map, new cursor and alert feed.

```json
{
  "host_ids": ["id-a", "id-b"],
  "changes": {"failure_threshold": 2, "interval": null},
  "policy_cursor": "0"
}
```

Omitted fields retain their values. An explicit `null` removes an override.
Allowed fields are `interval` (5–240 seconds), `failure_threshold` (1–30),
`enabled` and `desktop_enabled` (booleans). The effective alert switch gates
desktop notifications. Unknown IDs return 404, stale cursors return 409 and
invalid changes return 422. No partial updates are written.

Route expansion follows OpenSSH: only the first explicit jump inherits its
own route, because later jumps receive a command-line `-J` override. External
aliases remain marked boundaries; their external configuration is not inferred.
Batch checks resolve every selection before remote work, deduplicate aliases
and IDs, accept 1–64 hosts and 1–4 workers, and share four slots across batches
in the service instance. Results preserve selection order; per-host failures
and deletion while queued do not abort other results.

Every write/action requires `X-CSRF-Token`. Downloads remain POST with a JSON
`path`, returning binary content and a filename header; uploads use multipart
`file`, `path`, and optional `overwrite` (default false). Both share the legacy
100 MiB limit and private temporary staging cleanup. Download size is verified
in the SFTP namespace before transfer and checked again afterward. Nonregular
files and symlinks whose target size cannot be verified are refused by web
download; CLI `get` remains available without the web limit.

Default upload returns 409 with `error_code: exists` and sanitized `existing`
metadata if the target exists. A new upload goes to a random temporary file in
the same parent, then an SFTP hardlink atomically publishes it without replacing
a concurrently created target. Failure attempts to remove only the temporary
file. Servers without hardlink support return `unsupported` (501), with no
direct-put fallback. Explicit `overwrite=true` stages the same way and replaces
a regular target with the `posix-rename@openssh.com` atomic rename; a symlink or
other target type, or a server without that extension, gets a direct put. It
can be canceled, but its target may already have changed; the UI reports that
uncertainty. CLI `put` keeps its existing overwrite behavior. Web file paths reject dot/parent
segments and trailing directory paths; local staging filenames are fixed.
Versioned transfer results omit the internal staging path.

Web transfers share two server slots; eight more requests wait, and beyond that
the routes answer `503` with `error_code: busy` and `Retry-After`. An upload is
read only after its session, CSRF token and slot are confirmed. While SFTP runs,
Hoploom watches the request: a browser disconnect terminates the request-owned
SFTP process group or Windows Job, removes its staged copy and frees the slot.
Shared ControlMasters and their ProxyJump helpers have separate owners and keep
serving other requests.
A client may name the request with `transfer_id` (16–64 characters of
`A-Za-z0-9_-`). While it runs, `GET /api/v1/transfers/{transfer_id}` from the
same browser session returns `phase` (`waiting`, `receiving` or `host`),
`bytes` and `total`. Host-side bytes are the staged download's size or, for an
upload, sftp's read offset in the staged file (Linux `/proc`, macOS libproc);
`bytes` is null where the platform cannot tell. Finished, unknown and other
sessions' ids return 404. The id lives in the query string because the embedded
DeepSeek Harness panel forwards only a fixed set of headers.
File browsing is read-only but does initiate an explicit SFTP operation.

Directory responses keep SFTP display fields and numeric `uid`/`gid`. A bounded
optional Python3 probe enriches visible entries with owner/group names, precise
UTC `modified_at` and bounded `link_target`, only when SFTP type/size/IDs match.
Missing shell/Python leaves enrichment nullable and numeric ownership intact;
the display date is never used to guess UTC time. Metadata stdout/stderr are
limited while reading to 8 MiB/64 KiB. Filtering and directory-first/name
sorting precede the 5,000-entry response cap; `total` counts parsed entries,
`matching_total` counts matches, and `truncated` describes the filtered result.

Directory browsing prefers a one-exec listing: `python3` over the managed SSH
connection runs `os.scandir` and returns every display field plus the precise
metadata in a single round trip. The OpenSSH SFTP subsystem costs a handshake
and then one `lstat` round trip per entry, which dominates browsing on a
high-latency link; on a host with 387 entries the one-exec listing answered in
84 ms against 335 ms over SFTP. It is only used after the shell has been shown
to share SFTP's filesystem namespace — SFTP resolves `~`, the shell resolves
`~`, and the two must agree. A jail or any failed check keeps the SFTP listing
in charge, and transfers are always authorized from `stat_file`, which still
asks SFTP directly. `enriched: true` marks a response that already carries
precise metadata, so the UI skips the optional probe for it.

That route decision, and every fact it is based on, lives in
`ssh_server_manager/remote_listing.py`; the runner only performs the remote
calls. None of it is permanent: a namespace verdict expires after ten minutes
and is tied to the host identity it was proven for (hostname, port, user), so a
repointed host, a changed account or a jail that was lifted is noticed while the
app runs. A host that cannot answer at all is retried after a two-minute
back-off rather than being pinned to SFTP until the process restarts, and a host
whose shell is definitively jailed is not attempted at all — previously every
folder paid for an exec that was then discarded. Concurrent requests share one
in-flight check per host, so two folders opened together pay for one namespace
handshake instead of two.

The probe is a second remote round trip, so the web UI does not wait for it:
`GET /hosts/{identifier}/files` returns the SFTP listing alone (`enrichment_ms`
is `null`), and the page then sends the names it is showing to
`POST /hosts/{identifier}/files/metadata`. That request repeats each entry's
SFTP type, size, `uid` and `gid` as a claim, so the server still applies the
same type/size/ID agreement check before returning anything: a shell in a
different namespace contributes nothing, and an answer for a folder that has
since been replaced is dropped by the page. The probe is optional throughout —
a failure leaves the listing exactly as SFTP reported it and never replaces the
folder with an error. `latency_ms` remains the SFTP phase because it is also
the connection health sample; `total_ms` reports what a one-request caller (the
CLI path) actually waited.

All API responses are `no-store`. Output DTOs whitelist fields, and ordinary
credential/workspace responses contain no secret value. Reveal grants remain
credential-specific, expire after 30 seconds and are consumed once across both
API versions. IDs and labels resolve to the same grant identity. Session expiry,
Host/Origin checks, CSP and OpenSSH host-key verification remain enforced.
Validation errors never echo supplied input, including passwords.

## Operation and result states

Use `runtime.capabilities.operation_counts` to discover progress support.
Read the session snapshot only while monitoring work. Its `transfers`
count is a subset of `active`. Canceling work may still be queued or active.
No operation identifiers, remote paths or session tokens appear in the
snapshot. The original request supplies the final result. A disconnected
request cancels its own work. A local cancellation can precede server
cleanup and says nothing about a committed remote write.

| State | Meaning in the Web UI |
| --- | --- |
| Unchecked | No result or no observation timestamp |
| In progress | A request is pending, possibly queued. Prior values remain cached. |
| Succeeded | A completed check, observation, transfer or recorded success |
| Failed | An explicit failure with a reason or a refusal. An old success can coexist with this failure. |
| Stale | The saved timestamp exceeded its freshness window. Refresh requires a deliberate action except for eligible hover previews or configured monitoring. |
| Canceled | This client stopped the request. Verify ambiguous remote effects separately. |

Single and bulk HTTP probes include a [task outcome](agent-tasks.md).
Explicit Web checks and observations, CLI `server test` and MCP `test_host`
record alias, result and error code when available. The audit endpoint
accepts `outcome` values `succeeded`, `failed`, `refused` and `unconfirmed`
before applying the limit. A saved, stopped tunnel is a process state,
independent of whether the latest local process-table read succeeded.

## Credential verification and deletion

Schema 7 preserves previous host observations and adds credential revisions,
nullable cached key metadata, independent credential-test history, and a
durable credential-deletion journal. Inventory reads use saved metadata only;
they do not parse key files, query the agent, or open the vault. At most 50 test
results are retained per credential. `last_test` applies to its current
revision; replacing a secret or changing metadata invalidates that current
result without erasing prior test history.

`POST /credentials/{id}/test` takes `{host_id, timeout?}` and tests the selected
credential against any saved host, temporarily overriding the target binding.
It does not change that binding or host health records, and executes no remote
command. NDJSON emits sanitized `stage` events followed by a `result` event.
Password tests permit only password authentication; private-key tests permit
only the selected public key; agent tests use agent identities without private
key/default-identity fallback. Normal host connections continue to follow the
managed OpenSSH configuration. A server that accepts `none` authentication
returns `credential-not-used`, not a verified credential. Disconnecting the
stream cancels the probe. Errors and progress contain no raw SSH/vault output.

Key inspection accepts `{key_path}` and returns `key_metadata` plus an opaque
`key_revision`. Metadata contains format, algorithm, SHA256 public fingerprint,
bits, encryption status and a platform-specific permissions assessment. An
encrypted key inspected without its passphrase has nullable algorithm,
fingerprint and bits, with `status: passphrase_required`. Unsupported formats
or algorithms return explicit errors; unavailable permission evidence is
`unknown`, never an assumed safe mode. Validation accepts `passphrase`, or
`credential_id` with `use_stored_passphrase: true`, and loads OpenSSH/PEM key
bytes in process memory using cryptography. It does not put the passphrase in
argv, environment variables, logs, temporary files or an AskPass script.

Pass the returned `expected_key_revision` when saving a changed key. The token
is scoped to the browser session, canonical path and file snapshot, expires
after two minutes, and cannot be reused for a different file or session. Save
revalidates the file snapshot before database commit; a changed file aborts the
mutation and restores any prior vault value. `expected_updated_at` provides
credential edit concurrency checks. Omitted, null or empty-string secret fields
preserve existing values; whitespace is preserved literally. Only
`clear_passphrase: true` clears a saved passphrase, and replacement plus clear
in the same request is rejected. Private key contents are never returned.

The Web key picker is a local path browser, not a native desktop dialog. Create
a session scope with `{root_path?}` (default `~/.ssh`), then list one directory
with `{scope_id, path?, offset?}`. Scopes expire after five minutes. Listings
return path/name/type only, skip symlinks and junctions, and reject paths
outside the authorized canonical root. Identity checks prevent directory
replacement from widening the scope. Session expiration removes all scopes and
key revisions. Agent inspection calls only local `ssh-add -l -E sha256`, with a
bounded timeout and identity count; no private key is loaded or returned.

Per-credential OS locks serialize vault changes, reveal, tests, host binding
changes and deletion across threads and processes. Ordinary `DELETE` still
rejects any referenced credential. Explicit detach/delete first reads a
deletion preview, then posts `{operation_id, expected_updated_at,
expected_host_ids}`. In one database transaction it checks the snapshot,
detaches the complete saved reference set, removes the credential and records
cleanup work. A stale preview returns conflict before committing. Deletion
revokes that credential's reveal grants in every live browser session.

After commit, password/passphrase vault slots and managed-config cleanup are
retried from the journal. Success returns 200 with `status: complete`; a cleanup
failure returns 202 with `committed: true`, `cleanup_pending: true` and remaining
slots. It does not undo the detached host state or report that secrets were
removed. Pending-operation list/retry survive runtime restarts; reuse of the
same operation ID is idempotent for the same deletion. Default DELETE retains
the existing credential response fields plus operation/cleanup metadata.
Neither path deletes the user's private-key file.

Expected v1 errors use `{"ok": false, "error": "Type", "message": "..."}`.
Status codes are `400` for core validation/authentication errors, `401` for a
missing/expired session, `403` for Origin/CSRF failures, `404` for missing
resources, `409` for conflicts, `422` for typed request validation, and `502`
for SSH failures. V1 file failures also provide `error_code`: permission denied
maps to 403, missing file/directory to 404, existing target to 409, oversize to
413, and unsupported safe publication to 501; other transport/file errors use
502. A full transfer queue answers 503 `busy`; `canceled` marks a transfer
stopped because its browser went away. Legacy transfers keep 400 for oversize, 409 for upload conflicts and 502
for file-operation failures. WebAuthn ceremony documents retain their
algorithm-specific JSON shape.

## Offline contract and verification

Production `/docs`, `/redoc` and `/openapi.json` remain disabled. Generate the
versioned schema without reading real user state or acquiring the vault:

```bash
.venv/bin/python scripts/export-openapi.py --output contracts/api-v1.openapi.json
.venv/bin/python scripts/export-openapi.py --check contracts/api-v1.openapi.json
.venv/bin/python -m pytest tests/
```

The artifact exposes only v1 routes and their referenced DTOs. Its security
requirements specify cookie and CSRF together for mutations. CI checks drift
in the existing Python OS matrix, installing with
`-c contracts/constraints.txt` so the FastAPI/pydantic versions that shape the
JSON are pinned. To upgrade them, raise the pins, regenerate the artifact and
review its diff. The frontend's generated TypeScript DTOs come from this
artifact; `npm run check-types --prefix frontend` checks drift without opening
production schema routes. `npm run build --prefix frontend` writes the bundled
assets, and `check-build` verifies reproducibility, manifest integrity and
compressed-size budgets.

Regression coverage verifies CLI/legacy/v1 inventory parity, config side effects,
offline workspace reads, authentication/CSRF on every v1 operation, secret-free
validation/output, shared reveal grants, transfer limits/cleanup and real
loopback background-server startup/shutdown. It uses disposable data, runtime,
SSH config paths and a memory vault. Additional disposable loopback SSH/SFTP
fixtures cover direct, multi-hop and external-hop connections, auth failures,
large directories and transfer conflicts; they never use saved real hosts or
the developer's credential vault.
